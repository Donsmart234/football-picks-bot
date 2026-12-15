"""History recording, result tracking, owner pings and the rollover (savings ladder).

- Every booked code (chat /scan + Book, /book, AI build_booking_code, Mini App book, rollover days) is saved as a
  'slip' record in the durable history (history.py).
- A background loop (every 5 min while anything is pending, 15 min otherwise) settles each started leg from the
  Sportradar result feed (settle.py). One final Telegram message per slip: "Entered" when the whole slip lands, a short "lost"
  when it loses (sent as soon as one leg loses), "check" when the rest won but a market needs a manual look.
- Rollover plans: day N of M at a fixed daily target; each morning (≥ 09:00 Africa/Lagos) the day's slip is built
  from allowlisted top leagues (Safe legs: market and stats model each ≥85%), booked, saved and pushed to the owner. A win
  advances the plan (stake compounds), a loss busts it; no qualifying slip = the day is skipped, not forced.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram.constants import ParseMode

import config
import ladder
import os

import httpx

from bookmakers import BookingError, RateLimited, Selection
from fmt import RULE, esc, leg_lines, record_text
from history import HistoryStore, new_id, now_iso, slip_record
from scanner import sel_key
from settle import ResultsClient, early_settle, effective_odds, needs_stats, settle_leg, slip_status

log = logging.getLogger(__name__)
TZ = ZoneInfo(config.LOCAL_TZ)
MORNING_HOUR = 9
LAST_GEN_HOUR = 20
START_RETRY_S = float(os.environ.get("ROLLOVER_START_RETRY_S", "20"))   # wait before the one day-1 retry


class StartFailed(ValueError):
    """Day 1 of a new plan couldn't be built (e.g. SportyBet rate limit); the plan was not left running."""
ROLLOVER_TARGETS = (2.0, 3.0, 4.0, 5.0)
EARLY_CONFIRM_S = 60          # an early call must hold on two looks at least this far apart


def _parse(iso: str) -> datetime | None:
    try:
        return datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return None


class Tracker:
    def __init__(self, services, history: HistoryStore | None = None):
        self.s = services
        self.history = history or HistoryStore(services.storage)
        self.results = ResultsClient(services.bookmaker)
        self.bot = None
        self._task: asyncio.Task | None = None
        self._lock = asyncio.Lock()
        self.last_msg_id = None
        self.last_tick: str = ""
        self.last_tick_summary: dict = {}
        self.autobook = True
        self.live_now = 0
        self._previews: dict[str, dict] = {}
        self.ping_tests = False

    # ---- lifecycle ---------------------------------------------------------
    def start(self, bot) -> None:
        self.bot = bot
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def aclose(self) -> None:
        if self._task:
            self._task.cancel()
        await self.results.aclose()
        await self.history.aclose()

    async def _loop(self) -> None:
        await asyncio.sleep(20)
        while True:
            busy = False
            try:
                busy = await self.tick()
            except Exception as exc:
                log.warning("tracker tick failed: %s", exc, exc_info=True)
            await asyncio.sleep(120 if self.live_now else 300 if busy else 900)

    def owner(self) -> int | None:
        return config.OWNER_TELEGRAM_ID or self.s.storage.get_owner()

    async def send(self, text: str, test: bool = False, markup=None, ref: dict | None = None) -> bool:
        """One owner ping. Test records don't ping the owner chat (ping_tests is only switched on by offline tests
        with a fake bot)."""
        self.last_msg_id = None
        if not self.bot or not self.owner() or (test and not self.ping_tests):
            return False
        if test:
            text = "<b>TEST</b> (tracker check, not a real result)\n" + text
        try:
            msg = await self.bot.send_message(self.owner(), text[:4096], parse_mode=ParseMode.HTML,
                                              disable_web_page_preview=True, reply_markup=markup)
            self.last_msg_id = getattr(msg, "message_id", None)
            log_ = getattr(self.s, "chatlog", None)
            if log_ is not None and getattr(msg, "message_id", None):
                await log_.add(self.owner(), msg.message_id)
            return True
        except Exception as exc:
            log.warning("owner ping failed: %s", exc.__class__.__name__)
            return False

    # ---- recording -----------------------------------------------------------
    async def enrich(self, legs: list[dict]) -> list[dict]:
        """Fill teams / crest ids / kickoff / league for legs that only carry selection ids (chat slip, app slip)."""
        out = []
        for l in legs:
            l = dict(l)
            if not (l.get("home") and l.get("kickoff") and l.get("home_uid")):
                try:
                    e = await self.s.find_event(l["event_id"])
                except Exception:
                    e = None
                if e:
                    from scanner import uid_of
                    l.setdefault("home", e.home)
                    l.setdefault("away", e.away)
                    l["home"] = l.get("home") or e.home
                    l["away"] = l.get("away") or e.away
                    l["home_uid"] = l.get("home_uid") or uid_of(e.home_id)
                    l["away_uid"] = l.get("away_uid") or uid_of(e.away_id)
                    l["kickoff"] = l.get("kickoff") or e.start.isoformat()
                    l["league"] = l.get("league") or e.league_full
                    l["category"] = l.get("category") or e.category
                    l["match"] = l.get("match") or e.name
            out.append(l)
        return out

    async def record(self, legs: list[dict], code: str | None, source: str, tier: str = "custom", label: str = "",
                     total_odds: float | None = None, est_prob: float | None = None, test: bool = False,
                     rollover_id: str = "", rollover_day: int = 0, target: float | None = None,
                     bookmaker: str = "") -> dict | None:
        if not code and source not in ("rollover",):
            # History = booked slips only: scanner / AI / app slips are saved when a booking code exists
            log.info("history: not saving unbooked %s slip", source)
            return None
        try:
            legs = await self.enrich(legs)
            rec = slip_record(legs, code, source, tier, label, total_odds, est_prob, test, rollover_id,
                              rollover_day, target, bookmaker=bookmaker)
            ok = await self.history.save(rec)
            if ok:
                log.info("history: saved %s (%s, %d legs)", rec["id"], source, len(legs))
            return rec if ok else None
        except Exception as exc:
            log.warning("history record failed: %s", exc)
            return None

    # ---- settlement ------------------------------------------------------------
    async def tick(self, only_id: str | None = None) -> bool:
        """Settle pending slips and run rollover jobs. Returns True when something is still pending."""
        async with self._lock:
            now = datetime.now(timezone.utc)
            self.last_tick = now.isoformat(timespec="seconds")
            pending = await self.history.list("slip", ["pending"], limit=200)
            # slips settled early (a leg locked from the live score) are re-checked once their matches end;
            # 16 days back so a 2-week code (football.com Any Team, window 2w) booked days ago is still re-checked
            since = (now - timedelta(days=16)).isoformat(timespec="seconds")
            try:
                recent = await self.history.list("slip", ["won", "lost"], limit=150, since=since)
            except Exception:
                recent = []
            pending += [r for r in recent if r["data"].get("early_open")]
            # test cook bookings are never tracked or settle-pinged (user's rule 2026-12-15)
            pending = [r for r in pending if not is_test_cook(r)]
            if only_id:
                pending = [r for r in pending if r["id"] == only_id]
            cache: dict[str, object] = {}
            settled = 0
            for rec in pending:
                changed = await self._settle_record(rec, now, cache)
                settled += int(changed)
            busy = bool(await self.history.list("slip", ["pending"], limit=1))
            self.live_now = sum(1 for rec in pending for l in rec["data"].get("legs") or []
                                if l.get("status") == "live" or l.get("lock_seen")
                                or ((l.get("early") or {}) and not l["early"].get("verified")))
            if not only_id:
                await self._rollover_jobs(now)
            self.last_tick_summary = {"pending": len(pending), "updated": settled, "matches_checked": len(cache),
                                      "live_legs": self.live_now}
            return busy

    async def _result(self, l: dict, cache: dict):
        key = (l["event_id"], needs_stats(l))
        if key not in cache:
            cache[key] = await self.results.result(l["event_id"], need_stats=needs_stats(l))
        return cache[key]

    @staticmethod
    def _score(res) -> str:
        score = res.score
        if res.ht and res.state == "ended":
            score += f" (HT {res.ht[0]}-{res.ht[1]})"
        return score

    async def _settle_record(self, rec: dict, now: datetime, cache: dict) -> bool:
        d = rec["data"]
        legs = d.get("legs") or []
        changed = False
        corrected = False
        for l in legs:
            st0 = l.get("status")
            early = l.get("early") or {}
            if early and not early.get("verified") and st0 in ("won", "lost"):
                # locked early from the live score: confirm against the final result (VAR, feed corrections)
                res = await self._result(l, cache)
                if res.state in ("ended", "void"):
                    final, _ = settle_leg(l, res)
                    if final in ("won", "lost", "void"):
                        early.update(verified=True, final=final)
                        l["score"] = self._score(res) or l.get("score", "")
                        if final != st0:
                            l.update(status=final, note=f"Corrected at full time (was {st0} early)")
                            corrected = True
                        changed = True
                continue
            if st0 in ("won", "lost", "void", "check") or rec["status"] != "pending":
                continue
            ko = _parse(l.get("kickoff", ""))
            if ko and now < ko + timedelta(minutes=2):
                continue
            res = await self._result(l, cache)
            st, note = settle_leg(l, res)
            if st == "live":
                if res.minute:
                    note = f"{res.status_name} {res.minute}'".strip()
                e = early_settle(l, res)
                seen = l.get("lock_seen") or {}
                ts = now.timestamp()
                if e and seen.get("st") == e[0] and ts - float(seen.get("ts") or ts) >= EARLY_CONFIRM_S:
                    st, note = e        # certain on two looks at least a minute apart: lock it now
                    l["early"] = {"min": res.minute, "score": res.score, "at": now_iso(), "verified": False}
                    l.pop("lock_seen", None)
                elif e and seen.get("st") != e[0]:
                    l["lock_seen"] = {"st": e[0], "ts": ts}
                    changed = True
                elif not e and seen:
                    l.pop("lock_seen", None)
                    changed = True
            if st == "pending" and ko and now > ko + timedelta(hours=72):
                st, note = "check", "no result after 72 h: check SportyBet"
            score = self._score(res)
            if (st, note, score) != (l.get("status"), l.get("note"), l.get("score")):
                l.update(status=st, note=note, score=score)
                changed = True
        d["early_open"] = any((l.get("early") or {}) and not l["early"].get("verified") for l in legs)
        status = slip_status(legs)
        if rec["status"] == "pending" and status != "pending":
            rec["status"] = status
            d["settled_at"] = now_iso()
            d["effective_odds"] = effective_odds(legs)
            if any(l.get("early") for l in legs):
                d["settled_early"] = True
            changed = True
        elif corrected and status != rec["status"] and status != "pending":
            old = rec["status"]
            rec["status"] = status
            d["effective_odds"] = effective_odds(legs)
            d["corrected"] = f"{old} -> {status}"
            changed = True
        if changed:
            await self.history.save(rec)
        if rec["status"] != "pending" and not d.get("notified"):
            d["notified"] = True
            await self.history.save(rec)            # mark first: never ping twice, even after a crash
            plan = await self.history.get(d["rollover_id"]) if d.get("rollover_id") else None
            if plan and self.is_ladder(plan):
                # one ping per slip: the ladder outcome (savings, restart) rides in the result ping
                extra = await self._ladder_result(rec, plan)
                d["ping_ok"] = await self._notify(rec, extra=extra, rules=ladder.rules_line(ladder.band_of(plan["data"])))
                await self.history.save(rec)
                return changed
            d["ping_ok"] = await self._notify(rec)
            await self.history.save(rec)
            if d.get("rollover_id"):
                await self._rollover_result(rec)
        elif corrected and d.get("corrected") and not d.get("correction_sent"):
            d["correction_sent"] = True
            await self.history.save(rec)
            await self.send(f"<b>Correction</b> · {esc(d.get('label') or 'Slip')}"
                            + (f" <code>{esc(d['code'])}</code>" if d.get("code") else "")
                            + f": a leg called early changed at full time; the slip is now <b>{esc(rec['status'])}</b>.",
                            test=d.get("test"), markup=img_markup(rec["id"]))
            if d.get("rollover_id"):
                await self._rollover_correction(rec)
        return changed

    async def _notify(self, rec: dict, extra: str = "", rules: str = "") -> bool:
        d, st = rec["data"], rec["status"]
        name = f"{d.get('label') or 'Slip'}" + (f" · Rollover day {d['rollover_day']}" if d.get("rollover_id") else "")
        send = self.send
        if rules or extra:
            async def send(text, **kw):     # ladder: Rules line first, ladder outcome last, still one message
                body = (esc(rules) + "\n" if rules else "") + text
                if extra:
                    cut = body.rfind("\n<i>Estimates")
                    add = f"\n{RULE}\n<b>{esc(extra)}</b>"
                    body = body[:cut] + add + body[cut:] if cut > 0 else body + add
                return await self.send(body, **kw)
        if st == "won":
            early = [l for l in d["legs"] if l.get("early")]
            running = [l for l in early if not (l.get("early") or {}).get("verified")]
            if running:
                title = (f"<b>WON · Entered!</b> Your {esc(name)} slip is in.\n"
                         f"Every leg is already certain from the live score{'s' if len(running) > 1 else ''} "
                         f"({len(running)} match{'es' if len(running) > 1 else ''} still playing) · total odds "
                         f"<b>{d.get('effective_odds') or d['total_odds']:.2f}</b>.")
            else:
                title = (f"<b>WON · Entered!</b> <b>Your {esc(name)} slip landed!</b>\n"
                         f"Every leg came in at total odds <b>{d.get('effective_odds') or d['total_odds']:.2f}</b>.")
            return await send(record_text(rec, title) + f"\n{RULE}\n<i>Estimates, not guarantees — enjoy this one. 18+.</i>",
                                   test=d.get("test"), markup=img_markup(rec["id"]))
        elif st == "lost":
            lost = [l for l in d["legs"] if l.get("status") == "lost"]
            l = lost[0] if lost else {}
            more = f" (+{len(lost) - 1} more)" if len(lost) > 1 else ""
            return await send(f"<b>LOST · {esc(name)} slip lost</b>"
                            + (f" · <code>{esc(d['code'])}</code>" if d.get("code") else "")
                            + f"\n{esc(l.get('home', ''))} v {esc(l.get('away', ''))} · {esc(l.get('pick', ''))} "
                            f"({esc(l.get('score', ''))}){more}", test=d.get("test"), markup=img_markup(rec["id"]))
        elif st == "check":
            n = sum(1 for l in d["legs"] if l.get("status") == "check")
            return await send(f"<b>CHECK · {esc(name)} slip</b>" + (f" <code>{esc(d['code'])}</code>" if d.get("code") else "")
                            + f": no leg lost, but {n} leg(s) use a market I can't settle automatically. "
                            f"Check it on {'football.com' if d.get('bookmaker') == 'footballcom' else 'SportyBet'}.",
                            test=d.get("test"))
        elif st == "void":
            return await send(f"<b>VOID</b> · {esc(name)} slip: every match was cancelled or voided.", test=d.get("test"))
        return False

    # ---- rollover ----------------------------------------------------------------
    async def active_rollover(self) -> dict | None:
        rows = await self.history.list("rollover", ["active"], limit=1)
        return rows[0] if rows else None

    async def rollovers(self, limit: int = 10) -> list[dict]:
        return await self.history.list("rollover", None, limit=limit)

    async def create_rollover(self, target: float, days: int, stake: float | None = None,
                              autobook: bool = True, generate: bool = True, test: bool = False,
                              push: bool = True, allow_unders: bool = False) -> tuple[dict, dict | None]:
        if target not in ROLLOVER_TARGETS:
            raise ValueError("Daily target must be 2, 3, 4 or 5.")
        if not 3 <= days <= 15:
            raise ValueError("Days must be between 3 and 15.")
        cur = await self.active_rollover()
        if cur:
            raise ValueError("A rollover is already running. Stop it first (/rollover stop).")
        rec = {"id": new_id("ro"), "kind": "rollover", "status": "active", "data": {
            "target": target, "days": days, "stake": stake, "value": stake, "current_day": 1,
            "log": [], "last_gen_date": "", "autobook": autobook, "test": test, "push": push, "started": now_iso(),
            "allow_unders": bool(allow_unders)}}
        await self.history.save(rec)
        day = None
        if generate and datetime.now(TZ).hour < LAST_GEN_HOUR:
            day = await self._first_day(rec, push)
        return rec, day

    async def create_ladder(self, start: float | None = None, autobook: bool = True, generate: bool = True,
                            test: bool = False, push: bool = True, band=None) -> tuple[dict, dict | None]:
        """Savings ladder (ladder.py) as a rollover plan: same daily push, tickets, settlement and refresh. band =
        the daily code's total-odds range (default ladder.DEFAULT_BAND, 1.50-1.80)."""
        start = ladder.check_start(start)
        band = ladder.check_band(*band) if band else ladder.DEFAULT_BAND
        cur = await self.active_rollover()
        if cur:
            raise ValueError("A rollover plan is already running. Stop it first (/rollover stop).")
        data = {"target": ladder.plan_odds(band), "days": ladder.DAYS, "stake": start, "log": [], "last_gen_date": "",
                "autobook": autobook, "test": test, "push": push, "started": now_iso(), "allow_unders": False}
        data.update(ladder.new_state(start, band))
        rec = {"id": new_id("ro"), "kind": "rollover", "status": "active", "data": data}
        await self.history.save(rec)
        day = None
        if generate and datetime.now(TZ).hour < LAST_GEN_HOUR:
            day = await self._first_day(rec, push)
        return rec, day

    async def _first_day(self, rec: dict, push: bool) -> dict:
        """Day 1 of a new plan. A transient failure (SportyBet rate limit, network) gets one retry after
        START_RETRY_S; if day 1 still can't be built, the plan is closed (status stopped, end_reason 'start failed')
        so it doesn't sit active without a code (the 15 Dec bug: the user saw 'failed', a retry said 'already
        running', and the tick booked the code silently later) and StartFailed says why."""
        d = rec["data"]
        last: Exception | None = None
        for attempt in (1, 2):
            try:
                return await self.generate_day(rec, force=True, push=push)
            except Exception as exc:                      # noqa: BLE001 - reason logged, plan closed below
                last = exc
                transient = isinstance(exc, (RateLimited, httpx.HTTPError, asyncio.TimeoutError))
                log.warning("rollover start %s (stake %s, band %s): day-1 build failed, attempt %d: %s: %s",
                            rec["id"], d.get("start", d.get("stake")), d.get("band"), attempt,
                            type(exc).__name__, exc, exc_info=attempt == 2 or not transient)
                if any(x.get("slip_id") or x.get("code") for x in d.get("log") or []):
                    return d["log"][-1]                   # a code was already booked: keep the plan
                if attempt == 1 and transient:
                    if START_RETRY_S > 0:
                        await asyncio.sleep(START_RETRY_S)
                    continue
                break
        rec["status"] = "stopped"
        d["ended"] = now_iso()
        d["end_reason"] = f"start failed: {type(last).__name__}: {last}"[:200]
        await self.history.save(rec)
        why = ("SportyBet is rate-limiting requests right now" if isinstance(last, RateLimited) else
               "SportyBet didn't answer in time" if isinstance(last, (httpx.HTTPError, asyncio.TimeoutError)) else
               f"building today's code failed ({type(last).__name__})")
        raise StartFailed(f"Couldn't start the plan: {why}. Nothing was booked or staked and no plan is running. "
                          "Tap Start again in a minute.") from last

    @staticmethod
    def is_ladder(plan_or_data: dict | None) -> bool:
        d = (plan_or_data or {}).get("data", plan_or_data) or {}
        return d.get("mode") == ladder.MODE

    async def _build_slip(self, d: dict, exclude: set | None = None, fresh: bool = False) -> dict:
        if d.get("mode") == ladder.MODE:
            return await self.s.scanner.ladder_slip(exclude=exclude, fresh=fresh, band=ladder.band_of(d))
        return await self.s.scanner.rollover_slip(float(d["target"]), allow_unders=bool(d.get("allow_unders")),
                                                  exclude=exclude, fresh=fresh)

    @staticmethod
    def _label(d: dict) -> str:
        return ladder.label(ladder.band_of(d)) if d.get("mode") == ladder.MODE else f"Rollover {d['target']:g}x"

    async def stop_rollover(self, reason: str = "stopped") -> dict | None:
        rec = await self.active_rollover()
        if not rec:
            return None
        rec["status"] = "stopped"
        rec["data"]["ended"] = now_iso()
        rec["data"]["end_reason"] = reason
        await self.history.save(rec)
        return rec

    def _today(self) -> str:
        return datetime.now(TZ).strftime("%Y-%m-%d")

    async def generate_day(self, rec: dict, force: bool = False, push: bool = True) -> dict:
        """Build, (book), save and push today's slip for the plan. Returns the day log entry."""
        d = rec["data"]
        today = self._today()
        pend = [x for x in d["log"] if x.get("status") in ("pending", "check")]
        if pend:
            return {"status": "waiting", "note": "Yesterday's slip is still running; I'll build the next day after it settles."}
        res = await self._build_slip(d)
        n, m = d["current_day"], d["days"]
        lad = d.get("mode") == ladder.MODE
        entry = {"day": n, "date": today, "status": "no_slip", "note": res.get("note", ""), "slip_id": "", "code": "",
                 "total_odds": res["total_odds"], "est_prob": res["est_prob"], "legs": len(res["legs"])}
        if res.get("fallback"):
            entry.update(fallback=True, rules=res.get("rules_line", ""))
        if res.get("widened"):
            entry["widened"] = True
        if d.get("value") and res["legs"]:
            entry.update(stake=d["value"], expected_return=round(d["value"] * res["total_odds"], 2))
        d["last_gen_date"] = today
        if not res["legs"]:
            d["log"].append(entry)
            await self.history.save(rec)
            if push and lad:
                # hold day (not a loss): one short ping, nothing booked or staked, day + stake + savings unchanged
                entry["status"], entry["held"] = "no_slip", True
                await self.send(f"{esc(ladder.rules_line(ladder.band_of(d)))}\n<b>{esc(ladder.hold_text(ladder.band_of(d)))}</b>\nDay {n}/{m} stays at stake "
                                f"{d['value']:,.0f} · savings {float(d.get('savings') or 0):,.0f}. Next try tomorrow "
                                "~09:00.", test=d.get("test"))
            elif push:
                await self.send(f"<b>Rollover day {n}/{m}</b> · target {d['target']:g}\n{RULE}\n"
                                f"No slip today: {esc(res['note'])}\nI'll try again tomorrow morning. The plan stays on day {n}.",
                                test=d.get("test"))
            return entry
        code = ""
        if d.get("autobook", True):
            try:
                code = await self.s.bookmaker.book([Selection(l["event_id"], l["market_id"], l["specifier"],
                                                              l["outcome_id"]) for l in res["legs"]])
            except BookingError as exc:
                entry["note"] = f"Booking failed: {exc}"
        srec = await self.record(res["legs"], code, "rollover", "rollover", self._label(d) + (" · 80% fallback" if res.get("fallback") else "") + (" · widened" if res.get("widened") else ""),
                                 res["total_odds"], res["est_prob"], test=d.get("test"), rollover_id=rec["id"],
                                 rollover_day=n, target=float(d["target"]))
        entry.update(status="pending", slip_id=srec["id"] if srec else "", code=code)
        d["log"].append(entry)
        await self.history.save(rec)
        if push and lad:
            ref = {"section": "rollover_day", "slip_id": srec["id"], "plan_id": rec["id"], "day": n,
                   "target": float(d["target"]), "allow_unders": False, "mode": ladder.MODE,
                   "code": code, "legs": res["legs"]} if srec else None
            await self.send(ladder_day_text(d, res, code, entry.get("note", "")), test=d.get("test"),
                            markup=day_markup(srec["id"], bool(code), code) if srec else None, ref=ref)
            await self._keep_msg_id(rec, entry)
        elif push:
            stake = ""
            if d.get("value"):
                stake = f"\nStake in play: <b>{d['value']:,.0f}</b> → <b>{d['value'] * res['total_odds']:,.0f}</b> if it lands"
            lines = [f"<b>Rollover day {n}/{m}</b> · target {d['target']:g}" + ("" if not code else
                     f"\nCode <code>{esc(code)}</code>"), RULE]
            for i, l in enumerate(res["legs"], 1):
                lines.append(leg_lines(l, i, why=True))
            lines += [RULE, f"<b>Total odds <code>{res['total_odds']:.2f}</code></b> · est. hit chance "
                      f"<b>{res['est_prob']:.0%}</b>{stake}",
                      "<i>Top leagues only, Safe legs (market and stats model each ≥85%, last-10 check)."
                      + ("" if d.get("allow_unders") else " No under selections.")
                      + " Estimates, not guarantees. 18+.</i>"]
            markup = day_markup(srec["id"], bool(code), code) if srec else None
            ref = {"section": "rollover_day", "slip_id": srec["id"], "plan_id": rec["id"], "day": n,
                   "target": float(d["target"]), "allow_unders": bool(d.get("allow_unders")),
                   "code": code, "legs": res["legs"]} if srec else None
            await self.send("\n".join(lines), test=d.get("test"), markup=markup, ref=ref)
            await self._keep_msg_id(rec, entry)
        return entry

    async def _keep_msg_id(self, rec: dict, entry: dict) -> None:
        """Remember the Telegram message a day's slip went out in (so Booked can edit its buttons later)."""
        if self.last_msg_id and entry.get("slip_id"):
            entry["msg_id"] = self.last_msg_id
            await self.history.save(rec)

    async def set_day_msg(self, slip_id: str, msg_id: int | None) -> None:
        """Store the message id of a day's slip message sent outside generate_day (plan start)."""
        if not slip_id or not msg_id:
            return
        slip = await self.history.get(slip_id)
        plan = await self.history.get(slip["data"].get("rollover_id") or "") if slip else None
        if not plan:
            return
        for x in plan["data"].get("log") or []:
            if x.get("slip_id") == slip_id:
                x["msg_id"] = msg_id
        await self.history.save(plan)

    # ---- booked by the user ------------------------------------------------------
    @staticmethod
    def day_locked(plan: dict | None) -> bool:
        """The plan's current day code is marked booked by the owner (Skip today hidden, no refresh)."""
        if not plan or plan.get("status") != "active":
            return False
        d = plan["data"]
        last = next((x for x in reversed(d.get("log") or []) if x.get("slip_id")), None)
        return bool(last and last.get("user_booked_at") and last.get("day") == d.get("current_day")
                    and last.get("status") in ("pending", "check"))

    async def mark_booked(self, slip_id: str | None = None, now: datetime | None = None) -> dict:
        """The owner placed the day's code on SportyBet: save the time on the slip and the plan's day entry and lock
        the code (no Skip today, no Refresh / Different picks for that day). Settlement and the next day are
        unchanged. slip_id None = the active plan's current day. Idempotent: a second tap keeps the first time."""
        async with self._lock:
            if not slip_id:
                plan = await self.active_rollover()
                last = next((x for x in reversed((plan or {}).get("data", {}).get("log") or []) if x.get("slip_id")),
                            None)
                slip_id = (last or {}).get("slip_id") or ""
                if not plan or not slip_id:
                    raise ValueError("No rollover code to mark as booked.")
            slip = await self.history.get(slip_id)
            if not slip or not slip["data"].get("rollover_id"):
                raise ValueError("That rollover slip wasn't found.")
            plan = await self.history.get(slip["data"]["rollover_id"])
            if not plan:
                raise ValueError("That plan wasn't found.")
            entry = next((x for x in plan["data"].get("log") or [] if x.get("slip_id") == slip_id), None)
            if slip["data"].get("user_booked_at"):
                return {"slip": slip, "plan": plan, "entry": entry, "booked_at": slip["data"]["user_booked_at"],
                        "already": True}
            if plan["status"] != "active":
                raise ValueError("That plan isn't running any more.")
            if not slip["data"].get("code"):
                raise ValueError("This day has no booking code yet.")
            if slip["status"] in ("cancelled", "replaced"):
                raise ValueError("That day was skipped, so its code is cancelled." if slip["status"] == "cancelled"
                                 else "That slip was replaced: mark the newest code.")
            latest = next((x for x in reversed(plan["data"]["log"]) if x.get("slip_id")), None)
            if not latest or latest.get("slip_id") != slip_id:
                raise ValueError("Only the current day's code can be marked as booked.")
            at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
            slip["data"]["user_booked_at"] = at
            if not await self.history.save(slip):
                raise ValueError("The history store didn't answer: not saved. Try again.")
            if entry is not None:
                entry["user_booked_at"] = at
                await self.history.save(plan)
            return {"slip": slip, "plan": plan, "entry": entry, "booked_at": at, "already": False}

    async def booked_markup_sync(self, res: dict) -> bool:
        """After a Mini App Booked tap: edit the day's Telegram message buttons when its message id was stored."""
        entry, slip = res.get("entry") or {}, res["slip"]
        if not self.bot or not self.owner() or not entry.get("msg_id"):
            return False
        try:
            await self.bot.edit_message_reply_markup(chat_id=self.owner(), message_id=entry["msg_id"],
                                                     reply_markup=day_markup(slip["id"], True, slip["data"].get("code"),
                                                                             res["booked_at"]))
            return True
        except Exception as exc:
            if "not modified" in str(exc).lower():
                return True
            log.info("booked markup edit failed: %s", str(exc)[:120])
            return False

    async def book_record(self, rid: str) -> dict:
        """Book a saved slip that has no code yet (rollover day built without auto-booking). Updates the record."""
        rec = await self.history.get(rid)
        if not rec:
            raise ValueError("Slip not found.")
        if rec["data"].get("code"):
            return rec
        legs = rec["data"]["legs"]
        code = await self.s.bookmaker.book([Selection(l["event_id"], l["market_id"], l.get("specifier") or "",
                                                      l["outcome_id"]) for l in legs])
        rec["data"]["code"] = code
        await self.history.save(rec)
        ro = await self.history.get(rec["data"].get("rollover_id") or "") if rec["data"].get("rollover_id") else None
        if ro:
            for x in ro["data"]["log"]:
                if x.get("slip_id") == rid:
                    x["code"] = code
            await self.history.save(ro)
        return rec

    async def skip_day(self, now: datetime | None = None) -> dict | None:
        """Skip today: the current day's running code (and any code it replaced) is cancelled before its first
        kick-off: not a loss, no more tracking or pings. The plan keeps its position (same day, same stake); the
        next slip comes tomorrow morning. Raises ValueError once a match on the code has kicked off."""
        rec = await self.active_rollover()
        if not rec:
            return None
        async with self._lock:
            rec = await self.history.get(rec["id"]) or rec
            d = rec["data"]
            now = now or datetime.now(timezone.utc)
            n = d["current_day"]
            open_ = [x for x in d["log"] if x.get("day") == n and x.get("slip_id")
                     and x.get("status") in ("pending", "check", "replaced")]
            slips = []
            for x in open_:
                s_ = await self.history.get(x["slip_id"])
                if s_ and s_["status"] in ("pending", "check", "replaced"):
                    slips.append((x, s_))
            for x, s_ in slips:
                if s_["data"].get("user_booked_at") and s_["status"] != "replaced":
                    raise ValueError(f"Day {n}'s code is marked booked ({booked_hhmm(s_['data']['user_booked_at'])}), "
                                     "so it can't be skipped. It's tracked and settles as normal.")
                if s_["status"] == "check" or (s_["status"] == "pending"
                                               and not self._not_started(s_["data"].get("legs") or [], now)):
                    code = s_["data"].get("code")
                    raise ValueError(f"Too late to skip day {n}: a match on "
                                     + (f"code {code}" if code else "today's slip")
                                     + " has already kicked off, so it stays in play and is tracked.")
            codes = []
            for x, s_ in slips:
                s_["data"].update(cancelled_at=now_iso(), cancel_reason=f"day {n} skipped", was_status=s_["status"],
                                  notified=True, early_open=False)
                s_["status"] = "cancelled"
                if not await self.history.save(s_):
                    raise ValueError("The history store didn't answer: nothing was skipped. Try again.")
                if s_["data"].get("code") and s_["data"].get("was_status") != "replaced":
                    codes.append(s_["data"]["code"])
                x["status"] = "cancelled"
            d["log"].append({"day": n, "date": self._today(), "status": "skipped", "note": "Skipped by you"
                             + (f" · cancelled {', '.join(codes)}" if codes else ""), "slip_id": "", "code": "",
                             "cancelled": codes})
            d["last_gen_date"] = self._today()
            await self.history.save(rec)
            return rec

    async def _rollover_result(self, slip: dict) -> None:
        sd = slip["data"]
        rec = await self.history.get(sd["rollover_id"])
        if not rec or rec["status"] != "active":
            return
        if self.is_ladder(rec):
            text = await self._ladder_result(slip, rec)
            if text:
                await self.send(f"{esc(ladder.rules_line(ladder.band_of(rec['data'])))}\n<b>{esc(text)}</b>",
                                test=rec["data"].get("test"))
            return
        d = rec["data"]
        entry = next((x for x in d["log"] if x.get("slip_id") == slip["id"]), None)
        if entry:
            entry["status"] = slip["status"]
            entry["settled_at"] = now_iso()
            early = [l["early"]["min"] for l in sd.get("legs") or [] if (l.get("early") or {}).get("min")]
            if early and slip["status"] == "won":
                entry["won_early"] = max(early)
        n, m = d["current_day"], d["days"]
        if slip["status"] in ("won", "void"):
            odds = sd.get("effective_odds") or sd["total_odds"]
            if d.get("value"):
                d["value"] = round(d["value"] * odds, 2)
            if entry is not None and d.get("value"):
                entry["bankroll"] = d["value"]
            d["current_day"] = n + 1
            if n >= m:
                rec["status"] = "completed"
                d["ended"] = now_iso()
                await self.send(f"<b>ROLLOVER COMPLETE!</b> {m}/{m} days landed at {d['target']:g} odds a day."
                                + (f"\nStake grew from <b>{d['stake']:,.0f}</b> to <b>{d['value']:,.0f}</b>." if d.get("stake") else ""),
                                test=d.get("test"))
            else:
                await self.send(f"Rollover: day {n}/{m} WON, done. Day {n + 1} slip comes tomorrow morning"
                                + (f" · stake now <b>{d['value']:,.0f}</b>" if d.get("value") else "") + ".",
                                test=d.get("test"))
        elif slip["status"] == "lost":
            rec["status"] = "busted"
            d["ended"] = now_iso()
            await self.send(f"<b>LOST</b> · Rollover busted on day {n}/{m}. Start a fresh plan any time with /rollover.",
                            test=d.get("test"))
        await self.history.save(rec)

    async def _ladder_result(self, slip: dict, rec: dict | None = None) -> str:
        """Apply a settled ladder day to the plan's money (ladder.apply_result) and return the plain-text outcome."""
        sd = slip["data"]
        rec = rec or await self.history.get(sd["rollover_id"])
        if not rec or rec["status"] != "active":
            return ""
        d = rec["data"]
        entry = next((x for x in d["log"] if x.get("slip_id") == slip["id"]), None)
        if any(r.get("slip_id") == slip["id"] for r in d.get("ledger") or []):
            return ""                                   # already applied (never twice)
        if entry:
            entry["status"] = slip["status"]
            entry["settled_at"] = now_iso()
        if slip["status"] not in ("won", "lost", "void"):
            await self.history.save(rec)
            return ""
        odds = sd.get("effective_odds") or sd.get("total_odds")
        row = ladder.apply_result(d, slip["status"], odds, date=(entry or {}).get("date") or self._today(),
                                  slip_id=slip["id"], code=sd.get("code") or "")
        if entry is not None:
            entry["savings"] = row["savings"]
            if row["restart_from"]:
                entry["restart_from"] = row["restart_from"]
        if row["ended"]:
            rec["status"] = "completed" if row["ended"] == "completed" else "busted"
            d["ended"] = now_iso()
            d["end_reason"] = "ladder complete" if row["ended"] == "completed" else "savings can't cover day 1"
        await self.history.save(rec)
        return ladder.outcome_text(row, d)

    async def _rollover_jobs(self, now: datetime) -> None:
        rec = await self.active_rollover()
        if not rec:
            return
        local = now.astimezone(TZ)
        d = rec["data"]
        if d.get("last_gen_date") == local.strftime("%Y-%m-%d"):
            return
        if not (MORNING_HOUR <= local.hour < LAST_GEN_HOUR):
            return
        if any(x.get("status") in ("pending", "check") for x in d["log"]):
            return
        await self.generate_day(rec)

    async def mark_day(self, result: str) -> dict | None:
        """Owner settles a day the tracker couldn't (status 'check'): result = won | lost."""
        rec = await self.active_rollover()
        if not rec or result not in ("won", "lost"):
            return None
        entry = next((x for x in reversed(rec["data"]["log"]) if x.get("status") in ("check", "pending")), None)
        if not entry or not entry.get("slip_id"):
            return None
        slip = await self.history.get(entry["slip_id"])
        if not slip:
            return None
        slip["status"] = result
        slip["data"]["manual"] = True
        slip["data"]["notified"] = True
        await self.history.save(slip)
        await self._rollover_result(slip)
        return await self.history.get(rec["id"])


    # ---- rollover tickets ---------------------------------------------------------
    async def rollover_tickets(self, plan: dict) -> list[dict]:
        """Every day's ticket of a plan (also replaced ones), oldest first, with status and the running bankroll.
        Status per ticket: pending | live | won | lost | check | void | replaced | no_slip | skipped."""
        slips = {r["id"]: r for r in await self.history.list_field("slip", "rollover_id", plan["id"], limit=200)}
        d = plan["data"]
        bank = d.get("stake")
        now = datetime.now(timezone.utc)
        log_ = d.get("log") or []
        latest = next((x for x in reversed(log_) if x.get("slip_id")), None)
        out = []
        for x in log_:
            rec = slips.get(x.get("slip_id") or "")
            sd = rec["data"] if rec else {}
            legs = sd.get("legs") or []
            st = rec["status"] if rec else x.get("status", "")
            if st == "pending" and any(l.get("status") in ("live", "won", "lost") or l.get("early") for l in legs):
                st = "live"
            t = {"day": x.get("day"), "date": x.get("date"), "status": st, "slip_id": x.get("slip_id") or "",
                 "code": sd.get("code") or x.get("code") or "", "total_odds": sd.get("total_odds") or x.get("total_odds"),
                 "effective_odds": sd.get("effective_odds"), "est_prob": sd.get("est_prob", x.get("est_prob")),
                 "note": x.get("note", ""), "legs": legs, "n_legs": len(legs) or x.get("legs") or 0,
                 "created_at": rec.get("created_at") if rec else "", "settled_at": sd.get("settled_at", ""),
                 "replaced_by": sd.get("replaced_by", ""), "replaces": sd.get("replaces", ""),
                 "refreshed": bool(sd.get("replaces")), "corrected": sd.get("corrected", "")}
            early = [l["early"]["min"] for l in legs if (l.get("early") or {}).get("min")]
            t["won_early"] = max(early) if early and st in ("won", "live") and all(
                l.get("status") in ("won", "void") for l in legs) else None
            if d.get("mode") == ladder.MODE:
                row = next((r for r in d.get("ledger") or [] if r.get("slip_id") == t["slip_id"] and t["slip_id"]),
                           None)
                if x.get("stake") and st not in ("no_slip", "skipped", "replaced", "cancelled"):
                    t["stake"] = x["stake"]
                    t["expected_return"] = round(x["stake"] * (t["total_odds"] or 1.0), 2)
                if row:
                    t.update(ledger=row, savings=row["savings"], saved=row["saved"],
                             restart_from=row.get("restart_from"))
                t["bankroll"] = None
            elif bank is not None and st not in ("no_slip", "skipped", "replaced", "cancelled"):
                odds = t["effective_odds"] or t["total_odds"] or 1.0
                t["stake"] = round(bank, 2)
                t["expected_return"] = round(bank * (t["total_odds"] or 1.0), 2)
                if st in ("won", "void"):
                    bank = round(bank * odds, 2)
                elif st == "lost":
                    bank = 0.0
                t["bankroll"] = bank
            elif bank is not None:
                t["stake"] = None
                t["bankroll"] = bank
            t["user_booked_at"] = sd.get("user_booked_at") or ""
            t["booked_label"] = f"Booked ({booked_hhmm(t['user_booked_at'])})" if t["user_booked_at"] else ""
            t["can_refresh"] = bool(plan["status"] == "active" and rec and rec["status"] == "pending"
                                    and latest is x and self._not_started(legs, now) and not t["user_booked_at"])
            t["can_mark_booked"] = bool(plan["status"] == "active" and rec and rec["status"] in ("pending", "check")
                                        and latest is x and t["code"] and not t["user_booked_at"])
            out.append(t)
        return out

    @staticmethod
    def _not_started(legs: list[dict], now: datetime) -> bool:
        kos = [_parse(l.get("kickoff", "")) for l in legs]
        if not legs or any(k is None for k in kos):
            return False
        return now < min(kos) and all(l.get("status") in ("pending", None, "") for l in legs)

    # ---- refresh picks -------------------------------------------------------------
    async def _refresh_target(self, slip_id: str) -> tuple[dict, dict, dict]:
        slip = await self.history.get(slip_id)
        if not slip or not slip["data"].get("rollover_id"):
            raise ValueError("That rollover slip wasn't found.")
        plan = await self.history.get(slip["data"]["rollover_id"])
        if not plan or plan["status"] != "active":
            raise ValueError("That plan isn't running any more.")
        if slip["status"] == "cancelled":
            raise ValueError("That day was skipped, so its code is cancelled. The next slip comes tomorrow morning.")
        if slip["data"].get("user_booked_at"):
            raise ValueError(f"You marked this code as booked ({booked_hhmm(slip['data']['user_booked_at'])}), so "
                             "it's locked: no Refresh or Different picks for this day.")
        if slip["status"] != "pending":
            raise ValueError("Only a pending day can be refreshed." if slip["status"] != "replaced"
                             else "That slip was already replaced: refresh the newest one.")
        latest = next((x for x in reversed(plan["data"]["log"]) if x.get("slip_id")), None)
        if not latest or latest.get("slip_id") != slip_id:
            raise ValueError("Only the current day's slip can be refreshed.")
        if not self._not_started(slip["data"]["legs"], datetime.now(timezone.utc)):
            raise ValueError("A match on this slip has already kicked off, so it can't be refreshed.")
        return slip, plan, latest

    async def refresh_day(self, slip_id: str, exclude_prev: bool = False) -> dict:
        """Rebuild today's rollover slip under the same rules with fresh prices.
        exclude_prev=True leaves out every previous selection so the new slip is different.
        Old slip unbooked -> replaced at once. Old slip booked -> preview; a new code only on refresh_confirm()."""
        slip, plan, _ = await self._refresh_target(slip_id)
        d = plan["data"]
        prev = {sel_key(l) for l in slip["data"]["legs"]}
        res = await self._build_slip(d, exclude=prev if exclude_prev else None, fresh=True)
        if not res["legs"]:
            if d.get("mode") == ladder.MODE:
                return {"status": "none", "note": ("No different valid slip exists right now under the ladder rules "
                                                   "(top leagues, every leg market and stats model >=85%, "
                                                   f"{ladder.band_text(ladder.band_of(d))} odds, no unders, "
                                                   "full match only). Your current slip stays."), "slip": res}
            return {"status": "none", "note": ("No different valid slip exists right now under the same rules "
                                               f"(top leagues, every leg market and stats model ≥85%, ~{d['target']:g} odds"
                                               + ("" if d.get("allow_unders") else ", no unders")
                                               + "). Your current slip stays."), "slip": res}
        if {sel_key(l) for l in res["legs"]} == prev:
            return {"status": "same", "note": ("Fresh prices give the same picks: they're still the strongest. "
                                               "Tap Different picks to leave them out."), "slip": res}
        if slip["data"].get("code"):
            token = new_id("rf")
            self._previews = {k: v for k, v in self._previews.items() if time.time() - v["ts"] < 900}
            self._previews[token] = {"slip_id": slip_id, "res": res, "ts": time.time()}
            return {"status": "preview", "token": token, "slip": res, "old_code": slip["data"]["code"],
                    "old_id": slip_id}
        new = await self._replace_day(slip, plan, res, "")
        return {"status": "replaced", "record": new, "slip": res, "old_id": slip_id}

    def edit_preview(self, slip_id: str, res: dict) -> str:
        """Store an edited rollover slip (AI / reply edit) as a preview; it is booked and replaces the day only on
        refresh_confirm(token), exactly like a refreshed slip."""
        token = new_id("rf")
        self._previews = {k: v for k, v in self._previews.items() if time.time() - v["ts"] < 900}
        self._previews[token] = {"slip_id": slip_id, "res": res, "ts": time.time(), "edited": True}
        return token

    def preview(self, token: str) -> dict | None:
        pv = self._previews.get(token)
        return pv if pv and time.time() - pv["ts"] <= 900 else None

    async def refresh_confirm(self, token: str) -> dict:
        """Explicit confirm: book the previewed slip (new code), mark the old booked slip replaced."""
        pv = self._previews.get(token)
        if not pv or time.time() - pv["ts"] > 900:
            raise ValueError("That preview expired. Tap Refresh picks again.")
        slip, plan, _ = await self._refresh_target(pv["slip_id"])
        res = pv["res"]
        now = datetime.now(timezone.utc)
        if not self._not_started(res["legs"], now + timedelta(minutes=2)):
            raise ValueError("A match on the new slip is about to start. Tap Refresh picks again.")
        self._previews.pop(token, None)
        code = await self.s.bookmaker.book([Selection(l["event_id"], l["market_id"], l.get("specifier") or "",
                                                      l["outcome_id"]) for l in res["legs"]])
        new = await self._replace_day(slip, plan, res, code)
        return {"status": "replaced", "record": new, "slip": res, "code": code, "old_id": slip["id"],
                "old_code": slip["data"].get("code")}

    async def _replace_day(self, slip: dict, plan: dict, res: dict, code: str) -> dict:
        d = plan["data"]
        n = slip["data"].get("rollover_day") or d["current_day"]
        new = await self.record(res["legs"], code, "rollover", "rollover", self._label(d) + (" · 80% fallback" if res.get("fallback") else "") + (" · widened" if res.get("widened") else ""),
                                res["total_odds"], res["est_prob"], test=d.get("test"), rollover_id=plan["id"],
                                rollover_day=n, target=float(d["target"]))
        if not new:
            raise ValueError("The history store didn't answer: nothing was replaced.")
        new["data"]["replaces"] = slip["id"]
        await self.history.save(new)
        slip["status"] = "replaced"
        slip["data"].update(replaced_by=new["id"], replaced_at=now_iso(), notified=True)
        await self.history.save(slip)
        for x in d["log"]:
            if x.get("slip_id") == slip["id"]:
                x["status"] = "replaced"
                x["replaced_by"] = new["id"]
        entry = {"day": n, "date": self._today(), "status": "pending", "note": "Refreshed picks", "slip_id": new["id"],
                 "code": code, "total_odds": res["total_odds"], "est_prob": res["est_prob"], "legs": len(res["legs"]),
                 "refreshed": True}
        if d.get("value"):
            entry.update(stake=d["value"], expected_return=round(d["value"] * res["total_odds"], 2))
        d["log"].append(entry)
        await self.history.save(plan)
        return new

    async def _ladder_correction(self, slip: dict, rec: dict) -> None:
        """A ladder day called early changed at full time (VAR / feed correction, rare). When that day is still the
        plan's latest money event, undo it and apply the corrected result; a later day's code that hasn't kicked off
        is cancelled (its stake changes). Otherwise the plan is flagged for a manual check and nothing is guessed."""
        d = rec["data"]
        led = d.get("ledger") or []
        row = next((r for r in led if r.get("slip_id") == slip["id"]), None)
        if not row or rec["status"] not in ("active", "completed", "busted"):
            await self.history.save(rec)
            return
        if led[-1] is not row:
            d["needs_check"] = f"day {row['day']} corrected to {slip['status']} after later days settled"
            await self.history.save(rec)
            await self.send(f"{esc(ladder.rules_line(ladder.band_of(d)))}\n<b>Ladder check needed</b>: day {row['day']} was corrected "
                            f"to {esc(slip['status'])} at full time, after later days settled. The ledger was not "
                            "changed automatically.", test=d.get("test"))
            return
        later = [x for x in d["log"] if x.get("slip_id") and x.get("slip_id") != slip["id"]
                 and x.get("status") in ("pending", "replaced") and (x.get("date") or "") >= (row.get("date") or "")]
        for x in later:
            s_ = await self.history.get(x["slip_id"])
            if s_ and s_["status"] == "pending":
                if not self._not_started(s_["data"].get("legs") or [], datetime.now(timezone.utc)):
                    d["needs_check"] = f"day {row['day']} corrected while the next code was already in play"
                    await self.history.save(rec)
                    await self.send(f"{esc(ladder.rules_line(ladder.band_of(d)))}\n<b>Ladder check needed</b>: day {row['day']} was "
                                    f"corrected to {esc(slip['status'])} at full time while the next code is already "
                                    "in play. The ledger was not changed automatically.", test=d.get("test"))
                    return
                s_["status"] = "cancelled"
                s_["data"].update(cancelled_at=now_iso(), cancel_reason="previous day corrected", notified=True)
                await self.history.save(s_)
                x["status"] = "cancelled"
        led.pop()
        d.update(current_day=row["day"], value=row["stake"], savings=row["savings_before"])
        if row.get("restart_from"):
            d["restarts"] = max(0, int(d.get("restarts") or 0) - 1)
        if rec["status"] != "active":
            rec["status"] = "active"
            d.pop("ended", None)
            d.pop("end_reason", None)
        if d.get("won_total") and row.get("ended") == "completed":
            d["won_total"] = 0.0
        text = await self._ladder_result(slip, rec)
        await self.send(f"{esc(ladder.rules_line(ladder.band_of(d)))}\n<b>Ladder corrected</b>: {esc(text)}", test=d.get("test"))

    async def _rollover_correction(self, slip: dict) -> None:
        """A day called early changed at full time (rare: VAR / feed correction). Keep the plan honest."""
        rec = await self.history.get(slip["data"]["rollover_id"])
        if not rec:
            return
        d = rec["data"]
        entry = next((x for x in d["log"] if x.get("slip_id") == slip["id"]), None)
        if entry:
            entry["status"] = slip["status"]
            entry["note"] = "Corrected at full time"
        if d.get("mode") == ladder.MODE:
            await self._ladder_correction(slip, rec)
            return
        if slip["status"] == "lost" and rec["status"] in ("active", "completed"):
            rec["status"] = "busted"
            d["ended"] = now_iso()
            d["end_reason"] = "corrected at full time"
        await self.history.save(rec)


def is_test_cook(rec: dict) -> bool:
    d = (rec or {}).get("data") or {}
    return bool(d.get("test")) and not d.get("rollover_id") and d.get("source") == "cook"


def ladder_day_text(d: dict, res: dict, code: str, note: str = "") -> str:
    """Telegram HTML for a ladder day's code: Rules line, day, stake -> return, savings, legs with est + reason."""
    n = d["current_day"]
    stake = float(d.get("value") or 0)
    band = ladder.band_of(d)
    nxt = ladder.stake_for(n + 1, d["start"], band) if n < ladder.DAYS else None
    lines = [esc(res.get("rules_line") or ladder.rules_line(band)),
             f"<b>Ladder day {n}/{ladder.DAYS}</b> · start {d['start']:,.0f}" + (f"\nCode <code>{esc(code)}</code>"
                                                                                  if code else ""), RULE]
    for i, l in enumerate(res["legs"], 1):
        lines.append(leg_lines(l, i, why=True))
    ret = stake * res["total_odds"]
    lines += [RULE, f"<b>Total odds <code>{res['total_odds']:.2f}</code></b> · est. hit chance <b>{res['est_prob']:.0%}</b>"
              f" · {len(res['legs'])} legs",
              f"Stake <b>{stake:,.0f}</b> -> <b>{ret:,.0f}</b> if it lands"
              + (f" · next stake {nxt:,.0f}, save {max(0.0, ret - nxt):,.0f}" if nxt else " · the last day"),
              f"Savings now {float(d.get('savings') or 0):,.0f} · restarts {int(d.get('restarts') or 0)}"]
    if res.get("note"):
        lines.append("Note: " + esc(res["note"]))
    if note and note != res.get("note"):
        lines.append("Note: " + esc(note))
    lines.append("<i>Estimates from prices + team stats, not guarantees. 18+.</i>")
    return "\n".join(lines)


def booked_hhmm(iso: str) -> str:
    """'HH:MM WAT' (local time) of a stored UTC time."""
    t = _parse(iso or "")
    if t is None:
        return ""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    return t.astimezone(TZ).strftime("%H:%M ") + (t.astimezone(TZ).tzname() or "WAT")


def day_markup(slip_id: str, booked: bool, code: str | None = None, placed_at: str | None = None):
    """Telegram buttons under a rollover day's slip: open the code in the SportyBet app (url button, so the OS hands
    the app-claimed link to the app), Booked (the owner placed the code; afterwards it reads 'Booked (HH:MM WAT)' and
    does nothing), book (if no code yet), slip image and Skip today (hidden once the code is marked booked)."""
    from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
    from bookmakers import sportybet_share_url
    rows = []
    if code:
        top = [Btn("Open in SportyBet", url=sportybet_share_url(code))]
        if placed_at:
            top.append(Btn(f"Booked ({booked_hhmm(placed_at)})", callback_data="NOOP"))
        else:
            top.append(Btn("Booked", callback_data=f"BK|{slip_id}"[:64]))
        rows.append(top)
    if not booked:
        rows.append([Btn("Book this day", callback_data=f"HB|{slip_id}")])
    last = [Btn("Slip image", callback_data=f"IMG|h|{slip_id}"[:64])]
    if not placed_at:
        last.append(Btn("Skip today", callback_data="RO|skip"))
    rows.append(last)
    return Kb(rows)


def img_markup(record_id: str):
    """Slip image button under a result ping (won / lost / correction) for that history record."""
    from telegram import InlineKeyboardButton as Btn, InlineKeyboardMarkup as Kb
    return Kb([[Btn("Slip image", callback_data=f"IMG|h|{record_id}"[:64])]])
