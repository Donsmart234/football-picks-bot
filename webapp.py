"""Telegram Mini App: static UI at /app (Cook + Rollover) plus a same-origin JSON API at /api/*.

Every /api/* call must carry the header X-Telegram-Init-Data (Telegram.WebApp.initData). It is validated with
HMAC-SHA256 as documented by Telegram (secret = HMAC_SHA256(key="WebAppData", msg=bot_token)), must be younger
than 24h, and its user.id must be the bot owner. Anything else gets 403. Server-side checks may use X-Admin-Token
(ADMIN_TOKEN, >= 24 chars); admin calls never message Telegram.
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl

from aiohttp import web

import config
import cookparse
import model
from bookmakers import BookingError
from services import TZ, Services

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).resolve().parent / "webapp_static"
MAX_AGE = 24 * 3600
ASSET_TYPES = {".js": "application/javascript", ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml",
               ".jpg": "image/jpeg", ".woff2": "font/woff2"}
DISCLAIMER = "Estimates, not guarantees. 18+. Bet only what you can afford to lose."


# ------------------------------------------------------------------ initData
def validate_init_data(init_data: str, bot_token: str, owner_id: int | None,
                       max_age: int = MAX_AGE, now: float | None = None) -> dict | None:
    """Return the parsed user dict when initData is authentic, fresh and from the owner, else None."""
    if not owner_id:
        return None
    user = validate_init_data_any(init_data, bot_token, max_age, now)
    if user is None or int(user.get("id", 0) or 0) != int(owner_id):
        return None
    return user


def validate_init_data_any(init_data: str, bot_token: str, max_age: int = MAX_AGE,
                           now: float | None = None) -> dict | None:
    """Authentic + fresh initData from any Telegram user (the caller decides what that user may do)."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = parse_qsl(init_data, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None
    data = dict(pairs)
    if len(data) != len(pairs):  # duplicate keys: reject
        return None
    received = data.pop("hash", "")
    if not received:
        return None
    check = "\n".join(f"{k}={data[k]}" for k in sorted(data))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received.lower()):
        return None
    try:
        auth_date = int(data.get("auth_date", "0"))
        user = json.loads(data.get("user", "{}"))
    except (ValueError, TypeError):
        return None
    now = time.time() if now is None else now
    if auth_date <= 0 or now - auth_date > max_age or auth_date - now > 300:
        return None
    if not isinstance(user, dict) or not int(user.get("id", 0) or 0):
        return None
    return user


def sign_init_data(fields: dict, bot_token: str) -> str:
    """Build a signed initData string (used by tests only)."""
    from urllib.parse import urlencode
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    h = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode({**fields, "hash": h})




def _band_param(v):
    """A ladder band from an API value: "1.5-2", [1.5, 2.0] or empty (None = the default). Raises ValueError."""
    import ladder
    if v in (None, "", []):
        return None
    if isinstance(v, (list, tuple)) and len(v) == 2:
        return ladder.check_band(v[0], v[1])
    b = ladder.parse_band(str(v))
    if not b:
        raise ValueError("band must be an odds range like 1.5-2")
    return b


async def live_cook_events(services) -> set:
    """Event ids sitting in another live (pending) cook slip that isn't a test: a new cook leaves them out so one
    match can't sink several slips (user's rule 2026-12-15)."""
    tr = getattr(services, "tracker", None)
    if not tr:
        return set()
    try:
        recs = await tr.history.list("slip", ["pending"], limit=100)
    except Exception:
        return set()
    out = set()
    for r in recs:
        d = r.get("data") or {}
        if d.get("source") != "cook" or d.get("test"):
            continue
        out |= {str(l.get("event_id")) for l in d.get("legs") or []
                if l.get("event_id") and l.get("status") in (None, "", "pending", "live")}
    return out


async def record_cook(services, res: dict, test: bool = False) -> dict | None:
    """Save a booked cook in the history (settled + result ping later). Admin test bookings are never saved."""
    tr = getattr(services, "tracker", None)
    if test or not tr or not res.get("code"):
        return None
    rec = await tr.record(res["legs"], res["code"], "cook", res.get("mode") or "cook", res.get("label") or "Cook",
                          res.get("total_odds"), res.get("est_prob"))
    if rec:
        res["record_id"] = rec["id"]
    return rec


class MiniApp:
    def __init__(self, services: Services, bot_token: str | None = None, owner_id: int | None = None):
        self.s = services
        self.bot_token = bot_token if bot_token is not None else config.TELEGRAM_BOT_TOKEN
        self._owner_id = owner_id
        self._assets: dict[str, tuple[bytes, bytes, str]] = {}
        self._index: bytes | None = None
        self._img_tokens: dict[str, tuple[float, str, str]] = {}
        self._img_jpg: dict[str, bytes] = {}
        self._jobs: dict[str, dict] = {}
        self._what_if_lock = asyncio.Lock()

    def owner_id(self) -> int | None:
        return self._owner_id or config.OWNER_TELEGRAM_ID or self.s.storage.get_owner()

    def _admin(self, request: web.Request) -> bool:
        tok = os.environ.get("ADMIN_TOKEN", "").strip()
        got = request.headers.get("X-Admin-Token", "")
        return bool(tok) and len(tok) >= 24 and hmac.compare_digest(tok, got)

    @web.middleware
    async def auth(self, request: web.Request, handler):
        if request.path.startswith("/api/"):
            user = validate_init_data(request.headers.get("X-Telegram-Init-Data", ""), self.bot_token,
                                      self.owner_id())
            if user is None and self._admin(request):
                user = {"id": self.owner_id() or 0, "admin": True, "via_token": True}
            if request.path.startswith("/api/admin/") and not (user or {}).get("admin"):
                user = None
            if user is None:
                return web.json_response({"error": "forbidden"}, status=403)
            request["tg_user"] = user
            try:
                return await handler(request)
            except web.HTTPException:
                raise
            except Exception as exc:              # every /api/* answer is JSON with a plain message, never a stack
                log.warning("api %s failed: %s", request.path, exc, exc_info=True)
                return web.json_response({"error": "Something went wrong on my side. Try again in a minute."},
                                         status=500)
        return await handler(request)

    def register(self, app: web.Application) -> None:
        app.middlewares.append(self.auth)
        app.router.add_get("/app", self.index)
        app.router.add_get("/app/", self.index)
        app.router.add_get("/app/{name:[a-z0-9_.-]+\\.(?:js|css|svg|png|jpg|woff2)}", self.asset)
        app.router.add_post("/api/cook", self.cook)
        app.router.add_get("/api/cook/options", self.cook_options)
        app.router.add_get("/api/cook/job", self.cook_job)
        app.router.add_get("/api/rollover", self.rollover_get)
        app.router.add_get("/api/rollover/tickets", self.rollover_tickets)
        app.router.add_post("/api/rollover", self.rollover_post)
        app.router.add_get("/api/ladder/plan", self.ladder_plan)
        app.router.add_post("/api/slipimg", self.slipimg)
        app.router.add_post("/api/slipimg/send", self.slipimg_send)
        app.router.add_post("/api/slipimg/prepare", self.slipimg_prepare)
        app.router.add_get("/slipimg/{token:[A-Za-z0-9_-]{16,40}}.{ext:png|jpg}", self.slipimg_file)
        app.router.add_get("/api/admin/diag", self.diag)
        app.router.add_post("/api/admin/ladder_preview", self.admin_ladder_preview)
        app.router.add_post("/api/admin/ladder_week", self.admin_ladder_week)
        app.router.add_get("/api/admin/job", self.admin_job)
        app.router.add_post("/api/admin/tick", self.admin_tick)
        app.router.add_get("/api/admin/sb", self.admin_sb)
        app.router.add_get("/api/admin/slip", self.admin_slip)
        app.router.add_post("/api/admin/slip_test", self.admin_slip_test)

    # ---- static -----------------------------------------------------------------
    def _version(self) -> str:
        h = hashlib.sha1()
        for n in ("app.js", "app.css"):
            p = STATIC_DIR / n
            if p.is_file():
                h.update(p.read_bytes())
        return h.hexdigest()[:10]

    async def index(self, request: web.Request) -> web.StreamResponse:
        """index.html with content-hashed asset URLs (so the assets themselves can be cached for a year)."""
        if self._index is None:
            html = (STATIC_DIR / "index.html").read_text()
            self._index = re.sub(r"\?v=[A-Za-z0-9_]+", "?v=" + self._version(), html).encode()
        resp = web.Response(body=self._index, content_type="text/html", headers={"Cache-Control": "no-cache"})
        resp.enable_compression()
        return resp

    async def asset(self, request: web.Request) -> web.StreamResponse:
        name = request.match_info["name"]
        hit = self._assets.get(name)
        if hit is None:
            path = STATIC_DIR / name
            if not path.is_file():
                raise web.HTTPNotFound()
            raw = path.read_bytes()
            etag = '"' + hashlib.sha1(raw).hexdigest()[:16] + '"'
            hit = (raw, gzip.compress(raw, 9) if path.suffix in (".js", ".css", ".svg") else b"", etag)
            self._assets[name] = hit
        raw, gz, etag = hit
        versioned = bool(request.query.get("v"))
        headers = {"ETag": etag, "Vary": "Accept-Encoding",
                   "Cache-Control": "public, max-age=31536000, immutable" if versioned else "public, max-age=3600"}
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304, headers=headers)
        ctype = ASSET_TYPES.get(Path(name).suffix, "application/octet-stream")
        if gz and "gzip" in request.headers.get("Accept-Encoding", ""):
            headers["Content-Encoding"] = "gzip"
            return web.Response(body=gz, headers={**headers, "Content-Type": ctype})
        return web.Response(body=raw, headers={**headers, "Content-Type": ctype})

    @staticmethod
    def _gz(resp: web.Response) -> web.Response:
        resp.enable_compression()  # gzip/deflate when the webview accepts it (~300 KB JSON -> ~40 KB)
        return resp

    async def _json(self, request: web.Request) -> dict:
        try:
            data = await request.json()
        except Exception:
            raise web.HTTPBadRequest(text='{"error":"invalid JSON"}', content_type="application/json")
        if not isinstance(data, dict):
            raise web.HTTPBadRequest(text='{"error":"invalid JSON"}', content_type="application/json")
        return data


    # ---- cook -------------------------------------------------------------------
    async def cook_options(self, request: web.Request) -> web.Response:
        from fancy_markets import CATALOGUE
        return web.json_response({
            "modes": {"normal": [4.5, 5.5], "fancy": [20, 50], "mega": [500, 1000]},
            "windows": ["48h", "today", "tomorrow", "weekend", "week"],
            "markets": ["no penalty", "cards", "corners", "3 in a row", "lead by 3", "red card", "clean sheet",
                        "both halves", "GG", "over 1.5", "over 2.5", "home win", "double chance", "draw no bet"],
            "leagues": [n for _, _, n in cookparse.COMPETITIONS],
            "catalogue": {k: {"name": v.name, "group": v.group, "outcomes": v.outcomes} for k, v in CATALOGUE.items()},
            "min_p": __import__("cook").MIN_P})

    async def _cook_run(self, data: dict, admin: bool, progress=None, via_token: bool = False) -> dict:
        req = cookparse.from_fields(data)
        if req is None:
            return {"ok": False, "error": "Tell me what to cook (fancy, mega, or odds like 5)."}
        if req.mode == "market" and not req.markets:
            return {"ok": False, "error": "Pick at least one market (e.g. GG, over 1.5, no penalty)."}
        exclude = {str(x) for x in (data.get("exclude") or [])[:200]}
        used = {str(x) for x in (data.get("used_events") or [])[:100]}
        avoid = await live_cook_events(self.s)
        res = await self.s.cooker.cook(req, exclude=exclude, used_events=used, progress=progress, avoid_events=avoid)
        if data.get("list") and admin:              # preview: nothing booked, saved or sent
            res["preview"] = True
            return res
        if res.get("legs"):
            res = await self.s.cooker.book(res)
            # admin-token cooks (sandbox / scripts) are always tests: never tracked or settle-pinged
            await record_cook(self.s, res, test=(bool(data.get("test")) and admin) or via_token)
            if (bool(data.get("test")) and admin) or via_token:
                res["test"] = True
            res["link"] = f"https://www.sportybet.com/?shareCode={res['code']}&c=ng" if res.get("code") else ""
        return res

    async def cook(self, request: web.Request) -> web.Response:
        """Cook and book one code: {mode, odds, window, leagues, markets, teams, text, exclude, used_events}.
        Admin only: {"list": true} = preview (nothing booked), {"test": true} = book but don't save,
        {"async": true} = run as a job (GET /api/admin/job?id=)."""
        data = await self._json(request)
        admin = bool(request["tg_user"].get("admin"))
        via = bool(request["tg_user"].get("via_token"))
        if data.get("async"):
            # background job (the Mini App always cooks this way): a long cook can't hit a proxy timeout; the app
            # polls GET /api/cook/job?id= for pct / stage / result
            job: dict = {}

            async def progress(pct: int, stage: str) -> None:
                job.update(pct=int(pct), stage=str(stage))
            jid = self._start_job(self._cook_run(data, admin, progress, via), uid=request["tg_user"].get("id"),
                                  plain_error="Cooking failed on my side. Try again.")
            job = self._jobs[jid]
            job.update(pct=2, stage="starting")
            return web.json_response({"job": jid})
        try:
            res = await self._cook_run(data, admin, via_token=via)
        except Exception as exc:
            log.warning("cook failed: %s", exc, exc_info=True)
            return web.json_response({"ok": False, "error": "Cooking failed on my side. Try again."}, status=500)
        return self._gz(web.json_response(res))

    def _start_job(self, coro, uid=None, plain_error: str = "") -> str:
        jid = secrets.token_urlsafe(9)
        job = {"status": "running", "started": time.time(), "uid": uid}
        self._jobs[jid] = job

        async def run():
            try:
                job["result"] = await coro
                job["status"] = "done"
            except Exception as exc:
                log.warning("job failed: %s", exc, exc_info=True)
                job.update(status="failed", error=plain_error or f"{exc.__class__.__name__}: {str(exc)[:200]}")
            job["seconds"] = round(time.time() - job["started"], 1)
        job["task"] = asyncio.create_task(run())
        for k in [k for k, v in self._jobs.items() if time.time() - v["started"] > 3600]:
            self._jobs.pop(k, None)
        return jid

    async def cook_job(self, request: web.Request) -> web.Response:
        """Poll a Mini App cook job: {status: running | done | failed, pct, stage, result | error}."""
        job = self._jobs.get(request.query.get("id", ""))
        user = request["tg_user"]
        if not job or (job.get("uid") != user.get("id") and not user.get("admin")):
            return web.json_response({"status": "failed", "error": "That cook is no longer on the server (it may have "
                                      "restarted). Tap Cook again."}, status=404)
        out = {k: v for k, v in job.items() if k not in ("task", "uid")}
        if out["status"] == "done":
            out["pct"], out["stage"] = 100, "done"
        return self._gz(web.json_response(out))

    async def admin_job(self, request: web.Request) -> web.Response:
        job = self._jobs.get(request.query.get("id", ""))
        if not job:
            return web.json_response({"error": "no such job"}, status=404)
        return self._gz(web.json_response({k: v for k, v in job.items() if k not in ("task", "uid")}))

    # ---- ladder previews (admin, nothing booked) -------------------------------------
    async def admin_ladder_preview(self, request: web.Request) -> web.Response:
        data = await self._json(request)
        day = str(data.get("day") or "today")
        if day not in ("today", "tomorrow", "24h", "48h") and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            return web.json_response({"error": "day: today | tomorrow | 24h | 48h | YYYY-MM-DD"}, status=400)
        try:
            band = _band_param(data.get("band"))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        what_if = data.get("what_if_min_p")
        if what_if not in (None, ""):
            # preview-only "what if the Safe bar were X": same cached pool, nothing booked or saved, bar restored after
            try:
                wp = float(what_if)
            except (TypeError, ValueError):
                return web.json_response({"error": "what_if_min_p: a number 0.70-0.95"}, status=400)
            if not 0.70 <= wp <= 0.95:
                return web.json_response({"error": "what_if_min_p: a number 0.70-0.95"}, status=400)
            import ladder
            import safety
            sc = self.s.scanner
            async with self._what_if_lock:
                pool = await sc.pool(day)                        # the cached pool: no extra SportyBet calls
                await sc.ensure_stats(pool, list(pool.events))
                notes = {id(l): l.safe_note for ls in pool.legs.values() for l in ls}
                old = (ladder.MIN_P, safety.SAFE_MIN_P)
                ladder.MIN_P = safety.SAFE_MIN_P = wp
                try:
                    for eid, ls in pool.legs.items():
                        if eid in pool.forms:
                            for l in ls:
                                l.safe_note = safety.leg_problem(l, pool.forms[eid], min_p=wp)
                    res = await sc.ladder_slip(day=day, fresh=False, band=band)
                finally:
                    ladder.MIN_P, safety.SAFE_MIN_P = old
                    for ls in pool.legs.values():
                        for l in ls:
                            if id(l) in notes:
                                l.safe_note = notes[id(l)]
            return self._gz(web.json_response({"preview": True, "booked": False, "what_if_min_p": wp,
                                               "live_min_p": old[0], **res}))
        res = await self.s.scanner.ladder_slip(day=day, fresh=bool(data.get("fresh")), band=band)
        return self._gz(web.json_response({"preview": True, "booked": False, **res}))

    async def admin_ladder_week(self, request: web.Request) -> web.Response:
        """Job: for each of the next 7 local days, would a safe ladder code exist in the band? Nothing booked."""
        data = await self._json(request)
        try:
            band = _band_param(data.get("band"))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        days = int(data.get("days") or 7)

        async def run():
            out = []
            today = datetime.now(TZ).date()
            for i in range(max(1, min(days, 8))):
                d = (today + timedelta(days=i)).isoformat()
                try:
                    r = await self.s.scanner.ladder_slip(day=d, band=band)
                    out.append({"date": d, "code": bool(r["legs"]), "total_odds": r["total_odds"],
                                "est_prob": r["est_prob"], "legs": [f"{l['match']} · {l['pick']} @{l['odds']}"
                                                                     for l in r["legs"]],
                                "note": r.get("note", ""), "safe_legs": len(r.get("safe_legs") or [])})
                except Exception as exc:
                    out.append({"date": d, "error": exc.__class__.__name__})
            return {"band": list(__import__("ladder").norm_band(band)), "days": out,
                    "code_days": sum(1 for x in out if x.get("code")),
                    "hold_days": sum(1 for x in out if x.get("code") is False)}
        return web.json_response({"job": self._start_job(run())})

    async def rollover_get(self, request: web.Request) -> web.Response:
        tr = self.s.tracker
        try:
            act = await tr.active_rollover()
            past = await tr.rollovers(6)
        except Exception:
            return web.json_response({"error": "The history store didn't answer just now."}, status=502)
        day_slip, tickets = None, []
        if act:
            last = next((x for x in reversed(act["data"]["log"]) if x.get("slip_id")), None)
            if last:
                day_slip = await tr.history.get(last["slip_id"])
            try:
                tickets = await tr.rollover_tickets(act)
            except Exception:
                tickets = []
            if day_slip:
                cur = next((t for t in tickets if t["slip_id"] == day_slip["id"]), None)
                day_slip["can_refresh"] = bool(cur and cur.get("can_refresh"))
                day_slip["can_mark_booked"] = bool(cur and cur.get("can_mark_booked"))
                day_slip["booked_label"] = (cur or {}).get("booked_label", "")
        locked = tr.day_locked(act)
        import ladder
        return self._gz(web.json_response({"active": act, "past": past, "day_slip": day_slip, "tickets": tickets,
                                           "day_locked": locked,
                                           "ladder_rules": ladder.rules_line(),
                                           "ladder_active": ({"rules": ladder.rules_line(ladder.band_of(act["data"])),
                                                              "band": list(ladder.band_of(act["data"])),
                                                              "totals": ladder.totals(act["data"]["start"],
                                                                                      ladder.band_of(act["data"]))}
                                                             if act and act["data"].get("mode") == ladder.MODE
                                                             else None),
                                           "ladder_default_band": list(ladder.DEFAULT_BAND),
                                           "ladder_band_limits": [ladder.BAND_MIN, ladder.BAND_MAX]}))

    async def rollover_tickets(self, request: web.Request) -> web.Response:
        """Every day's ticket of one plan (active or past): legs, status, stake / return, running bankroll."""
        tr = self.s.tracker
        pid = str(request.query.get("id") or "")[:40]
        try:
            plan = await tr.history.get(pid) if pid else None
            if not plan or plan.get("kind") != "rollover":
                return web.json_response({"error": "plan not found"}, status=404)
            tickets = await tr.rollover_tickets(plan)
        except Exception:
            return web.json_response({"error": "The history store didn't answer just now."}, status=502)
        return self._gz(web.json_response({"plan": plan, "tickets": tickets}))

    async def rollover_post(self, request: web.Request) -> web.Response:
        data = await self._json(request)
        tr = self.s.tracker
        act = str(data.get("action") or "")
        admin = bool(request["tg_user"].get("admin"))
        try:
            if act in ("start", "ladder_start"):
                stake = data.get("stake")
                rec, day = await tr.create_ladder(stake if stake not in (None, "") else None, band=_band_param(data.get("band")),
                                                  autobook=bool(data.get("book", True)) or not admin,
                                                  test=bool(data.get("test")) and admin,
                                                  push=False)
                return web.json_response({"ok": True, "rollover": await tr.history.get(rec["id"]), "day": day})
            if act == "stop":
                return web.json_response({"ok": True, "rollover": await tr.stop_rollover()})
            if act == "skip":
                return web.json_response({"ok": True, "rollover": await tr.skip_day()})
            if act == "booked":
                # owner only: the owner's Telegram initData (not the admin token)
                if request["tg_user"].get("via_token"):
                    return web.json_response({"error": "Only the owner can mark a code as booked."}, status=403)
                res = await tr.mark_booked(str(data.get("slip_id") or "")[:40] or None)
                edited = await tr.booked_markup_sync(res)
                from tracker import booked_hhmm
                return web.json_response({"ok": True, "booked_at": res["booked_at"],
                                          "label": f"Booked ({booked_hhmm(res['booked_at'])})",
                                          "already": res["already"], "telegram_updated": edited})
            if act == "mark":
                return web.json_response({"ok": True, "rollover": await tr.mark_day(str(data.get("result")))})
            if act == "now":
                rec = await tr.active_rollover()
                if not rec:
                    return web.json_response({"error": "No rollover is running."}, status=400)
                day = await tr.generate_day(rec, force=True)
                return web.json_response({"ok": True, "day": day, "rollover": await tr.history.get(rec["id"])})
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        except Exception as exc:
            log.warning("rollover %s failed: %s", act, exc, exc_info=True)
            return web.json_response({"error": "That didn't work just now (scanner or history store). Try again."},
                                     status=502)
        return web.json_response({"error": "unknown action"}, status=400)

    async def ladder_plan(self, request: web.Request) -> web.Response:
        """The savings ladder table scaled to ?stake= (default 1000) for ?band=1.5-1.8 (default): rows, totals, rules
        line, text."""
        import ladder
        try:
            start = ladder.check_start(request.query.get("stake") or None)
            band = ladder.norm_band(_band_param(request.query.get("band")))
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        return web.json_response({"rules": ladder.rules_line(band), "band": list(band), "rows": ladder.plan_rows(start, band),
                                  "totals": ladder.totals(start, band),
                                  "text": ladder.plan_table_text(start, html=False, band=band)})

    async def admin_tick(self, request: web.Request) -> web.Response:
        if not request["tg_user"].get("admin"):
            return web.json_response({"error": "forbidden"}, status=403)
        data = await self._json(request)
        tr = self.s.tracker
        busy = await tr.tick(only_id=data.get("id") or None)
        return web.json_response({"busy": busy, "summary": tr.last_tick_summary, "backend": tr.history.backend,
                                  "record": await tr.history.get(data["id"]) if data.get("id") else None})

    # ---- slip images (slipimg.py) ----------------------------------------------
    def _imgs(self):
        imgs = getattr(self.s, "slipimg", None)
        if imgs is None:
            from slipimg import SlipImages
            imgs = self.s.slipimg = SlipImages(self.s)
        return imgs

    async def _img_spec(self, data: dict) -> dict | None:
        """Spec for {history_id} | {code} | {slip_id} | {analysis_id} | {token} | {slip: {legs, label?}} (app slip)."""
        from slipimg import make_spec
        imgs = self._imgs()
        if data.get("history_id"):
            return await imgs.spec_for("h", str(data["history_id"])[:40])
        if data.get("slip_id"):
            return await imgs.spec_for("s", str(data["slip_id"])[:20])
        if data.get("analysis_id"):
            return await imgs.spec_for("a", str(data["analysis_id"])[:20])
        if data.get("token"):
            return await imgs.spec_for("p", str(data["token"])[:40])
        if data.get("code"):
            return await imgs.spec_for_code(str(data["code"])[:16])
        sl = data.get("slip")
        if isinstance(sl, dict) and isinstance(sl.get("legs"), list) and sl["legs"]:
            keep = ("pick", "label", "odds", "est", "home", "away", "match", "home_uid", "away_uid", "market",
                    "league", "category", "kickoff", "start", "status", "score")
            legs = []
            for l in sl["legs"][:30]:
                if isinstance(l, dict):
                    legs.append({k: (str(l[k])[:120] if isinstance(l[k], str) else l[k]) for k in keep
                                 if k in l and (isinstance(l[k], (str, int, float)) or l[k] is None)})
            code = str(sl.get("code") or "")[:12]
            if code and not re.fullmatch(r"[A-Za-z0-9]{4,12}", code):
                code = ""
            return make_spec(legs, code, None, None, str(sl.get("label") or "My slip")[:60])
        return None

    async def slipimg(self, request: web.Request) -> web.Response:
        """Render a slip image. JSON {url, jpg, token, file_name, width, height, caption}; {"format": "png"} answers
        the PNG itself (admin checks). Nothing is booked, saved or sent."""
        import secrets
        from slipimg import png_size
        data = await self._json(request)
        try:
            spec = await self._img_spec(data)
        except Exception as exc:
            log.warning("slip image spec failed: %s", exc, exc_info=True)
            spec = None
        if not spec or not spec.get("legs"):
            return web.json_response({"error": "That slip isn't available any more (expired or not found)."}, status=404)
        imgs = self._imgs()
        try:
            png, key = await imgs.render(spec)
        except Exception as exc:
            log.warning("slip image render failed: %s", exc, exc_info=True)
            return web.json_response({"error": "Couldn't draw that slip just now."}, status=500)
        if data.get("format") == "png":
            return web.Response(body=png, content_type="image/png", headers={"Cache-Control": "no-store"})
        tok = secrets.token_urlsafe(18)
        now = time.time()
        self._img_tokens = {k: v for k, v in self._img_tokens.items() if now - v[0] < imgs.TTL}
        self._img_tokens[tok] = (now, key, imgs.filename(spec))
        w, h = png_size(png)
        return web.json_response({"token": tok, "url": f"/slipimg/{tok}.png", "jpg": f"/slipimg/{tok}.jpg",
                                  "file_name": imgs.filename(spec), "width": w, "height": h,
                                  "caption": imgs.caption(spec), "legs": len(spec["legs"])})

    def _img_bytes(self, tok: str, ext: str) -> tuple[bytes, str] | None:
        hit = self._img_tokens.get(tok)
        imgs = self._imgs()
        if not hit or time.time() - hit[0] > imgs.TTL:
            return None
        png = imgs.cached(hit[1])
        if png is None:
            return None
        if ext == "png":
            return png, hit[2]
        jpg = self._img_jpg.get(hit[1])
        if jpg is None:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(png)) as im:
                buf = io.BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=88, optimize=True)
            jpg = buf.getvalue()
            self._img_jpg = {k: v for k, v in list(self._img_jpg.items())[-10:]}
            self._img_jpg[hit[1]] = jpg
        return jpg, hit[2].replace(".png", ".jpg")

    async def slipimg_file(self, request: web.Request) -> web.Response:
        """Short-lived public copy of a rendered slip (unguessable token, 15 min) for Telegram downloadFile /
        prepared messages, which fetch the file without the initData header."""
        ext = request.match_info["ext"]
        got = self._img_bytes(request.match_info["token"], ext)
        if got is None:
            return web.Response(status=404, text="expired")
        body, name = got
        disp = "attachment" if request.query.get("dl") else "inline"
        return web.Response(body=body, content_type="image/png" if ext == "png" else "image/jpeg",
                            headers={"Cache-Control": "private, max-age=900",
                                     "Content-Disposition": f'{disp}; filename="{name}"'})

    def _bot(self):
        tr = getattr(self.s, "tracker", None)
        return getattr(tr, "bot", None)

    async def slipimg_send(self, request: web.Request) -> web.Response:
        """The bot sends the rendered slip to the requesting user's chat with the bot (explicit tap only)."""
        data = await self._json(request)
        user = request["tg_user"]
        got = self._img_bytes(str(data.get("token") or ""), "png")
        bot = self._bot()
        if got is None:
            return web.json_response({"error": "That image expired: tap Share image again."}, status=404)
        if bot is None or not user.get("id") or user.get("admin"):
            return web.json_response({"error": "Sending isn't available here."}, status=400)
        png, name = got
        try:
            from slipimg import TELEGRAM_PHOTO_MAX, png_size
            w, h = png_size(png)
            if max(w, h) > TELEGRAM_PHOTO_MAX:
                await bot.send_document(int(user["id"]), document=png, filename=name,
                                        caption="FraPredict slip (full size). Estimates, not guarantees. 18+.")
            else:
                await bot.send_photo(int(user["id"]), photo=png, filename=name,
                                     caption="FraPredict slip. Estimates, not guarantees. 18+.")
        except Exception as exc:
            log.warning("slip image send failed: %s", exc.__class__.__name__)
            return web.json_response({"error": "Telegram didn't take the image just now."}, status=502)
        return web.json_response({"ok": True})

    async def slipimg_prepare(self, request: web.Request) -> web.Response:
        """A prepared inline message (Bot API savePreparedInlineMessage) so Telegram.WebApp.shareMessage can share
        the slip photo to any chat the user picks. Falls back (error) when the bot or Telegram doesn't support it."""
        data = await self._json(request)
        user = request["tg_user"]
        tok = str(data.get("token") or "")
        bot = self._bot()
        if self._img_bytes(tok, "jpg") is None:
            return web.json_response({"error": "That image expired: tap Share image again."}, status=404)
        base = (config.WEBHOOK_URL or f"https://{request.host}").rstrip("/")
        if bot is None or not base or not user.get("id") or user.get("admin"):
            return web.json_response({"error": "Sharing isn't available here."}, status=400)
        try:
            from telegram import InlineQueryResultPhoto
            url = f"{base}/slipimg/{tok}.jpg"
            res = InlineQueryResultPhoto(id=tok[:32], photo_url=url, thumbnail_url=url,
                                         caption="FraPredict slip · Estimates, not guarantees. 18+.")
            pm = await bot.save_prepared_inline_message(user_id=int(user["id"]), result=res, allow_user_chats=True,
                                                        allow_bot_chats=True, allow_group_chats=True,
                                                        allow_channel_chats=True)
        except Exception as exc:
            log.warning("prepared inline message failed: %s: %s", exc.__class__.__name__, str(exc)[:160])
            return web.json_response({"error": "Telegram sharing isn't available for this bot: use Send to chat."},
                                     status=502)
        return web.json_response({"id": pm.id})


    async def admin_slip(self, request: web.Request) -> web.Response:
        """Admin, read-only: one history slip by booking code (?code=), legs with market ids, statuses and notes."""
        rec = await self.s.tracker.history.find_code(request.query.get("code", ""))
        if not rec:
            return web.json_response({"error": "no slip with that code"}, status=404)
        d = rec["data"]
        return self._gz(web.json_response({
            "id": rec["id"], "status": rec["status"], "created_at": rec.get("created_at"),
            **{k: d.get(k) for k in ("code", "source", "tier", "label", "total_odds", "est_prob", "test", "notified")},
            "legs": [{k: l.get(k) for k in ("event_id", "match", "league", "kickoff", "market", "market_id", "specifier",
                                            "outcome_id", "pick", "odds", "est", "status", "note", "score")}
                     for l in d.get("legs") or []]}))

    async def admin_slip_test(self, request: web.Request) -> web.Response:
        """Admin: mark history slips (by booking code) as test + notified, so the tracker never settles or pings them."""
        data = await self._json(request)
        out = {}
        for code in [str(c).strip().upper() for c in (data.get("codes") or [])][:20]:
            rec = await self.s.tracker.history.find_code(code)
            if not rec:
                out[code] = "not in history"
                continue
            if rec["data"].get("rollover_id"):
                out[code] = "rollover ticket: left alone"
                continue
            rec["data"].update(test=True, notified=True)
            out[code] = "marked test" if await self.s.tracker.history.save(rec) else "save failed"
        return web.json_response({"result": out})

    async def admin_sb(self, request: web.Request) -> web.Response:
        """Admin: one paced read-only SportyBet factsCenter GET through the relay (market / parameter discovery).
        ?path=/factsCenter/...&<params>; answers a summary (bizCode, totalNum, tournaments, events) unless raw=1."""
        path = request.query.get("path", "")
        if not path.startswith("/factsCenter/"):
            return web.json_response({"error": "path must start with /factsCenter/"}, status=400)
        params = {k: v for k, v in request.query.items() if k not in ("path", "raw")}
        try:
            body = await self.s.bookmaker._get_json(path, params, tries=2)
        except Exception as exc:
            return web.json_response({"error": exc.__class__.__name__})
        if request.query.get("raw"):
            return self._gz(web.json_response(body))
        d = body.get("data") or {}
        tours = d.get("tournaments") or [] if isinstance(d, dict) else []
        return web.json_response({"bizCode": body.get("bizCode"), "message": body.get("message"),
                                  "totalNum": d.get("totalNum") if isinstance(d, dict) else None,
                                  "tournaments": [(t.get("id"), t.get("name"), len(t.get("events") or []))
                                                  for t in tours][:40],
                                  "events": sum(len(t.get("events") or []) for t in tours)})

    async def diag(self, request: web.Request) -> web.Response:
        out: dict = {"time": datetime.now(timezone.utc).isoformat(),
                     "commit": (os.environ.get("RENDER_GIT_COMMIT") or "")[:7]}
        t = time.time()
        try:
            evs = await self.s.bookmaker.list_events(24)
            out["relay_events_24h"] = len(evs)
        except Exception as exc:
            out["relay_error"] = exc.__class__.__name__
            evs = []
        out["relay_s"] = round(time.time() - t, 2)
        ev = next((e for e in evs if e.home_id and "srl" not in e.league_full.lower()), None)
        if ev and request.query.get("deep"):
            t = time.time()
            mk = await self.s.bookmaker.event_markets(ev.event_id)
            out["event_markets"] = None if mk is None else len(mk)
            form = await self.s.match_form(ev)
            out["sportradar_ok"] = bool(form and form.ok)
            out["detail_s"] = round(time.time() - t, 2)
        if request.query.get("probe"):        # does the list endpoint carry the cook markets? (one paged call)
            from collections import Counter
            from fancy_markets import MARKET_IDS
            t = time.time()
            try:
                pe = await self.s.bookmaker.list_events(24, market_ids=MARKET_IDS)
                c = Counter(mid for e in pe for (mid, _sp) in e.markets)
                out["probe"] = {"events": len(pe), "markets": dict(sorted(c.items())), "s": round(time.time() - t, 1),
                                "sample": {f"{m}|{sp}": len(o) for (m, sp), o in (pe[0].markets.items() if pe else [])}}
            except Exception as exc:
                out["probe"] = {"error": exc.__class__.__name__}
        out["sportradar_failures"] = self.s.sr.failures
        out["sportybet_rate_limited"] = getattr(self.s.bookmaker, "rate_limited", None)
        tr = getattr(self.s, "tracker", None)
        if tr:
            out["history_backend"] = tr.history.backend
            out["tracker_last_tick"] = tr.last_tick
            out["tracker_summary"] = tr.last_tick_summary
        import cook as _cook
        import ladder as _ladder
        out["cook_min_p"] = _cook.MIN_P
        out["cook_last"] = getattr(self.s.cooker, "last", {})
        out["jobs_running"] = sum(1 for j in self._jobs.values() if j.get("status") == "running")
        out["ladder_default_band"] = list(_ladder.DEFAULT_BAND)
        out["model"] = model.info()
        return web.json_response(out)
