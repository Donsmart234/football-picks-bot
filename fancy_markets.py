"""Cook market catalogue: every SportyBet NG market the cook engine may use, how it is priced by the stats side,
and how it is settled.

Market ids / outcome ids were read off real SportyBet NG event pages (GET /api/ng/factsCenter/event?productId=3) on
2026-12-14: Juventus v Monza (Serie A), Hull City v Tottenham (Premier League), Espanyol v Celta (LaLiga), all with
1,200-2,000 open markets. Each outcome there carries the feed's own margin-free `probability`.

Two groups:
  standard  1X2 (wins only), Double Chance, Draw No Bet, goal Overs (match / team), GG (BTTS Yes), Asian handicap
  fancy     penalty awarded, 3 goals in a row, lead by 3, sending off, bookings, corners, clean sheet No, win to nil
            No, scoring in both halves, winning a half

Not on SportyBet NG (checked on all three events): "both teams to be carded / booked" (only one team's bookings per
market, 900304 / 900305, so it can't be one leg), "own goal" (no market). Listed but left out on purpose:
Highest Scoring Half (52) and Winning Margin (15) never reach the ~75% bar; Match Cards N+ (800063, SPORTING_RISK
outcome ids) has no settlement source we trust; header / substitute goal (900986 / 900606), shots, fouls, offsides,
throw-ins, goal kicks: no team stats feed to cross-check; every half / minute goal market unless asked.

Stats models (independent of the price):
  grid     Dixon-Coles Poisson score grid from model v2 (both teams' last 10, league averages, time decay)
  halves   the same expected goals split 45 / 55 over the halves, independent Poisson per half
  run3     P(a side scores 3+ goals in a row): goals of two Poisson processes arrive in a uniformly random order given
           the final score, so it is an exact count over orderings, summed over the score grid
  lead3    P(a side leads by 3+ at any time): same idea, lattice paths that touch a 3-goal margin
  penalty  P(no penalty) = exp(-lambda), lambda = both teams' penalties awarded per game this league season (scored +
           missed, Sportradar season stats), shrunk to the league mean
  red      P(no sending off) from both teams' red + second-yellow cards per game, shrunk to the league mean
  bookings yellow (+2 per red) cards per game per team, negative binomial (variance 1.4 x mean), shrunk
  corners  corners per game per team, negative binomial (variance 1.6 x mean), shrunk
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from functools import lru_cache

from markets import Grid, spec_value

FANCY = "fancy"
STANDARD = "standard"


@dataclass(frozen=True)
class MDef:
    mid: str
    name: str                      # plain market name shown on a leg
    group: str                     # fancy | standard
    model: str                     # grid | halves | run3 | lead3 | penalty | red | bookings | corners
    outcomes: dict = field(default_factory=dict)   # outcome id -> pick label ({home} / {away} filled in)
    under: frozenset = frozenset()  # outcome ids that are "under / No"-type (labelled; goal unders need asking)
    goal_under: frozenset = frozenset()   # outcome ids that are goal unders (never used unless the user asks)
    tags: tuple = ()               # words a user can filter on
    line: str = ""                 # specifier key carrying the line (total / hcp), "" = no line
    side: str = ""                 # home | away | any (for team markets)


def _d(mid, name, group, model, outcomes, tags, under=(), goal_under=(), line="", side=""):
    return MDef(mid, name, group, model, dict(outcomes), frozenset(under), frozenset(goal_under), tuple(tags), line,
                side)


CATALOGUE: dict[str, MDef] = {m.mid: m for m in [
    # ---------------- standard
    _d("1", "1X2", STANDARD, "grid", {"1": "{home} to win", "3": "{away} to win"}, ("win", "1x2", "home win", "away win")),
    _d("10", "Double Chance", STANDARD, "grid", {"9": "{home} or Draw", "10": "{home} or {away}", "11": "Draw or {away}"},
       ("dc", "double chance")),
    _d("11", "Draw No Bet", STANDARD, "grid", {"4": "{home} (DNB)", "5": "{away} (DNB)"}, ("dnb", "draw no bet")),
    _d("18", "Over/Under", STANDARD, "grid", {"12": "Over {line}", "13": "Under {line}"}, ("goals", "over"),
       under=("13",), goal_under=("13",), line="total"),
    _d("19", "Home Team Over/Under", STANDARD, "grid", {"12": "{home} Over {line}", "13": "{home} Under {line}"},
       ("goals", "over", "team goals"), under=("13",), goal_under=("13",), line="total", side="home"),
    _d("20", "Away Team Over/Under", STANDARD, "grid", {"12": "{away} Over {line}", "13": "{away} Under {line}"},
       ("goals", "over", "team goals"), under=("13",), goal_under=("13",), line="total", side="away"),
    _d("29", "GG/NG", STANDARD, "grid", {"74": "GG (both teams score)", "76": "NG (not both score)"},
       ("gg", "btts"), under=("76",), goal_under=("76",)),
    _d("16", "Asian Handicap", STANDARD, "grid", {"1714": "{home} ({hcp})", "1715": "{away} ({hcp_away})"},
       ("handicap",), line="hcp"),
    # ---------------- fancy
    _d("900987", "Penalty Awarded", FANCY, "penalty", {"76": "No penalty"}, ("penalty", "no penalty"), under=("76",)),
    _d("60020", "Any Team To Score 3 or More Goals in a Row", FANCY, "run3", {"76": "No"},
       ("3 in a row", "in a row"), under=("76",), goal_under=("76",), side="any"),
    _d("60021", "Home Team To Score 3 or More Goals in a Row", FANCY, "run3", {"76": "No ({home})"},
       ("3 in a row", "in a row"), under=("76",), goal_under=("76",), side="home"),
    _d("60022", "Away Team To Score 3 or More Goals in a Row", FANCY, "run3", {"76": "No ({away})"},
       ("3 in a row", "in a row"), under=("76",), goal_under=("76",), side="away"),
    _d("60302", "Any Team to Lead by 3 Goals at Any Time", FANCY, "lead3", {"76": "No"}, ("lead by 3", "lead"),
       under=("76",), goal_under=("76",), side="any"),
    _d("60305", "Home Team to Lead by 3 Goals at Any Time", FANCY, "lead3", {"76": "No ({home})"},
       ("lead by 3", "lead"), under=("76",), goal_under=("76",), side="home"),
    _d("60308", "Away Team to Lead by 3 Goals at Any Time", FANCY, "lead3", {"76": "No ({away})"},
       ("lead by 3", "lead"), under=("76",), goal_under=("76",), side="away"),
    _d("146", "Sending Off", FANCY, "red", {"76": "No red card"}, ("red card", "sending off", "cards"), under=("76",)),
    _d("139", "Bookings Over/Under", FANCY, "bookings", {"12": "Over {line} bookings", "13": "Under {line} bookings"},
       ("cards", "bookings"), under=("13",), line="total"),
    _d("900304", "Home Team Total Bookings", FANCY, "bookings",
       {"30": "{home} Over {line} bookings", "31": "{home} Under {line} bookings"}, ("cards", "bookings"),
       under=("31",), line="total", side="home"),
    _d("900305", "Away Team Total Bookings", FANCY, "bookings",
       {"30": "{away} Over {line} bookings", "31": "{away} Under {line} bookings"}, ("cards", "bookings"),
       under=("31",), line="total", side="away"),
    _d("166", "Corners Over/Under", FANCY, "corners", {"12": "Over {line} corners", "13": "Under {line} corners"},
       ("corners",), under=("13",), line="total"),
    _d("900300", "Home Team Total Corners", FANCY, "corners",
       {"30": "{home} Over {line} corners", "31": "{home} Under {line} corners"}, ("corners",), under=("31",),
       line="total", side="home"),
    _d("900301", "Away Team Total Corners", FANCY, "corners",
       {"30": "{away} Over {line} corners", "31": "{away} Under {line} corners"}, ("corners",), under=("31",),
       line="total", side="away"),
    _d("31", "Home Team Clean Sheet", FANCY, "grid", {"76": "No ({away} score)"}, ("clean sheet",)),
    _d("32", "Away Team Clean Sheet", FANCY, "grid", {"76": "No ({home} score)"}, ("clean sheet",)),
    _d("33", "Home Team to Win to Nil", FANCY, "grid", {"76": "No"}, ("win to nil",), under=("76",)),
    _d("34", "Away Team to Win to Nil", FANCY, "grid", {"76": "No"}, ("win to nil",), under=("76",)),
    _d("56", "Home Team to Score in Both Halves", FANCY, "halves", {"74": "Yes ({home})", "76": "No ({home})"},
       ("both halves", "halves"), under=("76",), goal_under=("76",), side="home"),
    _d("57", "Away Team to Score in Both Halves", FANCY, "halves", {"74": "Yes ({away})", "76": "No ({away})"},
       ("both halves", "halves"), under=("76",), goal_under=("76",), side="away"),
    _d("900984", "Goal in Both Halves", FANCY, "halves", {"74": "Yes"}, ("both halves", "halves")),
    _d("48", "Home Team to Win Both Halves", FANCY, "halves", {"76": "No"}, ("halves", "win both halves"),
       under=("76",), side="home"),
    _d("49", "Away Team to Win Both Halves", FANCY, "halves", {"76": "No"}, ("halves", "win both halves"),
       under=("76",), side="away"),
    _d("50", "Home Team to Win Either Half", FANCY, "halves", {"74": "Yes ({home})"}, ("halves", "win either half"),
       side="home"),
    _d("51", "Away Team to Win Either Half", FANCY, "halves", {"74": "Yes ({away})"}, ("halves", "win either half"),
       side="away"),
    _d("863", "Home Team or Any Clean Sheet", FANCY, "grid", {"74": "Yes ({home} win or a clean sheet)"},
       ("clean sheet",), side="home"),
    _d("865", "Away Team or Any Clean Sheet", FANCY, "grid", {"74": "Yes ({away} win or a clean sheet)"},
       ("clean sheet",), side="away"),
]}

# Requested by the user (2026-12-14) but not offered by SportyBet NG (checked on three top-league events)
NOT_ON_SPORTYBET = {
    "both teams carded": "SportyBet NG has no 'both teams to be booked' market; only one team's bookings per market "
                         "(Home / Away Team Total Bookings), which can't be one leg",
    "own goal": "no own-goal market on SportyBet NG",
}

MARKET_IDS = ",".join(CATALOGUE)


def is_fancy(mid: str) -> bool:
    m = CATALOGUE.get(str(mid))
    return bool(m and m.group == FANCY)


def line_of(m: MDef, spec: str) -> float | None:
    if not m.line:
        return None
    try:
        v = float(spec_value(spec or "", m.line) or "nan")
    except ValueError:
        return None
    return None if v != v else v


def usable_spec(m: MDef, spec: str) -> bool:
    """Half lines only (x.5) for totals and handicaps: no push / split stakes."""
    if not m.line:
        return not spec
    v = line_of(m, spec)
    return v is not None and abs(abs(v) % 1 - 0.5) < 1e-9


def pick_label(m: MDef, outcome_id: str, spec: str, home: str, away: str, desc: str = "") -> str:
    tpl = m.outcomes.get(str(outcome_id)) or desc or str(outcome_id)
    v = line_of(m, spec)
    hcp = hcp_away = line = ""
    if v is not None:
        line = f"{v:g}"
        hcp = f"{v:+g}"
        hcp_away = f"{-v:+g}"
    return tpl.format(home=home, away=away, line=line, hcp=hcp, hcp_away=hcp_away)


# ------------------------------------------------------------------ distributions
def poisson_pmf(lam: float, n: int) -> list[float]:
    lam = max(lam, 1e-6)
    p = [math.exp(-lam)]
    for k in range(1, n + 1):
        p.append(p[-1] * lam / k)
    return p


def nb_pmf(mean: float, var_factor: float, n: int) -> list[float]:
    """Negative binomial with variance = var_factor * mean (falls back to Poisson at factor <= 1)."""
    mean = max(mean, 1e-6)
    if var_factor <= 1.0001:
        return poisson_pmf(mean, n)
    var = var_factor * mean
    p = mean / var                      # success prob
    r = mean * mean / (var - mean)      # size
    out = [p ** r]
    for k in range(1, n + 1):
        out.append(out[-1] * (k - 1 + r) / k * (1 - p))
    return out


def prob_over(pmf: list[float], line: float) -> float:
    return sum(x for k, x in enumerate(pmf) if k > line)


# ------------------------------------------------------------------ goal orderings (exact counts)
@lru_cache(maxsize=None)
def _count_no_run(h: int, a: int, k: int, which: str) -> int:
    """Number of orderings of h home goals and a away goals where `which` side (home | away | any) never scores k in a
    row."""
    from functools import lru_cache as _lc

    @_lc(maxsize=None)
    def f(i: int, j: int, last: int, run: int) -> int:
        if i == 0 and j == 0:
            return 1
        tot = 0
        if i > 0:          # next goal home
            r = run + 1 if last == 1 else 1
            if not ((which in ("home", "any")) and r >= k):
                tot += f(i - 1, j, 1, r)
        if j > 0:
            r = run + 1 if last == 2 else 1
            if not ((which in ("away", "any")) and r >= k):
                tot += f(i, j - 1, 2, r)
        return tot
    return f(h, a, 0, 0)


@lru_cache(maxsize=None)
def _count_no_lead(h: int, a: int, k: int, which: str) -> int:
    """Orderings in which the margin never reaches k for `which` side (home: h-a >= k, away: a-h >= k, any: both)."""
    from functools import lru_cache as _lc

    @_lc(maxsize=None)
    def f(i: int, j: int) -> int:          # i home goals placed, j away goals placed
        d = i - j
        if (which in ("home", "any") and d >= k) or (which in ("away", "any") and -d >= k):
            return 0
        if i == h and j == a:
            return 1
        tot = 0
        if i < h:
            tot += f(i + 1, j)
        if j < a:
            tot += f(i, j + 1)
        return tot
    return f(0, 0)


def _comb(n: int, r: int) -> int:
    return math.comb(n, r)


def p_run(grid: Grid, which: str, k: int = 3) -> float:
    """P(`which` side scores k+ in a row) over a score grid (orderings uniformly random given the score)."""
    tot = 0.0
    for i, j, p in grid.cells:
        if p < 1e-9:
            continue
        n_all = _comb(i + j, i)
        tot += p * (1 - _count_no_run(i, j, k, which) / n_all)
    return tot


def p_lead(grid: Grid, which: str, k: int = 3) -> float:
    tot = 0.0
    for i, j, p in grid.cells:
        if p < 1e-9:
            continue
        n_all = _comb(i + j, i)
        tot += p * (1 - _count_no_lead(i, j, k, which) / n_all)
    return tot


# ------------------------------------------------------------------ grid / halves models
H1_SHARE = 0.45


def grid_prob(mid: str, oid: str, spec: str, lh: float, la: float, rho: float = 0.0) -> float | None:
    """Stats probability of one outcome from expected goals (lh, la). None when the model doesn't cover it."""
    m = CATALOGUE.get(mid)
    if m is None:
        return None
    if m.model == "halves":
        return halves_prob(mid, oid, lh, la)
    g = Grid(lh, la, rho)
    if m.model == "run3":
        p = p_run(g, m.side, 3)
        return {"74": p, "76": 1 - p}.get(oid)
    if m.model == "lead3":
        p = p_lead(g, m.side, 3)
        return {"74": p, "76": 1 - p}.get(oid)
    if m.model != "grid":
        return None
    if mid == "1":
        return {"1": g.prob(lambda i, j: i > j), "3": g.prob(lambda i, j: i < j)}.get(oid)
    if mid == "10":
        return {"9": g.prob(lambda i, j: i >= j), "10": g.prob(lambda i, j: i != j),
                "11": g.prob(lambda i, j: i <= j)}.get(oid)
    if mid == "11":
        h, a = g.prob(lambda i, j: i > j), g.prob(lambda i, j: i < j)
        return {"4": h / (h + a), "5": a / (h + a)}.get(oid) if h + a > 0 else None
    if mid in ("18", "19", "20"):
        v = line_of(m, spec)
        if v is None:
            return None
        if mid == "18":
            over = g.prob(lambda i, j: i + j > v)
        elif mid == "19":
            over = g.prob(lambda i, j: i > v)
        else:
            over = g.prob(lambda i, j: j > v)
        return {"12": over, "13": 1 - over}.get(oid)
    if mid == "29":
        y = g.prob(lambda i, j: i > 0 and j > 0)
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "16":
        v = line_of(m, spec)
        if v is None:
            return None
        hw = g.prob(lambda i, j: i + v > j)
        return {"1714": hw, "1715": 1 - hw}.get(oid)
    if mid == "31":                       # home clean sheet: yes = away 0
        y = g.prob(lambda i, j: j == 0)
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "32":
        y = g.prob(lambda i, j: i == 0)
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "33":
        y = g.prob(lambda i, j: i > j and j == 0)
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "34":
        y = g.prob(lambda i, j: j > i and i == 0)
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "863":
        y = g.prob(lambda i, j: i > j or i == 0 or j == 0)
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "865":
        y = g.prob(lambda i, j: j > i or i == 0 or j == 0)
        return {"74": y, "76": 1 - y}.get(oid)
    return None


def halves_prob(mid: str, oid: str, lh: float, la: float) -> float | None:
    s1, s2 = H1_SHARE, 1 - H1_SHARE
    g1, g2 = Grid(lh * s1, la * s1), Grid(lh * s2, la * s2)
    if mid in ("56", "57"):
        lam = lh if mid == "56" else la
        y = (1 - math.exp(-lam * s1)) * (1 - math.exp(-lam * s2))
        return {"74": y, "76": 1 - y}.get(oid)
    if mid == "900984":
        y = (1 - math.exp(-(lh + la) * s1)) * (1 - math.exp(-(lh + la) * s2))
        return {"74": y, "76": 1 - y}.get(oid)
    if mid in ("48", "49", "50", "51"):
        home = mid in ("48", "50")
        w1 = g1.prob((lambda i, j: i > j) if home else (lambda i, j: j > i))
        w2 = g2.prob((lambda i, j: i > j) if home else (lambda i, j: j > i))
        if mid in ("48", "49"):
            y = w1 * w2
        else:
            y = 1 - (1 - w1) * (1 - w2)
        return {"74": y, "76": 1 - y}.get(oid)
    return None


# ------------------------------------------------------------------ count models (season team stats)
PRIORS = {               # league-mean fallbacks per team per game (used when the season table has none)
    "pen": 0.14, "red": 0.07, "book": 2.1, "corner": 4.9,
}
SHRINK_GAMES = {"pen": 10, "red": 10, "book": 6, "corner": 6}
VAR_FACTOR = {"book": 1.4, "corner": 1.6}


def shrunk(total: float, games: int, prior: float, k: int) -> float:
    return (total + prior * k) / (games + k) if games >= 0 else prior


def count_prob(mid: str, oid: str, spec: str, h: dict, a: dict, league: dict | None = None) -> tuple[float | None, str]:
    """Stats probability of a count market from both teams' season stats rows (see cook.season_row).
    Returns (probability or None, short reason / basis)."""
    m = CATALOGUE.get(mid)
    if m is None or not h or not a:
        return None, "no season team stats"
    lg = league or {}
    if min(h.get("games", 0), a.get("games", 0)) < 5:
        return None, f"too few league games this season ({h.get('games', 0)}/{a.get('games', 0)})"
    if m.model == "penalty":
        pr = lg.get("pen") or PRIORS["pen"]
        lh = shrunk(h["pens"], h["games"], pr, SHRINK_GAMES["pen"])
        la = shrunk(a["pens"], a["games"], pr, SHRINK_GAMES["pen"])
        p_no = math.exp(-(lh + la))
        return {"76": p_no, "74": 1 - p_no}.get(oid), (f"penalties won per game {h['pens']}/{h['games']} and "
                                                        f"{a['pens']}/{a['games']}")
    if m.model == "red":
        pr = lg.get("red") or PRIORS["red"]
        lh = shrunk(h["reds"], h["games"], pr, SHRINK_GAMES["red"])
        la = shrunk(a["reds"], a["games"], pr, SHRINK_GAMES["red"])
        p_no = math.exp(-(lh + la))
        return {"76": p_no, "74": 1 - p_no}.get(oid), f"red cards {h['reds']}/{h['games']} and {a['reds']}/{a['games']}"
    v = line_of(m, spec)
    if v is None:
        return None, "no line"
    if m.model == "bookings":
        pr = lg.get("book") or PRIORS["book"]
        bh = shrunk(h["yellows"] + 2 * h["reds"], h["games"], pr, SHRINK_GAMES["book"])
        ba = shrunk(a["yellows"] + 2 * a["reds"], a["games"], pr, SHRINK_GAMES["book"])
        mean = bh if m.side == "home" else ba if m.side == "away" else bh + ba
        basis = f"bookings per game {bh:.1f} / {ba:.1f}"
        vf = VAR_FACTOR["book"]
    elif m.model == "corners":
        pr = lg.get("corner") or PRIORS["corner"]
        ch = shrunk(h["corners"], h["games"], pr, SHRINK_GAMES["corner"])
        ca = shrunk(a["corners"], a["games"], pr, SHRINK_GAMES["corner"])
        mean = ch if m.side == "home" else ca if m.side == "away" else ch + ca
        basis = f"corners per game {ch:.1f} / {ca:.1f}"
        vf = VAR_FACTOR["corner"]
    else:
        return None, "no model"
    pmf = nb_pmf(mean, vf, 60)
    over = prob_over(pmf, v)
    over_ids, under_ids = ("12", "30"), ("13", "31")
    if oid in over_ids:
        return over, basis
    if oid in under_ids:
        return 1 - over, basis
    return None, basis


# ------------------------------------------------------------------ market words (user filters)
WORDS: list[tuple[str, tuple[str, ...]]] = [
    # (regex, catalogue tags it selects); order matters: specific before generic
    (r"\bno\s*penalt(?:y|ies)\b|\bpenalt(?:y|ies)\b|\bno\s*pen\b", ("penalty",)),
    (r"\b(?:3|three)\s*(?:goals?\s*)?in\s*a\s*row\b|\bin\s*a\s*row\b", ("3 in a row",)),
    (r"\blead\s*by\s*(?:3|three)\b", ("lead by 3",)),
    (r"\bred\s*cards?\b|\bsending\s*off\b|\bsent\s*off\b", ("red card",)),
    (r"\bcards?\b|\bbookings?\b|\bbooked\b|\byellow", ("cards",)),
    (r"\bcorners?\b", ("corners",)),
    (r"\bclean\s*sheets?\b", ("clean sheet",)),
    (r"\bwin\s*to\s*nil\b", ("win to nil",)),
    (r"\bboth\s*halves\b|\beither\s*half\b|\bhalves\b", ("halves",)),
]
STANDARD_WORDS: list[tuple[str, tuple[str, str] | tuple]] = [
    (r"\bgg\b|\bbtts(?!\s*no)\b|\bboth\s*teams?\s*(?:to\s*)?score\b(?!\s*no)", ("29", "74")),
    (r"\bng\b|\bbtts\s*no\b|\bno\s*gg\b", ("29", "76")),
    (r"\bdouble\s*chance\b|\bdc\b|\b1x\b|\bx2\b", ("10", "")),
    (r"\bdraw\s*no\s*bet\b|\bdnb\b", ("11", "")),
    (r"\bhome\s*wins?\b", ("1", "1")),
    (r"\baway\s*wins?\b", ("1", "3")),
    (r"\b(?:straight\s*)?wins?\b|\b1x2\b", ("1", "")),
    (r"\bhandicaps?\b|\bah\b", ("16", "")),
]


def market_filter_from_text(text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Market words in `text` -> (list of (market_id, outcome_id or "", line or "") selectors, plain names).
    Over lines: "over 1.5" / "over 2.5" / "overs"."""
    t = (text or "").lower()
    sel: list[tuple[str, str, str]] = []
    names: list[str] = []
    for rx, tags in WORDS:
        if re.search(rx, t):
            for m in CATALOGUE.values():
                if any(tg in m.tags for tg in tags):
                    for oid in m.outcomes:
                        sel.append((m.mid, oid, ""))
            names.append(tags[0])
            t = re.sub(rx, " ", t)
    for mm in re.finditer(r"\bover\s*(\d(?:\.5)?)\s*(?:goals?)?\b", t):
        try:
            v = float(mm.group(1))
        except ValueError:
            continue
        if abs(v % 1 - 0.5) > 1e-9:
            v = v - 0.5 if v >= 1 else 0.5
        sel.append(("18", "12", f"{v:g}"))
        names.append(f"over {v:g}")
    t2 = re.sub(r"\bover\s*\d(?:\.5)?", " ", t)
    if re.search(r"\bovers?\b|\bgoals?\b", t2) and not any(s[0] == "18" for s in sel):
        for mid in ("18", "19", "20"):
            sel.append((mid, "12", ""))
        names.append("goal overs")
    for mm in re.finditer(r"\bunder\s*(\d(?:\.5)?)\b", t):
        v = float(mm.group(1))
        if abs(v % 1 - 0.5) > 1e-9:
            v = v + 0.5
        sel.append(("18", "13", f"{v:g}"))
        names.append(f"under {v:g}")
    for rx, (mid, oid) in STANDARD_WORDS:
        if re.search(rx, t):
            sel.append((mid, oid, ""))
            names.append({"29": "GG" if oid == "74" else "NG", "10": "double chance", "11": "draw no bet",
                          "16": "handicap"}.get(mid, "home win" if oid == "1" else "away win" if oid == "3" else "wins"))
            t = re.sub(rx, " ", t)
    seen = set()
    out = []
    for s in sel:
        if s not in seen:
            seen.add(s)
            out.append(s)
    return out, list(dict.fromkeys(names))
