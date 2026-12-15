"""Cook engine: builds one SportyBet NG code on command from well-analysed legs.

Modes
  normal   standard markets (wins, double chance, DNB, goal Overs, GG, handicap on the stronger side) to about the
           asked odds (a single number = +/- 10%), default 4.5-5.5
  fancy    mostly fancy markets (fancy_markets.py) to 20-50 total odds by default; strong standard legs only fill
           the gap and the ratio is shown
  mega     long ticket, 500-1000 by default, up to 50 legs, any catalogue market
  market   one market (or a few) as a hard filter with no odds target: every match in the window / competition
           whose leg passes, one code, plus how many matches were rejected and why

Quality bar ("no rubbish"), per leg (COOK_MIN_P, default 0.75):
  p_market  margin-free probability: the feed's own outcome probability when listed, else the de-margined price
  p_stats   an independent stats probability (fancy_markets.py models: goals grid / orderings from both teams' last
            10, or this league season's penalties, cards, corners per game). Missing stats = the leg is out.
  est       standard markets: model v2 blend + calibration (backtested); fancy: 0.6 x p_market + 0.4 x p_stats
  pass      est >= min_p, p_market >= min_p - 0.03, p_stats >= min_p - 0.05, and a last-10 record rule for goal
            markets (team Over / match Over / GG / win / DC / DNB / handicap)
  never     goal unders and NG unless the user says "under" / asks for NG; draws; half / minute goal markets; a
            handicap on the weaker side; two legs from one match
Top leagues first (leagues.py, domestic cups only when named, national teams FIFA top ~50); other leagues only when
the top leagues can't reach the target, and those legs are tagged "wider league". Legs are ranked by est and added
until the total odds land inside the band; if the qualifying legs can't reach it, the code is booked with what passed
and the reply says so (no padding with weak legs).
"""
from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
import leagues
import model
import safety
from bookmakers import BookingError, Event, Selection
from cookparse import CookRequest, describe
from fancy_markets import (CATALOGUE, FANCY, MARKET_IDS, STANDARD, Grid, count_prob, grid_prob, halves_prob, is_fancy,
                           line_of, pick_label, usable_spec)

log = logging.getLogger(__name__)
TZ = ZoneInfo(config.LOCAL_TZ)

MIN_P = float(os.environ.get("COOK_MIN_P") or 0.75)
STATS_TOL = 0.05
MKT_TOL = 0.03
MAX_TOP_EVENTS = int(os.environ.get("COOK_MAX_EVENTS") or 60)
MAX_WIDE_EVENTS = int(os.environ.get("COOK_MAX_WIDE") or 40)
LEG_ODDS = {"normal": (1.15, 2.60), "fancy": (1.20, 2.60), "mega": (1.15, 2.60), "market": (1.04, 4.00)}
# mega: 50 legs at 1.15 = 1,083, so a leg below 1.15 can't help a 50-leg ticket reach 500-1000
MAX_LEGS = {"normal": 14, "fancy": 22, "mega": 50, "market": 50}
STANDARD_SHARE = 0.4            # fancy cook: at most this share of standard legs
SB_MAX = 50                     # SportyBet's betslip maximum
NEAREST_LONG_HOURS = int(os.environ.get("COOK_NEAREST_HOURS") or 1440)   # 60 days: second look for a competition's next game
_EXCLUDE = re.compile(r"simulated|\bsrl\b|esoccer|e-football|virtual|ebattle|friendl|\bwomen|\bu-?(1[5-9]|2[0-3])\b|"
                      r"reserve|youth|amateur|primavera|\bu-?20\b|\bu-?19\b|youth league|next pro", re.I)
STD_KIND = {"1": "1x2", "10": "dc", "11": "dnb", "18": "total", "19": "team_total", "20": "team_total", "29": "btts",
            "16": "other"}
# blowout guard (user's rule 2026-12-15, after "Lead by 3: No" lost on Atalanta 3-0 Genoa and Volendam 4-0 Eindhoven):
# "No" on lead-by-3 / clean sheet / win to nil is out when the side that would beat it is priced under FAV_PRICE in
# 1X2, or when the goals model (Poisson on both teams' xG) gives a 3+ goal margin more than MARGIN3_MAX
FAV_PRICE = float(os.environ.get("COOK_FAV_PRICE") or 1.70)
MARGIN3_MAX = float(os.environ.get("COOK_MARGIN3_MAX") or 0.12)
# market id -> the side whose big win beats the "No" ("any" = either side)
BLOWOUT_NO = {"60302": "any", "60305": "home", "60308": "away", "31": "home", "32": "away", "33": "home", "34": "away"}
# same guard for "3 goals in a row: No" (60020/1/2) and "Win both halves: No" (48/49) against the strong side (user's
# rule 2026-12-15): out when that side is under FAV_PRICE in 1X2, or the model gives it 3+ goals over RUN3_MAX /
# winning both halves over WBH_MAX
RUN3_MAX = float(os.environ.get("COOK_RUN3_MAX") or 0.25)
WBH_MAX = float(os.environ.get("COOK_WBH_MAX") or 0.20)
RUN3_NO = {"60020": "any", "60021": "home", "60022": "away"}
WBH_NO = {"48": "home", "49": "away"}
# "Score in both halves: No" (56/57) is a goal under (never used unless the user asks for unders). When unders are
# allowed it's out against the scoring side (L4A9LB, 2026-12-15: Gokulam scored in both halves): 1X2 under FAV_PRICE,
# the model gives it both halves over SBH_MAX, or it scored in both halves in SBH_REC_MAX+ of its last 10
SBH_MAX = float(os.environ.get("COOK_SBH_MAX") or 0.22)
SBH_REC_MAX = int(os.environ.get("COOK_SBH_REC_MAX") or 4)
SBH_NO = {"56": "home", "57": "away"}
REUSE = re.compile(r"\b(reuse|same)\s+(games?|matches|fixtures)\b|\ballow\s+repeats?\b", re.I)
NON_DOMESTIC = {7, 679, 34480} | {ut for ut, row in leagues.TOP_LEAGUES.items() if row[2] in ("cup", "national")}


def win_phrase(label: str) -> str:
    if label.startswith("next"):
        return "in the " + label
    if label in ("today", "tomorrow"):
        return label
    if label == "weekend":
        return "this weekend"
    return "on " + label


def sel_key(l) -> str:
    g = (lambda k: l.get(k)) if isinstance(l, dict) else (lambda k: getattr(l, k, None))
    return f"{g('event_id')}|{g('market_id')}|{g('specifier') or ''}|{g('outcome_id')}"


def uid_of(competitor_id: str) -> str:
    s = str(competitor_id or "").rsplit(":", 1)[-1]
    return s if s.isdigit() and len(s) <= 9 else ""


@dataclass
class CLeg:
    event: Event
    market_id: str
    specifier: str
    outcome_id: str
    odds: float
    p_market: float
    p_stats: float | None
    est: float
    group: str
    market: str
    pick: str
    basis: str = ""
    wide: bool = False
    reason: str = ""            # "" = passes

    @property
    def event_id(self) -> str:
        return self.event.event_id

    def to_json(self) -> dict:
        e = self.event
        local = e.start.astimezone(TZ)
        m = CATALOGUE.get(self.market_id)
        under = bool(m and self.outcome_id in m.under)
        return {"event_id": e.event_id, "match": e.name, "home": e.home, "away": e.away,
                "home_uid": uid_of(e.home_id), "away_uid": uid_of(e.away_id), "league": e.league_full,
                "category": e.category, "tournament_id": e.tournament_id, "kickoff": e.start.isoformat(),
                "kickoff_local": local.strftime("%a %d %b %H:%M"), "market": self.market,
                "market_id": self.market_id, "specifier": self.specifier, "outcome_id": self.outcome_id,
                "pick": self.pick, "odds": round(self.odds, 2), "est": round(self.est, 4),
                "p_market": round(self.p_market, 4), "p_stats": None if self.p_stats is None else round(self.p_stats, 4),
                "group": self.group, "fancy": self.group == FANCY, "under_type": under, "wide": self.wide,
                "why": self.basis, "verdict": "confirmed"}


@dataclass
class Season:
    rows: dict = field(default_factory=dict)     # uid -> {games, pens, reds, yellows, corners}
    means: dict = field(default_factory=dict)    # per team-game league means: pen, red, book, corner


# ------------------------------------------------------------------ record rules (last 10, goal markets)
def _n(games, cond, n=None) -> int:
    g = games[:n] if n else games
    return sum(1 for x in g if cond(x))


def _strength(games) -> float:
    if not games:
        return 0.0
    pts = sum(3 if g.gf > g.ga else 1 if g.gf == g.ga else 0 for g in games)
    return pts / len(games) + 0.5 * sum(g.gf - g.ga for g in games) / len(games)


def margin3(lh: float, la: float) -> tuple[float, float]:
    """(P(home wins by 3+), P(away wins by 3+)) from the Poisson goals grid on both teams' xG."""
    g = Grid(lh, la, model.rho())
    return g.prob(lambda i, j: i - j >= 3), g.prob(lambda i, j: j - i >= 3)


def blowout_problem(mid: str, oid: str, lam, o1: float | None, o3: float | None) -> str:
    """'' = passes. Lead by 3 / clean sheet / win to nil "No": out against a strong favourite or a likely 3+ margin."""
    side = BLOWOUT_NO.get(mid)
    if side is None or oid != "76":
        return ""
    if not lam:
        return "no goals model for the 3-goal-margin check"
    ph, pa = margin3(lam[0], lam[1])
    if side == "any":
        fav = min([x for x in (o1, o3) if x] or [0])
        p3, who = ph + pa, "a 3+ goal margin"
    else:
        fav = o1 if side == "home" else o3
        p3, who = (ph if side == "home" else pa), f"a 3+ goal {side} win"
    if fav and fav + 1e-9 < FAV_PRICE:
        return f"strong favourite (1X2 {fav:.2f} under {FAV_PRICE:.2f}): blowout risk"
    if p3 > MARGIN3_MAX + 1e-9:
        return f"goals model gives {who} {p3:.0%} (over {MARGIN3_MAX:.0%})"
    return ""


def score3(lh: float, la: float) -> tuple[float, float]:
    """(P(home scores 3+), P(away scores 3+)) from the Poisson goals grid on both teams' xG."""
    g = Grid(lh, la, model.rho())
    return g.prob(lambda i, j: i >= 3), g.prob(lambda i, j: j >= 3)


def run3_problem(mid: str, oid: str, lam, o1: float | None, o3: float | None) -> str:
    """'' = passes. "3 goals in a row: No" is out against a strong favourite or a side likely to score 3+.
    'any' checks both sides (either one scoring 3 in a row beats the No)."""
    side = RUN3_NO.get(mid)
    if side is None or oid != "76":
        return ""
    if not lam:
        return "no goals model for the 3-in-a-row check"
    ph, pa = score3(lam[0], lam[1])
    sides = ("home", "away") if side == "any" else (side,)
    for sd in sides:
        fav = o1 if sd == "home" else o3
        if fav and fav + 1e-9 < FAV_PRICE:
            return f"strong favourite (1X2 {fav:.2f} under {FAV_PRICE:.2f}): 3-in-a-row risk"
    for sd in sides:
        p = ph if sd == "home" else pa
        if p > RUN3_MAX + 1e-9:
            return f"goals model gives the {sd} side 3+ goals {p:.0%} (over {RUN3_MAX:.0%})"
    return ""


def wbh_problem(mid: str, oid: str, lam, o1: float | None, o3: float | None) -> str:
    """'' = passes. "Win both halves: No" is out when that side is a strong favourite or the model has it winning both
    halves over WBH_MAX."""
    side = WBH_NO.get(mid)
    if side is None or oid != "76":
        return ""
    if not lam:
        return "no goals model for the win-both-halves check"
    fav = o1 if side == "home" else o3
    if fav and fav + 1e-9 < FAV_PRICE:
        return f"strong favourite (1X2 {fav:.2f} under {FAV_PRICE:.2f}): win-both-halves risk"
    no = halves_prob(mid, "76", lam[0], lam[1])
    p = 1 - no if no is not None else 0.0
    if p > WBH_MAX + 1e-9:
        return f"goals model gives the {side} side both halves {p:.0%} (over {WBH_MAX:.0%})"
    return ""


def sbh_problem(mid: str, oid: str, lam, o1: float | None, o3: float | None, form=None) -> str:
    """'' = passes. "Score in both halves: No" (56/57) is out when that side is a strong favourite, the model gives it
    both halves over SBH_MAX, or it scored in both halves in SBH_REC_MAX+ of its last 10 (half-time scores known)."""
    side = SBH_NO.get(mid)
    if side is None or oid != "76":
        return ""
    if not lam:
        return "no goals model for the both-halves check"
    fav = o1 if side == "home" else o3
    if fav and fav + 1e-9 < FAV_PRICE:
        return f"strong favourite (1X2 {fav:.2f} under {FAV_PRICE:.2f}): both-halves risk"
    no = halves_prob(mid, "76", lam[0], lam[1])
    p = 1 - no if no is not None else 0.0
    if p > SBH_MAX + 1e-9:
        return f"goals model gives the {side} side a goal in both halves {p:.0%} (over {SBH_MAX:.0%})"
    team = getattr(form, side, None) if form else None
    gs = [g for g in (getattr(team, "games", None) or [])[:10] if g.ht_gf is not None]
    if len(gs) < 6:
        return f"too few half-time scores to check both halves ({len(gs)})"
    n = sum(1 for g in gs if g.ht_gf > 0 and g.gf - g.ht_gf > 0)
    if n >= SBH_REC_MAX:
        return f"the {side} side scored in both halves in {n}/{len(gs)} of its last games"
    return ""


def wide_league_problem(e, form) -> str:
    """League check of a cook leg from the widening step, the ladder's widened scope (safety.wide_problem's league
    part): another country's first division, or a cup game where both sides play in a first division (each team's
    home league from its own last-10 games). '' = passes."""
    if leagues.is_cup(e):
        if not form or not form.home or not form.away:
            return "cup game: missing team stats"
        for team, nm in ((form.home, e.home), (form.away, e.away)):
            if not leagues.top_flight_utid(safety.home_league(team)):
                return f"cup game: {nm} isn't a top-flight team"
        return ""
    if leagues.is_top(e) or leagues.is_first_division(e):
        return ""
    return "not a first division or a cup game between top-flight teams"


def away_score_problem(mid: str, oid: str, spec: str, form, home: str, away: str) -> str:
    """Away team to score (away Over x.5, home clean sheet No): the away side's scoring record in its AWAY games and
    the home side's clean-sheet rate at HOME must agree (user's rule 2026-12-15 after Tottenham Over 0.5 lost at
    Hull 2-0). Uses the venue split of each team's last 10 (about 5 games each; at least 3 needed)."""
    if not ((mid == "20" and oid == "12") or (mid == "31" and oid == "76")):
        return ""
    if not form or not form.home or not form.away:
        return "missing team stats"
    v = (line_of(CATALOGUE["20"], spec) or 0.5) if mid == "20" else 0.5
    aw = [g for g in form.away.games[:10] if g.venue == "A"]
    hh = [g for g in form.home.games[:10] if g.venue == "H"]
    if len(aw) < 3 or len(hh) < 3:
        return f"too few venue games to check the away scorer ({len(aw)} away / {len(hh)} home)"
    rate = sum(1 for g in aw if g.gf > v) / len(aw)
    cs = sum(1 for g in hh if g.ga == 0) / len(hh)
    if rate < 0.7:
        return f"{away} scored over {v:g} in only {sum(1 for g in aw if g.gf > v)}/{len(aw)} away games"
    if cs > 0.3:
        return f"{home} kept a clean sheet in {sum(1 for g in hh if g.ga == 0)}/{len(hh)} home games"
    return ""


def record_problem(mid: str, oid: str, spec: str, form, home: str, away: str) -> str:
    """Last-10 sanity check for goal-based markets ('' = passes). Moderate on purpose: the 75% bar, not the ladder's
    85% (safety.py)."""
    if not form or not form.home or not form.away:
        return "missing team stats"
    hg, ag = list(form.home.games[:10]), list(form.away.games[:10])
    if len(hg) < 6 or len(ag) < 6:
        return f"too few recent games in the stats feed ({len(hg)}/{len(ag)})"
    m = CATALOGUE.get(mid)
    v = line_of(m, spec) if m else None
    sh, sa = _strength(hg), _strength(ag)

    def team(side):
        return (hg, ag, home, away, sh, sa) if side == "home" else (ag, hg, away, home, sa, sh)

    if mid in ("19", "20") and oid == "12":
        t, o, tn, on, _, _ = team("home" if mid == "19" else "away")
        s10, c10 = _n(t, lambda g: g.gf > v), _n(o, lambda g: g.ga > v)
        if s10 < 7:
            return f"{tn} scored over {v:g} in only {s10}/{len(t)}"
        if c10 < 5:
            return f"{on} conceded over {v:g} in only {c10}/{len(o)}"
        return ""
    if mid == "18" and oid == "12":
        need = 8 if v < 1 else 7 if v < 2 else 6
        for g_, nm in ((hg, home), (ag, away)):
            a10 = _n(g_, lambda g: g.gf + g.ga > v)
            if a10 < need:
                return f"{nm} games over {v:g}: {a10}/{len(g_)} (need {need})"
        avg = (sum(g.gf + g.ga for g in hg) / len(hg) + sum(g.gf + g.ga for g in ag) / len(ag)) / 2
        if avg < v + 0.5:
            return f"average match goals {avg:.1f} too low for over {v:g}"
        return ""
    if mid in ("18", "19", "20") and oid == "13":        # only when the user asked for unders
        gl = (hg, ag) if mid == "18" else ((hg,) if mid == "19" else (ag,))
        for g_ in gl:
            key = (lambda g: g.gf + g.ga < v) if mid == "18" else (lambda g: g.gf < v)
            if _n(g_, key) < 6:
                return f"under {v:g} landed in only {_n(g_, key)}/{len(g_)}"
        return ""
    if mid == "29" and oid == "74":
        for g_, nm in ((hg, home), (ag, away)):
            b, sc = _n(g_, lambda g: g.gf > 0 and g.ga > 0), _n(g_, lambda g: g.gf > 0)
            if b < 6 or sc < 7:
                return f"{nm}: both scored in {b}/{len(g_)}, scored in {sc}/{len(g_)} (need 6 and 7)"
        return ""
    if mid == "29" and oid == "76":
        for g_, nm in ((hg, home), (ag, away)):
            nb = _n(g_, lambda g: not (g.gf > 0 and g.ga > 0))
            if nb < 6:
                return f"{nm}: not both scored in only {nb}/{len(g_)}"
        return ""
    if mid == "10":
        if oid == "10":
            d = max(_n(hg, lambda g: g.gf == g.ga), _n(ag, lambda g: g.gf == g.ga))
            return "" if d <= 3 else f"draw risk: up to {d}/10 draws"
        t, o, tn, on, st, so = team("home" if oid == "9" else "away")
        l10, l5 = _n(t, lambda g: g.gf < g.ga), _n(t, lambda g: g.gf < g.ga, 5)
        if l10 > 3 or l5 > 2:
            return f"{tn} lost {l10}/10 ({l5} of the last 5)"
        if st + 0.05 < so:
            return f"{tn} weaker on form than {on} ({st:.1f} v {so:.1f})"
        return ""
    if mid == "1":
        t, o, tn, on, st, so = team("home" if oid == "1" else "away")
        w10, l5 = _n(t, lambda g: g.gf > g.ga), _n(t, lambda g: g.gf < g.ga, 5)
        if w10 < 6 or l5 > 1 or st < so + 0.4:
            return f"{tn} won {w10}/10, lost {l5} of the last 5, form {st:.1f} v {so:.1f}"
        return ""
    if mid == "11":
        t, o, tn, on, st, so = team("home" if oid == "4" else "away")
        l10 = _n(t, lambda g: g.gf < g.ga)
        if l10 > 3 or st < so + 0.2:
            return f"{tn} lost {l10}/10, form {st:.1f} v {so:.1f}"
        return ""
    if mid == "16":
        side = "home" if oid == "1714" else "away"
        h = v if side == "home" else -v
        t, o, tn, on, st, so = team(side)
        if st < so:
            return f"handicap on the weaker side ({tn})"
        if h < 0:
            m10 = _n(t, lambda g: g.gf - g.ga > -h)
            return "" if m10 >= 6 else f"{tn} won by more than {-h:g} in only {m10}/10"
        big = _n(t, lambda g: g.ga - g.gf > h)
        return "" if big <= 2 else f"{tn} lost by more than {h:g} in {big}/10"
    if mid in ("31", "32"):              # clean sheet No = the other side scores
        scorer = "away" if mid == "31" else "home"
        t, o, tn, on, _, _ = team(scorer)
        s10, c10 = _n(t, lambda g: g.gf > 0), _n(o, lambda g: g.ga > 0)
        if s10 < 7 or c10 < 5:
            return f"{tn} scored in {s10}/10, {on} conceded in {c10}/10 (need 7 and 5)"
        return ""
    if mid in ("56", "57") and oid == "74":
        t, o, tn, on, _, _ = team("home" if mid == "56" else "away")
        s10 = _n(t, lambda g: g.gf > 1)
        return "" if s10 >= 5 else f"{tn} scored 2+ in only {s10}/10"
    return ""


# ------------------------------------------------------------------ engine
class Cooker:
    def __init__(self, bookmaker, sr):
        self.bm = bookmaker
        self.sr = sr
        self._season: dict[str, tuple[float, Season]] = {}
        self._forms: dict[str, tuple[float, object]] = {}
        self.last: dict = {}

    # ---- events -----------------------------------------------------------
    @staticmethod
    def _hours(end: datetime) -> int:
        need = (end - datetime.now(timezone.utc)).total_seconds() / 3600 + 1
        for h in (24, 48, 72, 120, 168, 240, 336):
            if need <= h:
                return h
        return 336

    async def window_events(self, req: CookRequest) -> list[Event]:
        """Events in the window WITH every cook market line (the list endpoint returns the requested markets, checked
        2026-12-14: one paged call instead of one 1-2 MB event page per match, which SportyBet rate-limits)."""
        hours = self._hours(req.end)
        cached = getattr(self.bm, "cached_events", None)
        evs = cached(hours, MARKET_IDS) if callable(cached) else None
        if evs is None and req.competitions and not req.name_filters:
            evs = []                            # one small call per competition instead of the whole list
            for ut in req.competitions:
                try:
                    evs += await self.bm.list_events(hours, market_ids=MARKET_IDS, tournament=f"sr:tournament:{ut}")
                except TypeError:
                    evs = None
                    break
        if evs is None:
            try:
                evs = await self.bm.list_events(hours, market_ids=MARKET_IDS)
            except TypeError:                   # adapters without market_ids (tests)
                evs = await self.bm.list_events(hours)
        soon = datetime.now(timezone.utc) + timedelta(minutes=5)
        start = max(req.start or soon, soon)
        return [e for e in evs if start < e.start <= req.end and not _EXCLUDE.search(f"{e.league_full} {e.home} {e.away}")]

    @staticmethod
    def comp_match(e: Event, req: CookRequest) -> bool:
        if not (req.competitions or req.name_filters):
            return True
        ut = model.utid_of(e.tournament_id)
        if ut and int(ut) in req.competitions:
            return True
        return any(w in e.league_full.lower() for w in req.name_filters)

    @staticmethod
    def team_filter(events: list[Event], words: list[str]) -> tuple[list[Event], list[str]]:
        """Keep matches whose team names contain any of the words that match some team in the window."""
        def norm(s):
            return re.sub(r"[^a-z0-9 ]", "", (s or "").lower())
        hits = [w for w in words if any(w in norm(e.home) or w in norm(e.away) for e in events)]
        if not hits:
            return events, []
        return [e for e in events if any(w in norm(e.home) or w in norm(e.away) for w in hits)], hits

    async def nearest_date(self, req: CookRequest) -> str:
        now = datetime.now(timezone.utc)
        comp_only = bool(req.competitions and not req.name_filters)
        cand: list = []
        # 14 days first; a competition on a winter / international break gets one longer look (one paged call per
        # competition, tournament-filtered, so it stays cheap on the rate limit)
        for hours in ((336, NEAREST_LONG_HOURS) if comp_only else (336,)):
            try:
                if comp_only:
                    evs = []
                    for ut in req.competitions:
                        evs += await self.bm.list_events(hours, market_ids="1", tournament=f"sr:tournament:{ut}")
                else:
                    evs = await self.bm.list_events(hours)
            except Exception:
                break
            cand = [e for e in evs if e.start > now and self.comp_match(e, req)]
            if cand:
                break
        if not cand:
            return ""
        ref = req.start or now
        e = min(cand, key=lambda x: abs((x.start - ref).total_seconds()))
        return e.start.astimezone(TZ).strftime("%a %d %b")

    @staticmethod
    def tier(e: Event, named: bool) -> str:
        """top | wide | out."""
        if named:
            return "top"
        if leagues.is_top(e):
            ut = model.utid_of(e.tournament_id)
            row = leagues.TOP_LEAGUES.get(int(ut)) if ut else None
            if row and row[2] == "cup":
                return "wide"
            return "top"
        return "wide"

    # ---- stats ------------------------------------------------------------
    async def form(self, e: Event):
        hit = self._forms.get(e.event_id)
        if hit and time.time() - hit[0] < 3600:
            return hit[1]
        try:
            f = await self.sr.match_form(e.home_id, e.away_id, e.home, e.away)
        except Exception as exc:
            log.info("form %s failed: %s", e.name, exc.__class__.__name__)
            f = None
        self._forms[e.event_id] = (time.time(), f)
        if len(self._forms) > 400:
            for k in list(self._forms)[:200]:
                self._forms.pop(k, None)
        return f

    async def _domestic_season(self, uid: str) -> str | None:
        data = await self.sr._get(f"stats_team_lastx/{uid}/10")
        if not data:
            return None
        cnt = Counter()
        for m in data.get("matches") or []:
            ut, sid = m.get("_utid"), m.get("_seasonid")
            if not sid or (ut and int(ut) in NON_DOMESTIC):
                continue
            cnt[str(sid)] += 1
        return cnt.most_common(1)[0][0] if cnt else None

    async def season(self, sid: str) -> Season | None:
        hit = self._season.get(sid)
        if hit and time.time() - hit[0] < 6 * 3600:
            return hit[1]
        data = await self.sr._get(f"stats_season_uniqueteamstats/{sid}", ttl=6 * 3600)
        teams = ((data or {}).get("stats") or {}).get("uniqueteams") or {}
        if not teams:
            return None
        s = Season()

        def tot(row, k):
            try:
                return float((row.get(k) or {}).get("total") or 0)
            except (TypeError, ValueError):
                return 0.0
        G = P = R = Y = C = 0.0
        for uid, row in teams.items():
            if not isinstance(row, dict) or not row.get("matches"):
                continue
            g = tot(row, "matches")
            r = {"games": int(g), "pens": tot(row, "penalty_success_count") + tot(row, "penalty_fail_count"),
                 "reds": tot(row, "red_cards") + tot(row, "yellowred_cards"), "yellows": tot(row, "yellow_cards"),
                 "corners": tot(row, "corner_kicks")}
            s.rows[str(uid)] = r
            G += g
            P, R, Y, C = P + r["pens"], R + r["reds"], Y + r["yellows"], C + r["corners"]
        if G >= 20:
            s.means = {"pen": P / G, "red": R / G, "book": (Y + 2 * R) / G, "corner": C / G}
        self._season[sid] = (time.time(), s)
        return s

    async def season_rows(self, e: Event) -> tuple[dict | None, dict | None, dict]:
        hu, au = uid_of(e.home_id), uid_of(e.away_id)
        if not hu or not au:
            return None, None, {}
        sh, sa = await asyncio.gather(self._domestic_season(hu), self._domestic_season(au))
        out_h = out_a = None
        means = {}
        if sh:
            s = await self.season(sh)
            if s:
                out_h, means = s.rows.get(hu), s.means
        if sa:
            s2 = await self.season(sa) if sa != sh else (self._season.get(sa) or (0, None))[1]
            if s2:
                out_a = s2.rows.get(au)
                if not means:
                    means = s2.means
        return out_h, out_a, means

    # ---- legs -------------------------------------------------------------
    def evaluate(self, e: Event, markets: list[dict], form, lam, rows, req: CookRequest, wide: bool,
                 min_p: float) -> list[CLeg]:
        """Every catalogue outcome of one match with its probabilities and pass / fail reason."""
        out: list[CLeg] = []
        lo_o, hi_o = LEG_ODDS[req.mode]
        sel = req.markets
        rh, ra, means = rows
        p1 = p3 = o1 = o3 = None
        for m in markets:
            if m["id"] == "1" and not m["specifier"]:
                o = {x["id"]: x for x in m["outcomes"]}
                p1 = (o.get("1") or {}).get("prob")
                p3 = (o.get("3") or {}).get("prob")
                o1 = (o.get("1") or {}).get("odds") or None
                o3 = (o.get("3") or {}).get("odds") or None
        for m in markets:
            md = CATALOGUE.get(m["id"])
            if md is None or not usable_spec(md, m["specifier"]):
                continue
            outs = [o for o in m["outcomes"] if o.get("odds") and o.get("active")]
            if not outs:
                continue
            inv = sum(1 / o["odds"] for o in outs if o["odds"] > 1)
            overlap = m["id"] == "10"
            for o in outs:
                oid = o["id"]
                if oid not in md.outcomes:
                    continue
                if sel and not any(s[0] == md.mid and (not s[1] or s[1] == oid) and
                                   (not s[2] or abs((line_of(md, m["specifier"]) or -1) - float(s[2])) < 1e-6)
                                   for s in sel):
                    continue
                if oid in md.goal_under and not req.allow_unders:
                    continue
                odds = float(o["odds"])
                if not (lo_o <= odds <= hi_o):
                    continue
                pm = o.get("prob")
                if not pm or not 0.01 < pm < 0.995:
                    pm = (1 / odds) / (inv / (2 if overlap else 1)) if inv else None
                if pm is None:
                    continue
                ps, basis = None, ""
                if md.model in ("grid", "halves", "run3", "lead3"):
                    if lam:
                        ps = grid_prob(md.mid, oid, m["specifier"], lam[0], lam[1], model.rho())
                        basis = f"xG {lam[0]:.2f}-{lam[1]:.2f} from last 10"
                else:
                    ps, basis = count_prob(md.mid, oid, m["specifier"], rh, ra, means)
                if md.group == STANDARD and md.mid in STD_KIND:
                    est = model.estimate(pm, ps, STD_KIND[md.mid])[1] if ps is not None else pm
                else:
                    est = 0.6 * pm + 0.4 * ps if ps is not None else pm
                leg = CLeg(e, md.mid, m["specifier"], oid, odds, pm, ps, est, md.group, md.name,
                           pick_label(md, oid, m["specifier"], e.home, e.away, o.get("desc", "")), basis, wide)
                leg.reason = self.problem(leg, form, min_p, p1, p3, lam=lam, o1=o1, o3=o3)
                out.append(leg)
        return out

    def problem(self, l: CLeg, form, min_p: float, p1=None, p3=None, lam=None, o1=None, o3=None) -> str:
        if l.wide:
            wp = wide_league_problem(l.event, form)
            if wp:
                return "widened: " + wp
        if l.p_stats is None:
            return "no stats to cross-check" if CATALOGUE[l.market_id].model in ("grid", "halves", "run3", "lead3") \
                else (l.basis or "no season team stats")
        if l.est + 1e-9 < min_p:
            return f"estimate below {min_p:.0%}"
        if l.p_market + 1e-9 < min_p - MKT_TOL:
            return f"market below {min_p - MKT_TOL:.0%}"
        if l.p_stats + 1e-9 < min_p - STATS_TOL:
            return "stats model disagrees"
        if l.market_id == "16" and p1 and p3:
            stronger = "1714" if p1 >= p3 else "1715"
            if l.outcome_id != stronger:
                return "handicap on the weaker side"
        bp = (blowout_problem(l.market_id, l.outcome_id, lam, o1, o3)
              or run3_problem(l.market_id, l.outcome_id, lam, o1, o3)
              or wbh_problem(l.market_id, l.outcome_id, lam, o1, o3)
              or sbh_problem(l.market_id, l.outcome_id, lam, o1, o3, form))
        if bp:
            return bp
        ap = away_score_problem(l.market_id, l.outcome_id, l.specifier, form, l.event.home, l.event.away)
        if ap:
            return "away scorer: " + ap
        if ap == "" and ((l.market_id == "20" and l.outcome_id == "12") or (l.market_id == "31" and l.outcome_id == "76")) \
                and l.p_stats + 1e-9 < min_p:
            return "away scorer: stats model below the bar"
        if CATALOGUE[l.market_id].model in ("grid", "halves"):
            rp = record_problem(l.market_id, l.outcome_id, l.specifier, form, l.event.home, l.event.away)
            if rp:
                return "last-10 record: " + rp
        ut = model.utid_of(l.event.tournament_id)
        row = leagues.TOP_LEAGUES.get(int(ut)) if ut else None
        if row and row[2] == "national":
            side = "home" if l.outcome_id in ("1", "9", "4", "1714") else "away" if l.outcome_id in ("3", "11", "5", "1715") else None
            lp = safety.league_problem({"home": l.event.home, "away": l.event.away, "tournament_id": l.event.tournament_id,
                                        "category_id": l.event.category_id, "market_id": l.market_id, "side": side})
            if lp:
                return lp
        return ""

    @staticmethod
    def listed_markets(e: Event) -> list[dict]:
        out = []
        for (mid, spec), outs in (e.markets or {}).items():
            if mid not in CATALOGUE:
                continue
            out.append({"id": mid, "specifier": spec, "desc": "", "group": "", "source": "",
                        "outcomes": [{"id": o.id, "desc": o.desc, "odds": o.odds, "active": o.active, "prob": o.prob}
                                     for o in outs.values()]})
        return out

    async def analyse(self, e: Event, req: CookRequest, wide: bool, min_p: float) -> tuple[list[CLeg], str]:
        mk = self.listed_markets(e)
        if len({m["id"] for m in mk}) < 4:      # the list had (almost) nothing: read the event page
            mk = await self.bm.event_markets(e.event_id, CATALOGUE, cache=False)
        if mk is None:
            return [], "SportyBet didn't answer"
        if not mk:
            return [], "no open markets"
        form, rows = await asyncio.gather(self.form(e), self.season_rows(e))
        lam = None
        if form and form.home and form.away and len(form.home.games) >= 6 and len(form.away.games) >= 6:
            lam = model.stats_lambdas_v2(form.home.games, form.away.games, model.utid_of(e.tournament_id))
        return self.evaluate(e, mk, form, lam, rows, req, wide, min_p), ""

    # ---- selection ----------------------------------------------------------
    @staticmethod
    def fill(by_match: dict[str, list[CLeg]], order: list[str], lo: float | None, hi: float | None, max_legs: int,
             allow=lambda l: True) -> list[CLeg]:
        """Walk the matches in rank order; in each take the highest-estimate qualifying leg that keeps the total under
        hi. When the slots / matches left are scarce for the target, take that match's leg whose odds keep the target
        reachable (still a qualifying leg; never a weaker one), so a long ticket isn't filled with 1.10s it can't use."""
        chosen: list[CLeg] = []
        prod = 1.0
        usable = [eid for eid in order if any(allow(l) for l in by_match.get(eid, []))]
        for k, eid in enumerate(usable):
            if len(chosen) >= max_legs:
                break
            legs = [l for l in by_match.get(eid, []) if allow(l)]
            if hi is not None:
                legs = [l for l in legs if prod * l.odds <= hi * (1 + 1e-9)]
            if not legs:
                continue
            l = legs[0]
            if lo is not None:
                slots = min(max_legs - len(chosen), len(usable) - k)
                need = (lo / prod) ** (1 / slots) if slots > 0 and prod < lo else 1.0
                if l.odds + 1e-9 < need:
                    up = [x for x in legs if x.odds + 1e-9 >= need]
                    l = up[0] if up else max(legs, key=lambda x: (x.odds, x.est))
            chosen.append(l)
            prod *= l.odds
            if lo is not None and prod + 1e-9 >= lo:
                break
        return chosen

    def select(self, passed: list[CLeg], req: CookRequest, exclude: set, used_events: set) -> tuple[list[CLeg], str]:
        mode = req.mode
        by: dict[str, list[CLeg]] = {}
        for l in passed:
            if sel_key(l) in exclude:
                continue
            if mode == "normal" and l.group != STANDARD:
                continue
            by.setdefault(l.event_id, []).append(l)
        for eid in by:
            by[eid].sort(key=lambda l: (-l.est, l.odds))
        order = sorted(by, key=lambda eid: (eid in used_events, by[eid][0].wide, -by[eid][0].est,
                                            by[eid][0].event.start))
        max_legs = min(MAX_LEGS[mode], SB_MAX)
        if not req.has_target:
            return [by[eid][0] for eid in order][:max_legs], ""
        lo, hi = req.lo, req.hi
        if mode == "fancy":
            fancy_first = {eid: sorted(ls, key=lambda l: (l.group != FANCY, -l.est)) for eid, ls in by.items()}
            fo = sorted([e for e in order if any(l.group == FANCY for l in by[e])],
                        key=lambda eid: (eid in used_events, by[eid][0].wide,
                                         -max(l.est for l in by[eid] if l.group == FANCY)))
            legs = self.fill(fancy_first, fo, lo, hi, max_legs, allow=lambda l: l.group == FANCY)
            if _prod(legs) + 1e-9 < lo:
                rest = [e for e in order if e not in {l.event_id for l in legs}]
                cap = max(1, int(round((len(legs) + 4) * STANDARD_SHARE)))
                extra: list[CLeg] = []
                p = _prod(legs)
                for eid in rest:
                    if len(extra) >= cap or len(legs) + len(extra) >= max_legs or p + 1e-9 >= lo:
                        break
                    cand = [l for l in by[eid] if p * l.odds <= hi * (1 + 1e-9)]
                    if cand:
                        extra.append(cand[0])
                        p *= cand[0].odds
                legs += extra
            return legs, ""
        return self.fill(by, order, lo, hi, max_legs), ""

    # ---- main -------------------------------------------------------------
    async def cook(self, req: CookRequest, exclude: set | None = None, used_events: set | None = None,
                   progress=None, min_p: float | None = None, avoid_events: set | None = None) -> dict:
        """avoid_events: matches already in another live (pending) cook slip. They are left out so one match can't sink
        several slips (user's rule 2026-12-15), unless the user named the teams / competition or asked to reuse games."""
        t0 = time.time()
        exclude, used_events = set(exclude or ()), set(used_events or ())
        min_p = MIN_P if min_p is None else min_p

        async def step(pct: int, stage: str):
            if progress:
                try:
                    await progress(pct, stage)
                except Exception:
                    pass

        await step(5, "reading SportyBet")
        try:
            events = await self.window_events(req)
        except Exception as exc:
            log.warning("cook events failed: %s", exc)
            return {"ok": False, "error": "SportyBet didn't answer just now. Try again in a minute.",
                    "request": req.to_json()}
        in_window = len(events)
        named = bool(req.competitions or req.name_filters)
        if named:
            events = [e for e in events if self.comp_match(e, req)]
            if not events:
                near = await self.nearest_date(req)
                comp = ", ".join(req.competition_names) or "That competition"
                msg = f"{comp} has no games {win_phrase(req.window_label)}."
                if near:
                    msg += f" Nearest date it plays: {near}."
                else:
                    msg += f" SportyBet lists no games for it in the next {NEAREST_LONG_HOURS // 24} days."
                return {"ok": False, "error": msg, "request": req.to_json(), "nearest": near}
        team_hits: list[str] = []
        if req.team_words:
            events, team_hits = self.team_filter(events, req.team_words)
        avoided = 0
        if avoid_events and not named and not team_hits and not REUSE.search(req.text or ""):
            keep = [e for e in events if e.event_id not in avoid_events]
            avoided = len(events) - len(keep)
            events = keep
        if not events:
            return {"ok": False, "error": f"No matches on SportyBet {win_phrase(req.window_label)}"
                    + (" that aren't already in another live cook slip." if avoided else "."),
                    "request": req.to_json()}
        top = [e for e in events if self.tier(e, named or bool(team_hits)) == "top"]
        # widening uses the ladder's widened scope (leagues.wide_candidate: other first divisions + cups, whose two
        # sides are checked against their own leagues in wide_league_problem); first divisions before cups
        leagues.register_events(events)
        wide = [e for e in events if e not in top and leagues.wide_candidate(e)]
        top.sort(key=lambda e: e.start)
        wide.sort(key=lambda e: (0 if leagues.is_first_division(e) else 1, -e.market_count, e.start))
        top = top[:MAX_TOP_EVENTS]

        allr: list[CLeg] = []
        failed = Counter()
        checked = 0

        async def run(batch: list[Event], is_wide: bool, p0: int, p1: int, stage: str):
            nonlocal checked
            n = len(batch)
            done = 0
            sem = asyncio.Semaphore(8)

            async def one(e):
                nonlocal done, checked
                async with sem:
                    try:
                        legs, err = await self.analyse(e, req, is_wide, min_p)
                    except Exception as exc:
                        log.warning("cook analyse %s failed: %s", e.name, exc, exc_info=True)
                        legs, err = [], "analysis failed"
                    if err:
                        failed[err] += 1
                    else:
                        checked += 1
                    allr.extend(legs)
                    done += 1
                    if n and (done % 4 == 0 or done == n):
                        await step(p0 + int((p1 - p0) * done / n), stage)
            await asyncio.gather(*(one(e) for e in batch))

        await step(10, f"checking stats, {len(top)} matches")
        await run(top, False, 10, 70, "checking stats")
        passed = [l for l in allr if not l.reason]
        legs, _ = self.select(passed, req, exclude, used_events)
        need_wide = (not named and not team_hits and req.mode != "market" and req.has_target
                     and _prod(legs) + 1e-9 < req.lo and wide)
        if need_wide:
            await step(72, f"widening, {min(len(wide), MAX_WIDE_EVENTS)} more matches")
            await run(wide[:MAX_WIDE_EVENTS], True, 72, 90, "widening")
            passed = [l for l in allr if not l.reason]
            legs, _ = self.select(passed, req, exclude, used_events)
        await step(92, "picking legs")
        legs.sort(key=lambda l: l.event.start)
        total = _prod(legs) if legs else 0.0
        est = math.prod(l.est for l in legs) if legs else 0.0
        notes: list[str] = []
        reached = (not req.has_target) or (legs and req.lo - 1e-9 <= total <= req.hi + 1e-9)
        if req.has_target and legs and total + 1e-9 < req.lo:
            notes.append(f"Target not reached: only {len(legs)} qualifying leg{'s' if len(legs) != 1 else ''} "
                         f"{win_phrase(req.window_label)}, total {total:.2f}. Nothing weaker was added.")
        wide_n = sum(1 for l in legs if l.wide)
        if wide_n:
            notes.append(f"{wide_n} leg{'s' if wide_n > 1 else ''} from wider leagues (top leagues ran short).")
        if avoided:
            notes.append(f"{avoided} match{'es' if avoided != 1 else ''} left out: already in another live cook slip "
                         "(say 'reuse games' to allow).")
        if req.team_words and not team_hits:
            notes.append("No team in the window matched: " + ", ".join(req.team_words) + " (ignored).")
        if failed.get("SportyBet didn't answer"):
            n_sk = failed["SportyBet didn't answer"]
            notes.append(f"{n_sk} matches skipped: SportyBet didn't answer (busy / rate limit).")
        fancy_n = sum(1 for l in legs if l.group == FANCY)
        if req.mode == "fancy" and legs:
            notes.append(f"Fancy legs: {fancy_n} of {len(legs)}.")
        # rejected (market mode: matches with the market but no passing leg, by the best candidate's reason)
        rejected = Counter()
        by_ev: dict[str, list[CLeg]] = {}
        for l in allr:
            if req.mode == "normal" and l.group != STANDARD:
                continue
            by_ev.setdefault(l.event_id, []).append(l)
        chosen_ev = {l.event_id for l in legs}
        for eid, ls in by_ev.items():
            if eid in chosen_ev or any(not l.reason for l in ls):
                continue
            best = max(ls, key=lambda l: l.est)
            rejected[re.sub(r" \(.*$", "", best.reason.split(":")[0])] += 1
        for k, v in failed.items():
            rejected[k] += v
        qualifying = len({l.event_id for l in passed})
        res = {"ok": bool(legs), "request": req.to_json(), "label": req.label(), "mode": req.mode,
               "rules": describe(req) + f" · every leg est >= {min_p:.0%} with stats agreeing",
               "legs": [l.to_json() for l in legs], "total_odds": round(total, 2), "est_prob": round(est, 6),
               "target": [req.lo, req.hi] if req.has_target else None, "reached": bool(reached),
               "first_kickoff": legs[0].event.start.astimezone(TZ).strftime("%a %d %b %H:%M") if legs else "",
               "last_kickoff": legs[-1].event.start.astimezone(TZ).strftime("%a %d %b %H:%M") if legs else "",
               "notes": notes, "fancy_legs": fancy_n, "wide_legs": wide_n, "rejected": dict(rejected.most_common(8)),
               "matches_in_window": in_window, "matches_considered": len(events), "matches_checked": checked,
               "qualifying_matches": qualifying, "avoided_matches": avoided, "seconds": round(time.time() - t0, 1), "code": "", "booked": False}
        if not legs:
            res["error"] = (f"No leg passed the bar {win_phrase(req.window_label)}" + (
                " for " + ", ".join(req.market_names) if req.market_names else "") + ".")
        self.last = {k: v for k, v in res.items() if k != "legs"}
        await step(95, "booking")
        return res

    async def book(self, res: dict) -> dict:
        legs = res.get("legs") or []
        if not legs:
            return res
        try:
            code = await self.bm.book([Selection(l["event_id"], l["market_id"], l["specifier"], l["outcome_id"])
                                       for l in legs[:SB_MAX]])
        except BookingError as exc:
            res["book_error"] = str(exc)
            return res
        res["code"], res["booked"] = code, True
        return res


def _prod(legs) -> float:
    return math.prod(l.odds for l in legs) if legs else 1.0
