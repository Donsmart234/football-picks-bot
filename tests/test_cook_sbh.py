"""Cook fix 2026-12-15 (slip L4A9LB, Gokulam 57 No lost): 56/57 and 3-in-a-row / lead-by-3 "No" are goal unders,
56/57 No guard when unders are allowed, cook widening on the ladder's first-division / top-flight-cup scope,
_EXCLUDE covers primavera / U20 / U19 / youth league / next pro, and 56/57 settle early from the half-time score.
Run: python tests/test_cook_sbh.py"""
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TELEGRAM_BOT_TOKEN", "123:fake")

import cook  # noqa: E402
import leagues  # noqa: E402
from bookmakers import Event  # noqa: E402
from fancy_markets import CATALOGUE  # noqa: E402
from settle import MatchResult, early_settle  # noqa: E402
from srstats import Game, H2H, MatchForm, TeamForm  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def tf(name, games, ut=0):
    return TeamForm(uid="1", name=name, games=[Game("H", gf, ga, h, 0 if h is not None else None, "O", 1000 - i, ut=ut)
                                               for i, (gf, ga, h) in enumerate(games)])


def unders():
    print("goal unders")
    for mid in ("56", "57", "60020", "60021", "60022", "60302", "60305", "60308"):
        check("76" in CATALOGUE[mid].goal_under, f"{mid} No is a goal under")
    check("74" not in CATALOGUE["56"].goal_under, "56 Yes is not")


def guard():
    print("56/57 No guard")
    blank = tf("Away", [(1, 1, 1)] * 7 + [(0, 0, 0)] * 3)          # scored only in the 1st half
    both = tf("Away", [(2, 0, 1)] * 4 + [(0, 0, 0)] * 6)           # both halves in 4 of 10
    home = tf("Home", [(1, 1, 0)] * 10)
    lam = (1.3, 0.7)
    f = MatchForm(home, blank, H2H())
    check(cook.sbh_problem("57", "76", lam, 2.2, 3.4, f) == "", "57 No, weak away side, rare both halves: passes")
    check("strong favourite" in cook.sbh_problem("57", "76", lam, 4.5, 1.65, f), "57 No vs away 1.65: out")
    check("goals model" in cook.sbh_problem("57", "76", (1.0, 2.2), 3.0, 2.0, f), "57 No, away xG 2.2: out on 22%")
    check("both halves in 4/10" in cook.sbh_problem("57", "76", lam, 2.2, 3.4, MatchForm(home, both, H2H())),
          "57 No, away scored in both halves 4/10: out")
    check(cook.sbh_problem("57", "74", lam, 2.2, 1.4, f) == "", "Yes not touched")
    check("no goals model" in cook.sbh_problem("56", "76", None, 2.2, 3.4, f), "no xG: out")


def ev(league, cat, ut, cid, home="A FC", away="B FC"):
    return Event("1", home, away, datetime.now(timezone.utc), league, cat, f"sr:tournament:{ut}",
                 category_id=f"sr:category:{cid}")


def widening():
    print("cook widening scope")
    for name in ("Primavera 1", "UEFA Youth League", "MLS Next Pro", "Serie A U20", "U19 Bundesliga"):
        check(bool(cook._EXCLUDE.search(f"Italy · {name}")), f"_EXCLUDE: {name}")
    out = [ev("I-League", "India", 999901, 1000), ev("Indian Football League", "India", 999902, 1000),
           ev("League Two", "Scotland", 999905, 22), ev("National League", "England", 999906, 1),
           ev("Challenger Pro League", "Belgium", 999907, 33)]
    for e in out:
        check(not leagues.wide_candidate(e), f"not widened: {e.league_full}")
        check(cook.wide_league_problem(e, None) != "", f"wide leg refused: {e.league_full}")
    first = ev("Primera A, Clausura", "Colombia", 999909, 274)
    check(cook.wide_league_problem(first, None) == "", "first division (Colombia Primera A) passes")
    cup = ev("Copa DIMAYOR", "Colombia", 999908, 274)
    low = MatchForm(tf("A", [(1, 0, 0)] * 10, ut=999955), tf("B", [(1, 0, 0)] * 10, ut=999956), H2H())
    check("isn't a top-flight team" in cook.wide_league_problem(cup, low), "cup with lower-tier sides: out")
    top = MatchForm(tf("A", [(1, 0, 0)] * 10, ut=39), tf("B", [(1, 0, 0)] * 10, ut=40), H2H())
    check(cook.wide_league_problem(cup, top) == "", "cup between two first-division sides: passes")


def early():
    print("56/57 early settle")

    def leg(mid, oid):
        return {"market_id": mid, "outcome_id": oid, "specifier": ""}

    def live(i, j, ht, phase="2h"):
        return MatchResult(state="live", live=(i, j), ht=ht, phase=phase, minute=47 if phase == "2h" else None,
                           status_id=7 if phase == "2h" else 31)
    r = early_settle(leg("57", "76"), live(4, 0, (2, 0)))
    check(r and r[0] == "won", f"57 No won once away 0 at HT: {r}")
    r = early_settle(leg("57", "74"), live(2, 0, (2, 0), "ht"))
    check(r and r[0] == "lost", f"57 Yes lost at HT with away 0: {r}")
    r = early_settle(leg("57", "76"), live(1, 2, (1, 1)))
    check(r and r[0] == "lost", f"57 No lost once away scored in both halves: {r}")
    check(early_settle(leg("57", "76"), live(1, 1, (1, 1))) is None, "57 No, away scored in H1 only so far: open")
    r = early_settle(leg("56", "76"), live(0, 1, (0, 1), "ht"))
    check(r and r[0] == "won", f"56 No won at HT with home 0: {r}")
    check(early_settle(leg("56", "76"), MatchResult(state="live", live=(0, 0), phase="1h", minute=30)) is None,
          "1st half: not yet")


unders()
guard()
widening()
early()
print(f"\n{len(FAILS)} failed" if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
