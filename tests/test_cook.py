"""Cook on command (offline: fake SportyBet + fake stats feed, fake Telegram bot; nothing booked on SportyBet, nothing
sent to Telegram).

    python tests/test_cook.py

Covers: parsing (/cook + chat phrases, odds bands, windows, absolute dates, competitions, market words, teams),
the quality bar (estimate, market, stats agreement, last-10 record, missing stats, goal unders / NG only when asked),
one leg per match, filling to the target without passing the band, no padding with weak legs, normal = standard
markets only, fancy = mostly fancy, market mode (every passing match + rejected reasons), a competition with no games
(nearest date), widening tagged legs, fancy-market settlement, the one-message loading bar flow (send once, edit in
place, user line deleted, Recook edits the same message, /clear), the Mini App /api/cook preview, links, no emoji.
"""
from __future__ import annotations

import asyncio
import math
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:test")
os.environ["SUPABASE_URL"] = ""
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())

import cookparse as CP  # noqa: E402
from bookmakers import Event  # noqa: E402
from cook import Cooker, sel_key  # noqa: E402
from srstats import H2H, Game, MatchForm, TeamForm  # noqa: E402

FAILS: list[str] = []
EMOJI = re.compile(
    "[\U0001F000-\U0001FAFF\U000E0000-\U000E007F\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u20E3\u200D"
    "\u203C\u2049\u2122\u2139\u2194-\u2199\u21A9\u21AA\u24C2\u25AA\u25AB\u25B6\u25C0\u25FB-\u25FE\u2934\u2935"
    "\u3030\u303D\u3297\u3299]")
NOW = datetime(2026, 12, 14, 14, 0, tzinfo=timezone.utc)          # Mon 14 Dec 2026 15:00 WAT


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def no_emoji(text, what):
    found = sorted({f"U+{ord(c):04X}" for c in EMOJI.findall(text or "")})
    check(not found, f"{what}: no emoji" + (f" ({found})" if found else ""))


# ---------------------------------------------------------------- 1. parsing
def parsing():
    print("parsing")
    P = lambda t, cmd=False: CP.parse(t, now=NOW, command=cmd)   # noqa: E731
    r = P("fancy", True)
    check((r.mode, r.lo, r.hi, r.window_label) == ("fancy", 20, 50, "next 48 h"), "/cook fancy -> 20-50, 48 h")
    r = P("mega", True)
    check((r.mode, r.lo, r.hi) == ("mega", 500, 1000), "/cook mega -> 500-1000")
    r = P("cook mega 700 odds")
    check((r.mode, r.lo, r.hi) == ("mega", 630, 770), "chat 'cook mega 700 odds' -> 630-770")
    r = P("give me sharp 5 odds today")
    check((r.mode, r.lo, r.hi, r.window_label) == ("normal", 4.5, 5.5, "today"), "sharp 5 odds today -> normal 4.5-5.5")
    check(r.end.astimezone(CP.TZ).date().isoformat() == "2026-12-15" and r.end.astimezone(CP.TZ).hour == 0,
          "today = until local midnight")
    r = P("give me 10 odds today")
    check((r.mode, r.lo, r.hi) == ("normal", 9, 11), "10 odds -> 9-11")
    r = P("cook 3 odds weekend")
    check(r.mode == "normal" and r.window_label == "weekend"
          and r.start.astimezone(CP.TZ).date().isoformat() == "2026-12-19"
          and r.end.astimezone(CP.TZ).date().isoformat() == "2026-12-21", "weekend = Sat 19 + Sun 20 Dec")
    r = P("cook me cards and no penalty 30 odds")
    mids = {m for m, _, _ in r.markets}
    check(r.mode == "fancy" and (r.lo, r.hi) == (27, 33) and "900987" in mids and "139" in mids,
          "cards and no penalty 30 odds -> fancy markets, 27-33")
    r = P("give me GG selection for 20th Dec UCL")
    check(r.mode == "market" and r.lo is None and r.markets == [("29", "74", "")] and r.competitions == [7]
          and r.date_asked.isoformat() == "2026-12-20" and not r.allow_unders, "GG for 20th Dec UCL -> market mode")
    r = P("normal 5 epl arsenal", True)
    check(r.competitions == [17] and r.team_words == ["arsenal"], "/cook normal 5 epl arsenal: comp + team")
    r = P("btts no tomorrow")
    check(r.markets == [("29", "76", "")] and r.allow_unders, "asking for NG allows it")
    r = P("over 2.5 saturday")
    check(r.markets == [("18", "12", "2.5")] and r.date_asked.isoformat() == "2026-12-19", "over 2.5 saturday")
    r = P("cook fancy 20-50 today no penalty")
    check(r.mode == "fancy" and (r.lo, r.hi) == (20, 50) and r.markets == [("900987", "76", "")], "range + market")
    check(P("hello how are you") is None, "small talk is not a cook")
    check(P("20-50", True).lo == 20, "/cook 20-50 bare range")
    r = CP.from_fields({"mode": "market", "markets": ["GG"], "window": "2026-12-20", "leagues": ["UCL"]}, now=NOW)
    check(r.mode == "market" and r.competitions == [7] and r.date_asked.isoformat() == "2026-12-20", "Mini App fields")
    r = CP.from_fields({"mode": "normal", "odds": "5", "window": "today"}, now=NOW)
    check((r.mode, r.lo, r.hi, r.window_label) == ("normal", 4.5, 5.5, "today"), "Mini App normal 5 today")
    d = CP.describe(P("fancy", True))
    check(d.startswith("Rules: Fancy cook") and "one per match" in d and "no goal unders" in d, "Rules line")


# ---------------------------------------------------------------- fake world
DAY = 86400


def team(name, uid, gf_ga):
    games = [Game("H" if i % 2 == 0 else "A", gf, ga, None, None, f"O{i}", int(NOW.timestamp() - (i + 1) * 7 * DAY))
             for i, (gf, ga) in enumerate(gf_ga)]
    return TeamForm(uid=str(uid), name=name, games=games)


STRONG = [(3, 1), (2, 1), (2, 1), (3, 2), (2, 1), (4, 1), (1, 1), (2, 1), (3, 1), (2, 2)]
OPEN = [(2, 3), (2, 2), (1, 3), (3, 2), (2, 2), (2, 3), (1, 2), (3, 2), (2, 1), (2, 2)]
THIN = [(0, 0), (1, 0), (0, 1), (0, 0), (1, 1)]


def mk(mid, outs, spec=""):
    return {"id": mid, "specifier": spec, "desc": "", "group": "", "source": "",
            "outcomes": [{"id": o, "desc": d, "odds": od, "active": True, "prob": p} for o, d, od, p in outs]}


def std_markets(strong=True):
    return [
        mk("1", [("1", "Home", 1.45, 0.66), ("2", "Draw", 4.5, 0.2), ("3", "Away", 7.0, 0.14)]),
        mk("10", [("9", "Home or Draw", 1.12, 0.86), ("10", "Home or Away", 1.2, 0.8), ("11", "Draw or Away", 2.9, 0.34)]),
        mk("18", [("12", "Over 1.5", 1.22, 0.80), ("13", "Under 1.5", 4.2, 0.20)], "total=1.5"),
        mk("18", [("12", "Over 2.5", 1.62, 0.6), ("13", "Under 2.5", 2.25, 0.4)], "total=2.5"),
        mk("18", [("12", "Over 4.5", 4.6, 0.2), ("13", "Under 4.5", 1.18, 0.83)], "total=4.5"),
        mk("29", [("74", "Yes", 1.25, 0.79), ("76", "No", 3.6, 0.21)]),
        mk("900987", [("74", "Yes", 3.4, 0.24), ("76", "No", 1.27, 0.76)]),
        mk("60020", [("74", "Yes", 3.6, 0.22), ("76", "No", 1.25, 0.78)]),
        mk("60302", [("74", "Yes", 4.0, 0.2), ("76", "No", 1.22, 0.80)]),
        # fancy legs that aren't goal unders (60020 / 60302 No are unders since 2026-12-15)
        mk("900984", [("74", "Yes", 1.24, 0.80)]),
        mk("50", [("74", "Yes ({home})", 1.30, 0.77)]),
    ]


class FakeBM:
    def __init__(self, events, markets):
        self.events, self.markets, self.booked = events, markets, []

    async def list_events(self, hours=24, market_ids=None, tournament=None):
        self.calls = getattr(self, "calls", []) + [(hours, tournament)]
        return [e for e in self.events if not tournament or e.tournament_id == tournament]

    async def event_markets(self, eid, families=None, ttl=600, cache=True):
        return self.markets.get(eid, [])

    async def book(self, sels):
        self.booked.append(sels)
        return "TST123"


class FakeSR:
    def __init__(self, forms, seasons):
        self.forms, self.seasons = forms, seasons
        self.failures = 0

    async def match_form(self, hid, aid, home="", away=""):
        h, a = self.forms.get(hid), self.forms.get(aid)
        return MatchForm(h, a, H2H())

    async def _get(self, path, ttl=0):
        if path.startswith("stats_team_lastx/"):
            return {"matches": [{"_utid": 17, "_seasonid": 999}] * 5}
        if path.startswith("stats_season_uniqueteamstats/"):
            return {"stats": {"uniqueteams": self.seasons}}
        return None


def season_row(games=15, pens=1, reds=0, yellows=25, corners=75):
    return {"matches": {"total": games}, "penalty_success_count": {"total": str(pens)},
            "penalty_fail_count": {"total": "0"}, "red_cards": {"total": reds}, "yellowred_cards": {"total": 0},
            "yellow_cards": {"total": yellows}, "corner_kicks": {"total": corners}}


def world(n_top=8, n_wide=6, thin=(), utid=17, start_h=6):
    events, markets, forms, seasons = [], {}, {}, {}
    k = 0
    for i in range(n_top + n_wide):
        top = i < n_top
        hid, aid = f"sr:competitor:{100 + 2 * i}", f"sr:competitor:{101 + 2 * i}"
        e = Event(f"sr:match:{i + 1}", f"Home{i}", f"Away{i}", datetime.now(timezone.utc) + timedelta(hours=start_h + i),
                  "Premier League" if top else "First Division", "England" if top else "Elsewhere",
                  f"sr:tournament:{utid if top else 9999}", home_id=hid, away_id=aid,
                  category_id="sr:category:1" if top else "sr:category:77", market_count=500 - i)
        events.append(e)
        markets[e.event_id] = std_markets()
        forms[hid] = team(e.home, 100 + 2 * i, THIN if i in thin else STRONG)
        forms[aid] = team(e.away, 101 + 2 * i, THIN if i in thin else OPEN)
        seasons[str(100 + 2 * i)] = season_row(pens=0)
        seasons[str(101 + 2 * i)] = season_row(pens=1)
        k += 1
    return events, markets, forms, seasons


def cooker(n_top=8, n_wide=6, thin=(), utid=17):
    ev, mk_, fo, se = world(n_top, n_wide, thin, utid)
    bm = FakeBM(ev, mk_)
    return Cooker(bm, FakeSR(fo, se)), bm


def req(text, cmd=True):
    r = CP.parse(text, command=cmd)
    return r


# ---------------------------------------------------------------- 2. engine
async def engine():
    print("engine")
    c, bm = cooker()
    res = await c.cook(req("normal 5"))
    legs = res["legs"]
    check(res["ok"] and 4.5 <= res["total_odds"] <= 5.5 and res["reached"], f"normal 5 lands in 4.5-5.5 ({res['total_odds']})")
    check(len({l["event_id"] for l in legs}) == len(legs), "one leg per match")
    check(all(not l["fancy"] for l in legs), "normal: standard markets only")
    check(all(l["est"] >= 0.75 for l in legs), "every leg est >= 75%")
    check(not any(l["market_id"] in ("18", "19", "20") and l["outcome_id"] == "13" for l in legs)
          and not any(l["market_id"] == "29" and l["outcome_id"] == "76" for l in legs), "no goal unders / NG")
    check(not any(l["market_id"] == "1" and l["outcome_id"] == "2" for l in legs), "no draws")
    check(abs(res["total_odds"] - math.prod(l["odds"] for l in legs)) < 0.02, "total odds = product")
    check(not bm.booked, "cook() itself books nothing")

    res = await c.cook(req("fancy"))
    check(res["ok"] and 20 <= res["total_odds"] <= 50, f"fancy lands in 20-50 ({res['total_odds']}, {len(res['legs'])} legs)")
    check(res["fancy_legs"] >= len(res["legs"]) * 0.6, f"fancy: mostly fancy ({res['fancy_legs']}/{len(res['legs'])})")
    check(any("Fancy legs:" in n for n in res["notes"]), "fancy ratio shown")
    check(any(l["wide"] for l in res["legs"]) == (res["wide_legs"] > 0), "wider-league legs are tagged")

    # no padding: a target the pool can't reach
    c2, _ = cooker(n_top=3, n_wide=0)
    res = await c2.cook(req("mega"))
    check(res["ok"] and res["total_odds"] < 500 and not res["reached"]
          and any("Target not reached" in n for n in res["notes"]), "mega short pool: books what passed, says so")
    check(all(l["est"] >= 0.75 for l in res["legs"]), "no weak legs added to pad")

    # missing / thin stats -> out
    c3, _ = cooker(n_top=4, n_wide=0, thin=(0, 1, 2, 3))
    res = await c3.cook(req("normal 5"))
    check(not res["ok"] and res.get("error"), "too few games in the stats feed -> nothing passes")
    check(any("record" in k or "stats" in k for k in res["rejected"]), f"rejected reasons listed ({res['rejected']})")

    # market mode: every passing match, GG only
    c4, _ = cooker(n_top=6, n_wide=4, thin=(1,))
    r = req("give me gg today", cmd=False)
    r.end = datetime.now(timezone.utc) + timedelta(days=2)
    res = await c4.cook(r)
    check(res["ok"] and all(l["market_id"] == "29" and l["outcome_id"] == "74" for l in res["legs"]), "market mode: GG only")
    check(len(res["legs"]) == 5 and res["target"] is None, f"market mode: every passing top match ({len(res['legs'])})")
    check(sum(res["rejected"].values()) >= 1, f"market mode: rejected count ({res['rejected']})")

    # competition with no games in the window -> nearest date
    r = req("give me gg 20th dec ucl", cmd=False)
    res = await c4.cook(r)
    check(not res["ok"] and "Champions League has no games" in res["error"], f"no UCL games: said plainly ({res['error']})")
    check(any(t == "sr:tournament:7" for _, t in c4.bm.calls), "competition request reads only that competition's list")

    # a competition on a break: nothing in 14 days, its next game 37 days out -> found by the one longer look
    import cook as _cook
    ucl = Event("sr:match:777", "Real Madrid", "Inter", datetime.now(timezone.utc) + timedelta(days=37),
                "UEFA Champions League", "International Clubs", "sr:tournament:7", home_id="sr:competitor:1",
                away_id="sr:competitor:2", category_id="sr:category:393", market_count=400)
    seen_hours = []
    orig_le = c4.bm.list_events

    async def le_by_hours(hours=24, market_ids=None, tournament=None):
        seen_hours.append(hours)
        evs = await orig_le(hours, market_ids, tournament)
        return [e for e in evs + ([ucl] if tournament == "sr:tournament:7" else [])
                if e.start <= datetime.now(timezone.utc) + timedelta(hours=hours)]
    c4.bm.list_events = le_by_hours
    res = await c4.cook(req("give me gg 20th dec ucl", cmd=False))
    want = ucl.start.astimezone(_cook.TZ).strftime("%a %d %b")
    check(not res["ok"] and res.get("nearest") == want and f"Nearest date it plays: {want}" in res["error"],
          f"no UCL games in 14 days: nearest date beyond them ({res.get('error')})")
    check(_cook.NEAREST_LONG_HOURS in seen_hours and max(seen_hours) == _cook.NEAREST_LONG_HOURS,
          "nearest date: one longer, competition-filtered look after the 14-day one")
    c4.bm.list_events = orig_le

    # recook excludes used selections
    res1 = await c.cook(req("normal 5"))
    ex = {sel_key(l) for l in res1["legs"]}
    res2 = await c.cook(req("normal 5"), exclude=ex, used_events={l["event_id"] for l in res1["legs"]})
    check(not ({sel_key(l) for l in res2["legs"]} & ex), "Recook: fresh picks, none of the used selections")

    # booking
    res = await c.book(res1)
    check(res["code"] == "TST123" and len(bm.booked[-1]) == len(res1["legs"]), "book(): one SportyBet code")

    # markets carried by the event list are used directly (no event page call)
    from bookmakers import Outcome
    e0 = c.bm.events[0]
    e0.markets = {(m["id"], m["specifier"]): {o["id"]: Outcome(o["id"], o["desc"], o["odds"], True, o["prob"])
                                             for o in m["outcomes"]} for m in std_markets()}
    calls = []
    orig = c.bm.event_markets

    async def spy(*a, **k):
        calls.append(a)
        return await orig(*a, **k)
    c.bm.event_markets = spy
    legs0, err0 = await c.analyse(e0, req("fancy"), False, 0.75)
    check(not calls and legs0 and not err0, "list-endpoint markets used, no event page fetched")
    c.bm.event_markets = orig
    e0.markets = {}

    # fill: scarce slots -> the higher-odds qualifying leg of a match keeps a long target reachable
    from cook import CLeg
    ev = c.bm.events[0]
    by = {f"m{i}": [CLeg(ev, "1", "", "1", 1.10, .9, .9, .9, "standard", "x", "low"),
                    CLeg(ev, "10", "", "9", 1.40, .8, .8, .8, "standard", "x", "high")] for i in range(20)}
    picked = Cooker.fill(by, list(by), 500, 1000, 20)
    tot = math.prod(l.odds for l in picked)
    check(500 <= tot <= 1000 and len(picked) <= 20, f"fill reaches 500-1000 in <= 20 legs ({tot:.0f}, {len(picked)} legs)")
    picked = Cooker.fill(by, list(by), 1.15, 1.25, 20)
    check([l.pick for l in picked] == ["low", "low"], "short target: highest-estimate legs first")

    # quality bar unit
    e = c.bm.events[0]
    fo = await c.form(e)
    leg = CLeg(e, "18", "total=1.5", "12", 1.22, 0.80, 0.60, 0.74, "standard", "Over/Under", "Over 1.5")
    check(c.problem(leg, fo, 0.75).startswith("estimate below"), "estimate below the bar -> out")
    leg = CLeg(e, "18", "total=1.5", "12", 1.22, 0.80, 0.66, 0.78, "standard", "Over/Under", "Over 1.5")
    check(c.problem(leg, fo, 0.75) == "stats model disagrees", "stats far below -> out")
    leg = CLeg(e, "900987", "", "76", 1.27, 0.76, None, 0.76, "fancy", "Penalty Awarded", "No penalty")
    check(c.problem(leg, fo, 0.75) != "", "fancy leg without season stats -> out")


# ---------------------------------------------------------------- 3. settlement of fancy markets
def settlement():
    print("settlement")
    from settle import MatchResult, settle_leg
    r = MatchResult(state="ended", ft=(4, 1), ht=(1, 1), goals_seq=list("hahhh"), pens=2,
                    cards={"y": (0, 1), "r": (0, 0), "yr": (0, 0)}, corners={"ft": (5, 6)})
    L = lambda m, o, s="": {"market_id": m, "outcome_id": o, "specifier": s}   # noqa: E731
    check(settle_leg(L("60021", "76"), r)[0] == "lost", "home 3 in a row No: HAHHH -> lost")
    check(settle_leg(L("60022", "76"), r)[0] == "won", "away 3 in a row No -> won")
    check(settle_leg(L("60302", "76"), r)[0] == "lost", "lead by 3 No (4-1) -> lost")
    check(settle_leg(L("900987", "76"), r)[0] == "lost", "no penalty with 2 penalties -> lost")
    check(settle_leg(L("146", "76"), r)[0] == "won", "no red card -> won")
    check(settle_leg(L("31", "76"), r)[0] == "won" and settle_leg(L("32", "76"), r)[0] == "won", "clean sheet No x2")
    check(settle_leg(L("56", "74"), r)[0] == "won" and settle_leg(L("57", "74"), r)[0] == "lost", "score in both halves")
    check(settle_leg(L("166", "12", "total=8.5"), r)[0] == "won", "corners over 8.5 (11)")
    r2 = MatchResult(state="ended", ft=(1, 0), ht=(0, 0))
    check(settle_leg(L("900987", "76"), r2)[0] == "check", "no timeline -> check, never guessed")


# ---------------------------------------------------------------- 4. Telegram flow (fake bot)
class FakeMsg:
    def __init__(self, bot, chat, mid, text=""):
        self.bot, self.chat_id, self.message_id, self.text = bot, chat, mid, text

    async def delete(self):
        self.bot.deleted.append(self.message_id)

    async def edit_text(self, text, **kw):
        await self.bot.edit_message_text(text, chat_id=self.chat_id, message_id=self.message_id, **kw)


class FakeBot:
    def __init__(self):
        self.sent, self.edits, self.deleted, self.n = [], [], [], 1000

    async def send_message(self, chat_id, text, **kw):
        self.n += 1
        self.sent.append((self.n, text, kw.get("reply_markup")))
        return FakeMsg(self, chat_id, self.n, text)

    async def edit_message_text(self, text, chat_id=None, message_id=None, **kw):
        self.edits.append((message_id, text, kw.get("reply_markup")))
        return True

    async def delete_messages(self, chat_id, ids):
        self.deleted += list(ids)
        return True

    async def delete_message(self, chat_id, mid):
        self.deleted.append(mid)


async def telegram():
    print("telegram flow")
    import handlers as H
    from chatlog import ChatLog, Progress, bar
    c, bm = cooker()
    bot = FakeBot()
    s = SimpleNamespace(cooker=c, chatlog=ChatLog(None), tracker=None, storage=None)
    app = SimpleNamespace(bot_data={"services": s})
    ctx = SimpleNamespace(application=app, bot=bot, args=["fancy"])
    Progress.MIN_GAP = 0.0
    user_msg = FakeMsg(bot, 5, 77, "/cook fancy")
    upd = SimpleNamespace(effective_chat=SimpleNamespace(id=5), effective_message=user_msg, callback_query=None,
                          effective_user=SimpleNamespace(id=5))
    await H.cook_cmd(upd, ctx)
    check(77 in bot.deleted, "the user's /cook line is deleted")
    check(len(bot.sent) == 1, f"one message for the whole cook ({len(bot.sent)})")
    mid = bot.sent[0][0]
    bars = [t for m, t, _ in bot.edits if m == mid and "\u25b0" in t or "\u25b1" in t]
    check(len(bars) >= 2, f"loading bar edited through the stages ({len(bars)} edits)")
    final = bot.edits[-1]
    check(final[0] == mid and "Code       <code>TST123</code>" in final[1], "same message edited into the final slip")
    labels = [b.text for row in final[2].inline_keyboard for b in row]
    check({"Open in SportyBet", "Recook", "Slip image", "Menu"} <= set(labels), f"buttons {labels}")
    url = final[2].inline_keyboard[0][0].url
    check(url == "https://www.sportybet.com/?shareCode=TST123&c=ng", "Open button = SportyBet app-open link")
    no_emoji(final[1], "cook reply")
    no_emoji("\n".join(labels), "cook buttons")
    check(final[1].count("<b>") == final[1].count("</b>") and final[1].count("<code>") == final[1].count("</code>"),
          "balanced HTML")
    check("estimates, not guarantees" in final[1] and "Rules:" in final[1], "Rules line + estimates note")
    # Recook edits the same message
    tok = next(b.callback_data for row in final[2].inline_keyboard for b in row if b.callback_data and b.callback_data.startswith("R|"))
    n_sent = len(bot.sent)
    q = SimpleNamespace(data=tok, message=FakeMsg(bot, 5, mid), answer=lambda *a, **k: asyncio.sleep(0))
    await H.on_callback(SimpleNamespace(callback_query=q, effective_chat=SimpleNamespace(id=5)), ctx)
    check(len(bot.sent) == n_sent and bot.edits[-1][0] == mid, "Recook: no new message, same one edited")
    # /clear deletes tracked bot messages
    ids = await s.chatlog.all(5)
    check(mid in ids, "bot messages are tracked per chat")
    upd2 = SimpleNamespace(effective_chat=SimpleNamespace(id=5), effective_message=FakeMsg(bot, 5, 78, "/clear"),
                           callback_query=None)
    await H.clear_cmd(upd2, ctx)
    check(mid in bot.deleted and 78 in bot.deleted, "/clear deletes the bot's messages and the command")
    check(bar(40) == "\u25b0" * 4 + "\u25b1" * 6 + "   40%", f"bar(40) = {bar(40)!r}")
    no_emoji(H.MENU_TEXT + bar(70), "menu + loading bar")
    # chat routing
    check(H.rollover_intent("start rollover 1k")["action"] == "start", "chat 'start rollover 1k' -> rollover")
    check(CP.parse("cook fancy") is not None and H.rollover_intent("cook fancy") is None, "chat 'cook fancy' -> cook")


# ---------------------------------------------------------------- 5. Mini App /api/cook
async def miniapp():
    print("mini app")
    import httpx
    from aiohttp import web
    from webapp import MiniApp
    c, bm = cooker()
    s = SimpleNamespace(cooker=c, tracker=None, storage=SimpleNamespace(get_owner=lambda: 1), bookmaker=bm)
    os.environ["ADMIN_TOKEN"] = "a" * 32
    app = web.Application()
    MiniApp(s, bot_token="123:fake", owner_id=1).register(app)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 8099).start()
    adm = {"X-Admin-Token": "a" * 32}
    try:
        async with httpx.AsyncClient(base_url="http://127.0.0.1:8099", timeout=60, trust_env=False) as cl:
            r = await cl.post("/api/cook", json={"mode": "fancy"})
            check(r.status_code == 403, "/api/cook needs owner initData or the admin token")
            r = await cl.post("/api/cook", json={"mode": "normal", "odds": "5", "list": True}, headers=adm)
            j = r.json()
            check(r.status_code == 200 and j.get("preview") and not j.get("code") and not bm.booked,
                  "admin list mode: preview, nothing booked")
            r = await cl.post("/api/cook", json={"mode": "market"}, headers=adm)
            check("Pick at least one market" in r.json().get("error", ""), "market mode needs a market")
            # background cook job: POST async -> job id, GET /api/cook/job polls pct/stage/result
            r = await cl.post("/api/cook", json={"mode": "normal", "odds": "5", "list": True, "async": True},
                              headers=adm)
            jid = r.json().get("job")
            check(r.status_code == 200 and bool(jid), "async cook returns a job id")
            jj = {}
            for _ in range(120):
                jr = await cl.get("/api/cook/job", params={"id": jid}, headers=adm)
                jj = jr.json()
                check(jr.status_code == 200 and "pct" in jj and "uid" not in jj and "task" not in jj,
                      "job poll has pct, hides internals")
                if jj.get("status") != "running":
                    break
                await asyncio.sleep(0.1)
            check(jj.get("status") == "done" and jj.get("pct") == 100 and (jj.get("result") or {}).get("preview")
                  and not bm.booked, "cook job finishes with the preview result, nothing booked")
            jr = await cl.get("/api/cook/job", params={"id": "nope"}, headers=adm)
            check(jr.status_code == 404 and jr.json().get("error"), "unknown job id -> JSON 404 with a message")
            jr = await cl.get("/api/cook/job", params={"id": jid})
            check(jr.status_code == 403 and "error" in jr.json(), "job poll needs auth, JSON error")
            r = await cl.get("/app")
            check(r.status_code == 200 and b"Cook" in r.content and b"Rollover" in r.content, "/app has Cook + Rollover")
    finally:
        await runner.cleanup()
    for n in ("index.html", "app.js", "app.css"):
        no_emoji((ROOT / "webapp_static" / n).read_text(), f"webapp_static/{n}")


def main():
    parsing()
    asyncio.run(engine())
    settlement()
    asyncio.run(telegram())
    asyncio.run(miniapp())
    print("\nFAILURES:", len(FAILS))
    if FAILS:
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
