"""Cook guards added 2026-12-15 (offline): blowout guard on lead-by-3 / clean sheet / win to nil "No", away team to
score needs the venue split to agree, no reusing a match that sits in another live cook slip, test cooks never
tracked or pinged, and every cook catalogue market settles from a full result. Run: python tests/test_cook_guards.py"""
import asyncio
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:fake")

import cook  # noqa: E402
from srstats import Game, H2H, MatchForm, TeamForm  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def tf(name, games):
    return TeamForm(uid="1", name=name, games=[Game(v, gf, ga, None, None, "O", 1000 - i)
                                               for i, (v, gf, ga) in enumerate(games)])


def blowout():
    print("blowout guard (lead by 3 / clean sheet / win to nil: No)")
    # Atalanta v Genoa: Atalanta 1.45, xG 2.2-0.7
    lam = (2.2, 0.7)
    ph, pa = cook.margin3(*lam)
    check(ph > 0.12, f"goals model: Atalanta-like 3+ margin {ph:.1%}")
    check("strong favourite" in cook.blowout_problem("60302", "76", lam, 1.45, 7.0), "60302 No vs a 1.45 favourite: out")
    check(cook.blowout_problem("60302", "76", (1.6, 1.0), 1.65, 5.0) != "", "60302 No vs a 1.65 favourite: out")
    # balanced game, no 3+ margin risk -> allowed
    bal = (1.25, 1.05)
    check(sum(cook.margin3(*bal)) < 0.12, f"balanced game margin {sum(cook.margin3(*bal)):.1%}")
    check(cook.blowout_problem("60302", "76", bal, 2.3, 3.1) == "", "60302 No in a balanced game: allowed")
    # no favourite under 1.70 but the model sees a big margin -> out on the 12% rule
    check("goals model" in cook.blowout_problem("60302", "76", (2.4, 0.6), 1.75, 4.5), "3+ margin over 12%: out")
    # side markets: only the side that would win big counts
    check("strong favourite" in cook.blowout_problem("60305", "76", lam, 1.45, 7.0), "60305 home lead-3 No vs home 1.45: out")
    check(cook.blowout_problem("60308", "76", (2.0, 0.8), 1.60, 6.0) == "", "60308 away lead-3 No, home favourite: allowed")
    for mid in ("31", "33"):
        check(cook.blowout_problem(mid, "76", lam, 1.45, 7.0) != "", f"{mid} No vs a strong home favourite: out")
    for mid in ("32", "34"):
        check(cook.blowout_problem(mid, "76", (0.8, 2.1), 6.0, 1.50) != "", f"{mid} No vs a strong away favourite: out")
    check(cook.blowout_problem("32", "76", bal, 2.3, 3.1) == "", "away clean sheet No in a balanced game: allowed")
    check(cook.blowout_problem("60302", "74", lam, 1.45, 7.0) == "", "Yes outcomes are not touched")
    check(cook.blowout_problem("1", "1", lam, 1.45, 7.0) == "", "other markets are not touched")
    check("no goals model" in cook.blowout_problem("60302", "76", None, 2.3, 3.1), "no xG -> out")


def run3_wbh():
    print("3 in a row / win both halves: No vs the strong side")
    lam, bal = (2.2, 0.7), (1.25, 1.05)
    ph, pa = cook.score3(*lam)
    check(ph > 0.25 and pa < 0.25, f"goals model: home 3+ {ph:.1%}, away 3+ {pa:.1%}")
    check("strong favourite" in cook.run3_problem("60021", "76", lam, 1.45, 7.0), "60021 home No vs home 1.45: out")
    check("strong favourite" in cook.run3_problem("60020", "76", (0.8, 2.0), 6.0, 1.55), "60020 any No vs away 1.55: out")
    check("strong favourite" in cook.run3_problem("60022", "76", (0.8, 2.0), 6.0, 1.55), "60022 away No vs away 1.55: out")
    check(cook.run3_problem("60022", "76", lam, 1.45, 7.0) == "", "60022 away No, home favourite, weak away xG: allowed")
    check("goals model" in cook.run3_problem("60021", "76", (2.0, 0.9), 1.80, 4.2), "home 3+ over 25% at 1.80: out")
    check(cook.run3_problem("60020", "76", bal, 2.3, 3.1) == "", "60020 No in a balanced game: allowed")
    check(cook.run3_problem("60020", "74", lam, 1.45, 7.0) == "", "Yes outcome not touched")
    check("no goals model" in cook.run3_problem("60020", "76", None, 2.3, 3.1), "no xG -> out")
    check("strong favourite" in cook.wbh_problem("48", "76", lam, 1.45, 7.0), "48 home WBH No vs home 1.45: out")
    check("strong favourite" in cook.wbh_problem("49", "76", (0.8, 2.0), 6.0, 1.55), "49 away WBH No vs away 1.55: out")
    check(cook.wbh_problem("49", "76", lam, 1.45, 7.0) == "", "49 away WBH No, home favourite: allowed")
    from fancy_markets import halves_prob
    pw = 1 - halves_prob("48", "76", 2.2, 0.8)
    check(pw > 0.20, f"model: home wins both halves {pw:.1%} at xG 2.2-0.8")
    check("goals model" in cook.wbh_problem("48", "76", (2.2, 0.8), 1.75, 4.5), "WBH over 20% at 1.75: out")
    check(cook.wbh_problem("48", "76", bal, 2.3, 3.1) == "", "48 No in a balanced game: allowed")
    check(cook.wbh_problem("48", "74", lam, 1.45, 7.0) == "", "Yes outcome not touched")
    check(cook.wbh_problem("50", "76", lam, 1.45, 7.0) == "", "win either half not touched")


def away_scorer():
    print("away team to score (Tottenham Over 0.5 at Hull)")
    # Tottenham's away games: blank in 3 of 5; Hull at home: clean sheets in 3 of 5
    spurs = tf("Tottenham", [("A", 0, 1), ("H", 3, 1), ("A", 0, 0), ("H", 2, 0), ("A", 1, 2), ("H", 2, 1),
                             ("A", 0, 2), ("H", 4, 0), ("A", 2, 1), ("H", 1, 1)])
    hull = tf("Hull", [("H", 2, 0), ("A", 1, 2), ("H", 1, 0), ("A", 0, 1), ("H", 0, 0), ("A", 1, 1),
                       ("H", 1, 2), ("A", 2, 2), ("H", 2, 1), ("A", 0, 3)])
    f = MatchForm(hull, spurs, H2H())
    p = cook.away_score_problem("20", "12", "total=0.5", f, "Hull", "Tottenham")
    check("away games" in p, f"Spurs blank too often away: out ({p})")
    p2 = cook.away_score_problem("31", "76", "", f, "Hull", "Tottenham")
    check(p2 != "", "home clean sheet No (= away scores) gets the same check")
    good_away = tf("Tottenham", [("A", 2, 1), ("H", 3, 1), ("A", 1, 0), ("H", 2, 0), ("A", 1, 2), ("H", 2, 1),
                                 ("A", 2, 2), ("H", 4, 0), ("A", 1, 1), ("H", 1, 1)])
    p3 = cook.away_score_problem("20", "12", "total=0.5", MatchForm(hull, good_away, H2H()), "Hull", "Tottenham")
    check("clean sheet" in p3, f"scorer fine, but Hull keep clean sheets at home 3/5: out ({p3})")
    leaky = tf("Hull", [("H", 2, 1), ("A", 1, 2), ("H", 1, 1), ("A", 0, 1), ("H", 0, 2), ("A", 1, 1),
                        ("H", 1, 2), ("A", 2, 2), ("H", 2, 0), ("A", 0, 3)])
    check(cook.away_score_problem("20", "12", "total=0.5", MatchForm(leaky, good_away, H2H()), "Hull", "Tottenham") == "",
          "both records agree: allowed")
    check(cook.away_score_problem("19", "12", "total=0.5", f, "Hull", "Tottenham") == "", "home team goals not touched")


async def avoid():
    print("no reusing a match from another live cook slip")
    import test_cook as T
    c, bm = T.cooker()
    r1 = await c.cook(T.req("normal 5"))
    used = {l["event_id"] for l in r1["legs"]}
    r2 = await c.cook(T.req("normal 5"), avoid_events=used)
    ids2 = {l["event_id"] for l in r2["legs"]}
    check(r1["legs"] and not (ids2 & used), f"second cook leaves out the {len(used)} matches in the live slip")
    check(r2["avoided_matches"] == len(used) and any("live cook slip" in n for n in r2["notes"]), "and says so")
    r3 = await c.cook(T.req("normal 5 reuse games"), avoid_events=used)
    check(r3["avoided_matches"] == 0, "'reuse games' allows them")
    rq = T.req("give me gg today", cmd=False)
    rq.team_words = ["home0"]
    r4 = await c.cook(rq, avoid_events=used)
    check(r4["avoided_matches"] == 0, "named teams: the user asked for them, not avoided")

    from webapp import live_cook_events
    recs = [{"data": {"source": "cook", "legs": [{"event_id": "sr:match:1", "status": "pending"},
                                                 {"event_id": "sr:match:2", "status": "won"}]}},
            {"data": {"source": "cook", "test": True, "legs": [{"event_id": "sr:match:3", "status": "pending"}]}},
            {"data": {"source": "rollover", "legs": [{"event_id": "sr:match:4", "status": "pending"}]}}]

    class H:
        async def list(self, kind, statuses=None, limit=50, since=None):
            return recs
    ev = await live_cook_events(SimpleNamespace(tracker=SimpleNamespace(history=H())))
    check(ev == {"sr:match:1"}, f"live cook events = open legs of real cook slips only ({ev})")


async def test_cooks():
    print("test cooks are never tracked or pinged")
    from storage import Storage
    from tracker import Tracker, is_test_cook

    class FB:
        sent = []

        async def send_message(self, *a, **k):
            self.sent.append(a)
            return SimpleNamespace(message_id=1)
    d = tempfile.mkdtemp()
    st = Storage(os.path.join(d, "t.sqlite3"))
    tr = Tracker(SimpleNamespace(storage=st, bookmaker=None))
    tr.bot, tr.ping_tests = FB(), True
    ko = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
    leg = {"event_id": "sr:match:1", "match": "A v B", "market_id": "1", "outcome_id": "1", "specifier": "",
           "pick": "A", "market": "1X2", "odds": 1.5, "kickoff": ko}
    rec = await tr.record([leg], "QQXZ9R", "cook", "fancy", "Fancy cook", test=True)
    check(is_test_cook(rec), "a test cook record is recognised")
    called = []

    async def fake_settle(r, now, cache):
        called.append(r["id"])
        return False
    tr._settle_record = fake_settle
    tr._rollover_jobs = lambda now: asyncio.sleep(0)
    await tr.tick()
    check(rec["id"] not in called and not tr.bot.sent, "tick skips the test cook: no settle, no ping")
    real = await tr.record([leg], "REAL01", "cook", "normal", "Normal cook")
    await tr.tick()
    check(real["id"] in called, "a real cook is still tracked")


def settlement():
    print("every cook market settles from a full result")
    from fancy_markets import CATALOGUE
    from settle import MatchResult, settle_leg
    r = MatchResult(state="ended", status_name="Ended", ft=(2, 1), ht=(1, 0), corners={"ft": (6, 4), "h1": (3, 2)},
                    cards={"y": (2, 1), "r": (0, 0), "yr": (0, 0), "y_h1": (1, 0), "r_h1": (0, 0)},
                    goals_seq=["h", "a", "h"], pens=0)
    bad = []
    for mid, m in CATALOGUE.items():
        for oid, lab in m.outcomes.items():
            sp = {"total": "total=1.5", "hcp": "hcp=-0.5"}.get(m.line, "")
            st, _ = settle_leg({"market_id": mid, "outcome_id": oid, "specifier": sp, "market": m.name,
                                "pick": lab}, r)
            if st not in ("won", "lost", "void"):
                bad.append(f"{mid}/{oid}")
    check(not bad, f"no catalogue market left to a manual check ({bad})")
    # H4QSX0: Espanyol 1-1 Celta, Celta Under 3.5 bookings with a second-yellow red card. The summary said 3 yellows +
    # 1 yellow/red for Celta, the timeline 4 yellows + 1 yellow/red (Febas booked twice): booking points from the
    # timeline per player = 1 + 1 + (1 + 2) + 1 = 6
    from settle import timeline_bookings

    def card(team, t, name, kind):
        return {"type": "card", "team": team, "time": t, "card": kind, "player": {"name": name}}
    evs = [card("away", 25, "Rodriguez", "yellow"), card("home", 48, "Hernandez", "yellow"),
           card("away", 90, "Moriba", "yellow"), card("away", 90, "Febas", "yellow"),
           card("home", 90, "Carreras", "yellow"), card("away", 90, "Febas", "yellowred"),
           card("away", 90, "Jutgla", "yellow"), card("away", 105, "Late", "red")]
    b = timeline_bookings(evs)
    check(b == {"ft": (2, 6), "h1": (0, 1)}, f"timeline booking points per player, extra time left out ({b})")
    r2 = MatchResult(state="ended", status_name="Ended", ft=(1, 1), ht=(1, 0),
                     cards={"y": (2, 3), "r": (0, 0), "yr": (0, 1), "y_h1": (0, 1), "r_h1": (0, 0)}, bookings_tl=b)
    st, note = settle_leg({"market_id": "900305", "outcome_id": "31", "specifier": "total=3.5",
                           "market": "Away Team Total Bookings", "pick": "Celta Under 3.5"}, r2)
    check(st == "lost" and "timeline" in note, f"Celta Under 3.5 bookings settles: {st} ({note})")
    r3 = MatchResult(state="ended", status_name="Ended", ft=(1, 1), ht=(1, 0),
                     cards={"y": (2, 3), "r": (0, 0), "yr": (0, 1), "y_h1": (0, 1), "r_h1": (0, 0)})
    st3, _ = settle_leg({"market_id": "900305", "outcome_id": "31", "specifier": "total=3.5",
                         "market": "Away Team Total Bookings", "pick": "x"}, r3)
    check(st3 == "check", "no timeline card detail: still a manual check, never a guess")


def main():
    blowout()
    run3_wbh()
    away_scorer()
    asyncio.run(avoid())
    asyncio.run(test_cooks())
    settlement()
    print("\nFAILURES:", len(FAILS))
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
