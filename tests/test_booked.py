"""Booked button on a rollover day (2026-12-15): the owner marks the day's code as placed; the time is saved on the
slip and the plan's day entry, the button reads 'Booked (HH:MM WAT)' and does nothing, Skip today is hidden and
refused, Refresh / Different picks are refused, settlement and the next day are unchanged. Owner only. Offline.
Run: python tests/test_booked.py"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "0:test")
os.environ["SUPABASE_URL"] = ""
os.environ["OWNER_TELEGRAM_ID"] = "1"
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import test_ladder as TL  # noqa: E402  (fakes: bot, bookmaker, scanner, canned slip)
from test_ladder import EMOJI  # noqa: E402

FAILS: list[str] = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


class Bot(TL.FakeBot):
    def __init__(self):
        super().__init__()
        self.edits = []

    async def edit_message_reply_markup(self, chat_id=None, message_id=None, reply_markup=None, **kw):
        self.edits.append((chat_id, message_id, reply_markup))
        return True


def btns(kb):
    return [(b.text, b.callback_data, b.url) for row in kb.inline_keyboard for b in row]


async def flow():
    from storage import Storage
    from tracker import Tracker, booked_hhmm, day_markup
    st = Storage(os.path.join(tempfile.mkdtemp(), "t.sqlite3"))
    sv = SimpleNamespace(storage=st, bookmaker=TL.FakeBook(), scanner=TL.FakeScanner())

    async def find_event(eid):
        return None
    sv.find_event = find_event
    tr = Tracker(sv)
    tr.bot = Bot()
    tr.ping_tests = True
    rec, day = await tr.create_ladder(1000, band=TL.L)
    sid = day["slip_id"]
    kb = tr.bot.sent[0][2]
    b = btns(kb)
    texts = [x[0] for x in b]
    check("Booked" in texts and ("Booked", f"BK|{sid}", None) in b, "day message: Booked button (BK|slip)")
    check(texts[:2] == ["Open in SportyBet", "Booked"], "Booked sits next to Open in SportyBet")
    check("Skip today" in texts and "Slip image" in texts, "Slip image + Skip today still there")
    plan = await tr.history.get(rec["id"])
    check(plan["data"]["log"][-1].get("msg_id") == 1, "day message id stored on the day entry")
    check(not tr.day_locked(plan), "not locked before the tap")
    tix = await tr.rollover_tickets(plan)
    check(tix[-1]["can_mark_booked"] and tix[-1]["can_refresh"] and not tix[-1]["booked_label"],
          "tickets: can_mark_booked before the tap")

    now = datetime(2026, 12, 15, 13, 5, tzinfo=timezone.utc)          # 14:05 WAT
    res = await tr.mark_booked(sid, now=now)
    check(res["booked_at"].startswith("2026-12-15T13:05") and not res["already"], "booked time saved (UTC)")
    check(booked_hhmm(res["booked_at"]) == "14:05 WAT", f"shown as 14:05 WAT ({booked_hhmm(res['booked_at'])})")
    slip = await tr.history.get(sid)
    plan = await tr.history.get(rec["id"])
    check(slip["data"]["user_booked_at"] == res["booked_at"] and plan["data"]["log"][-1]["user_booked_at"]
          == res["booked_at"], "saved on the slip and the plan's day entry")
    again = await tr.mark_booked(sid, now=now + timedelta(hours=1))
    check(again["already"] and again["booked_at"] == res["booked_at"], "second tap keeps the first time")
    check(tr.day_locked(plan), "plan day locked")

    kb2 = day_markup(sid, True, slip["data"]["code"], res["booked_at"])
    b2 = btns(kb2)
    check(("Booked (14:05 WAT)", "NOOP", None) in b2, "button reads Booked (14:05 WAT), callback does nothing")
    check(not any(x[0] == "Skip today" for x in b2) and any(x[0] == "Slip image" for x in b2),
          "Skip today hidden, Slip image kept")
    check(not any(EMOJI.search(x[0]) for x in b2), "no emoji on the buttons")
    ok = await tr.booked_markup_sync(res)
    check(ok and tr.bot.edits and tr.bot.edits[-1][1] == 1, "Mini App tap edits the stored Telegram message")

    try:
        await tr.skip_day()
        check(False, "skip refused once booked")
    except ValueError as exc:
        check("marked booked" in str(exc) and "can't be skipped" in str(exc), f"skip refused: {exc}")
    for exclude in (False, True):
        try:
            await tr.refresh_day(sid, exclude_prev=exclude)
            check(False, "refresh refused once booked")
        except ValueError as exc:
            check("marked this code as booked" in str(exc) and "Different picks" in str(exc),
                  f"{'Different picks' if exclude else 'Refresh'} refused")
    tix = await tr.rollover_tickets(plan)
    check(not tix[-1]["can_refresh"] and not tix[-1]["can_mark_booked"] and tix[-1]["booked_label"]
          == "Booked (14:05 WAT)", "tickets: booked label, no refresh / mark")

    # settlement and the next day are unchanged
    s = await tr.history.get(sid)
    past = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    for l in s["data"]["legs"]:
        l.update(kickoff=past, status="won", score="2-0")
    await tr.history.save(s)
    await tr.tick(only_id=sid)
    s = await tr.history.get(sid)
    plan = await tr.history.get(rec["id"])
    check(s["status"] == "won" and plan["data"]["current_day"] == 2, "booked day settles WON, plan on day 2")
    check(not tr.day_locked(plan), "settled day no longer locks the plan")
    plan["data"]["last_gen_date"] = ""
    await tr.history.save(plan)
    n0 = len(tr.bot.sent)
    await tr.generate_day(plan)
    new = tr.bot.sent[n0:]
    day2 = [m for m in new if "day 2/16" in m[1]]
    check(day2 and any(x[0] == "Booked" for x in btns(day2[0][2])) and any(x[0] == "Skip today" for x in btns(day2[0][2])),
          "day 2 message: fresh Booked + Skip today")

    # errors: a replaced / old day can't be marked
    try:
        await tr.mark_booked(sid)
        check(True, "already-booked old day: returns the saved time")
    except ValueError:
        check(False, "already-booked old day: returns the saved time")
    return tr


async def owner_only(tr):
    import handlers
    calls = []

    class Q:
        def __init__(self, uid):
            self.from_user = SimpleNamespace(id=uid)
            self.message = SimpleNamespace(message_id=99, chat_id=uid)
            self.answers, self.edited = [], None

        async def answer(self, text=None, show_alert=False):
            self.answers.append(text)

        async def edit_message_reply_markup(self, kb):
            self.edited = kb

    orig = tr.mark_booked

    async def spy(sid, now=None):
        calls.append(sid)
        return await orig(sid, now)
    tr.mark_booked = spy
    ctx = SimpleNamespace(bot_data={"services": SimpleNamespace(tracker=tr, storage=tr.s.storage)},
                          application=SimpleNamespace(bot_data={}))
    handlers.svc = lambda c: c.bot_data["services"]
    plan = await tr.active_rollover()
    sid = next(x["slip_id"] for x in reversed(plan["data"]["log"]) if x.get("slip_id"))
    q = Q(555)
    await handlers._mark_booked(q, ctx, sid)
    check(not calls and q.edited is None and "Only the owner" in (q.answers[-1] or ""), "a non-owner tap does nothing")
    q = Q(1)
    await handlers._mark_booked(q, ctx, sid)
    b = btns(q.edited) if q.edited else []
    check(calls == [sid] and any(x[0].startswith("Booked (") and x[1] == "NOOP" for x in b)
          and not any(x[0] == "Skip today" for x in b), "owner tap: saved, message edited to Booked (HH:MM WAT)")
    k = handlers.ro_kb(True, tr.day_locked(await tr.active_rollover()))
    check(not any(x[0] == "Skip today" for x in btns(k)), "rollover menu hides Skip today once booked")


def main():
    tr = asyncio.run(flow())
    asyncio.run(owner_only(tr))
    print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
