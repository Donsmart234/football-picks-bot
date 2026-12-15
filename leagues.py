"""Top-leagues allowlist, matched by Sportradar ids (never by names).

SportyBet's `sr:tournament:<id>` is Sportradar's *unique tournament* id and `sr:category:<id>` its real-category id
(checked 2026-11-01 against SportyBet's event list and the Sportradar feed `gismo/uniquetournament_info/<id>`, which
returned exactly the names below). Women's, youth, reserve and friendly competitions have their own ids (e.g. Serie A
Women 20808, FA Cup Women 27725, U19 National 26276, Int. Friendly Games 851), so they're excluded by construction;
a team-name guard also drops "U19 / Women / II / Reserves" sides that sometimes appear inside a senior cup.

Used by default by every scan (all tiers, /scan, Mini App Scanner, AI scans) and by rollover. A user can widen it by
naming leagues / countries / teams (constraints layer) or asking for all leagues. The analyzer rates any league but
flags legs outside this list. Extra ids can be added without a deploy-time code change: TOP_LEAGUES_EXTRA="384,357".
"""
from __future__ import annotations

import os
import re

# utid -> (category id, name, kind)
TOP_LEAGUES: dict[int, tuple[int, str, str]] = {
    # England
    17: (1, "Premier League", "league"), 18: (1, "Championship", "league"),
    19: (1, "FA Cup", "cup"), 21: (1, "EFL Cup", "cup"),
    # Spain
    8: (32, "LaLiga", "league"), 329: (32, "Copa del Rey", "cup"),
    # Italy
    23: (31, "Serie A", "league"), 328: (31, "Coppa Italia", "cup"),
    # Germany
    35: (30, "Bundesliga", "league"), 217: (30, "DFB Pokal", "cup"),
    # France
    34: (7, "Ligue 1", "league"), 335: (7, "Coupe de France", "cup"),
    # UEFA club competitions
    7: (393, "UEFA Champions League", "uefa"), 679: (393, "UEFA Europa League", "uefa"),
    34480: (393, "UEFA Conference League", "uefa"),
    # Netherlands
    37: (35, "Eredivisie", "league"), 330: (35, "KNVB beker", "cup"),
    # Portugal
    238: (44, "Liga Portugal (Primeira Liga)", "league"), 336: (44, "Taca de Portugal", "cup"),
    327: (44, "Taca da Liga", "cup"),
    # Scotland
    36: (22, "Premiership", "league"), 347: (22, "Scottish Cup", "cup"), 332: (22, "League Cup", "cup"),
    # Turkiye
    52: (46, "Super Lig", "league"), 96: (46, "Turkiye Kupasi", "cup"),
    # Belgium
    38: (33, "Pro League", "league"), 326: (33, "Beker van Belgie", "cup"),
    # Americas
    242: (26, "MLS", "league"), 325: (13, "Brasileiro Serie A", "league"), 373: (13, "Copa do Brasil", "cup"),
    155: (48, "Primera LPF (Liga Profesional)", "league"),
    # National teams (category 4 = International)
    16: (4, "FIFA World Cup", "national"), 11: (4, "World Cup Qualification, UEFA", "national"),
    295: (4, "World Cup Qualification, CONMEBOL", "national"), 13: (4, "World Cup Qualification, CAF", "national"),
    308: (4, "World Cup Qualification, AFC", "national"), 14: (4, "World Cup Qualification, CONCACAF", "national"),
    20434: (4, "World Cup Qualification, Inter-Confederation Playoffs", "national"),
    1: (4, "UEFA Euro", "national"), 27: (4, "UEFA Euro Qualification", "national"),
    23755: (4, "UEFA Nations League", "national"), 270: (4, "Africa Cup of Nations", "national"),
    1848: (4, "Africa Cup of Nations Qualification", "national"), 133: (4, "Copa America", "national"),
    140: (4, "CONCACAF Gold Cup", "national"), 246: (4, "AFC Asian Cup", "national"),
    28: (4, "AFC Asian Cup Qualification", "national"), 27420: (4, "CONCACAF Nations League", "national"),
    36497: (4, "Finalissima", "national"),
}


def _extra() -> set[int]:
    out = set()
    for x in re.split(r"[,\s]+", os.environ.get("TOP_LEAGUES_EXTRA", "")):
        if x.isdigit():
            out.add(int(x))
    return out


EXTRA = _extra()
_SIDE_GUARD = re.compile(r"(\bu-?(1[5-9]|2[0-3])\b|\bwomen\b|\bwomens\b|\bfemenin|\bfeminin|\bladies\b|\breserves?\b|"
                         r"\byouth\b|\bacademy\b|\bii\b|\bb team\b|\bsrl\b|\bsimulated\b)", re.I)


def _id(x) -> int | None:
    s = str(x or "").rsplit(":", 1)[-1]
    return int(s) if s.isdigit() else None


def is_top_ids(tournament_id, category_id=None, home: str = "", away: str = "") -> bool:
    """True when the unique tournament id is on the allowlist (and the category id matches when known)."""
    ut = _id(tournament_id)
    if ut is None:
        return False
    if ut in EXTRA:
        ok = True
    else:
        row = TOP_LEAGUES.get(ut)
        if not row:
            return False
        cat = _id(category_id)
        ok = cat is None or cat == row[0]
    if ok and (home or away) and _SIDE_GUARD.search(f"{home} {away}"):
        return False
    return ok


def is_top(x) -> bool:
    """Event, scanner Leg or leg dict."""
    get = (lambda k: x.get(k)) if isinstance(x, dict) else (lambda k: getattr(x, k, None))
    tid = get("tournament_id") or get("utid")
    return is_top_ids(tid, get("category_id"), get("home") or "", get("away") or "")


def describe() -> str:
    groups: dict[str, list[str]] = {}
    for ut, (_, name, kind) in TOP_LEAGUES.items():
        groups.setdefault(kind, []).append(name)
    return "; ".join(f"{k}: {', '.join(v)}" for k, v in groups.items())


# ---------------------------------------------------------------- rollover widening (user's rule, 2026-12-15)
# Rollover / ladder uses the top leagues by default and widens only when it must to reach the day's target, and the
# widened legs are tagged. The widened scope (ladder step (c), scanner.ladder_slip):
#   - other countries' FIRST divisions (by Sportradar id below, or by the competition's name for a country that has
#     no league on the top list), and
#   - cup games (domestic or continental club cups, incl. the top-list cups) where BOTH sides play in a first
#     division, read from each team's last-10 games in the stats feed (safety.wide_problem).
# Second tiers, women / youth / reserve sides, friendlies and lower leagues stay out.
FIRST_DIVISIONS: dict[int, str] = {
    39: "Denmark Superliga", 40: "Sweden Allsvenskan", 20: "Norway Eliteserien", 41: "Finland Veikkausliiga",
    45: "Austria Bundesliga", 215: "Switzerland Super League", 185: "Greece Super League",
    202: "Poland Ekstraklasa", 172: "Czechia 1. Liga", 170: "Croatia HNL", 210: "Serbia SuperLiga",
    152: "Romania Liga I", 203: "Russia Premier League", 218: "Ukraine Premier League", 187: "Hungary NB I",
    247: "Bulgaria First League", 266: "Israel Premier League", 192: "Ireland Premier Division",
    196: "Japan J1 League", 410: "Korea K League 1", 649: "China Super League", 955: "Saudi Pro League",
    136: "Australia A-League", 808: "Egypt Premier League",
}
# second tiers that sit on the top list (they're "top leagues" for the default scope but not top-flight teams)
SECOND_TIER_TOP = {18}
TOP_COUNTRY_CATS = {row[0] for row in TOP_LEAGUES.values() if row[2] in ("league", "cup")}
FIRST_TIER_SEEN: set[int] = set()      # first-division ids met in SportyBet's list (by name), for the cup check
CUP_SEEN: set[int] = set()             # cup ids met in SportyBet's list (not a team's home league)

_FIRST_NAME = re.compile(
    r"(premier league|premiership|super ?lig|super league|superliga|primera division|primera a\b|\bliga ?1\b|"
    r"ligue 1|serie a\b|^1\. ?liga|first league|first division|1st division|prva ?liga|ekstraklasa|allsvenskan|"
    r"eliteserien|veikkausliiga|eredivisie|^bundesliga|pro league|j1 league|j\.? ?league\b|k ?league 1|a-league|"
    r"liga mx|liga profesional|primeira liga|liga portugal|\bnb i\b|\bhnl\b|\bliga i\b|botola|"
    r"ligue professionnelle 1|persian gulf|stars league|\bnpfl\b|premier division|division profesional|ligapro|"
    r"liga betplay|meistriliiga|virsliga|\ba lyga\b|erovnuli|urvalsdeild|national division|division 1\b)", re.I)
_NOT_FIRST = re.compile(
    r"(\b(ii|b|2|3|second|segunda|2nd|3rd|reserves?|women|womens|youth|amateur|regional|state|provincial|county|"
    r"northern|southern|isthmian|npl|u-?\d\d|play-?offs? qual\w*|qualification|friendl\w*|cup|copa|championship|"
    r"league one|league two|national league|serie b|serie c|liga 2|ligue 2|division 2|primera b|primera nacional|"
    r"federacion|play-?out)\b|(^|\s)[2-9]\.)", re.I)
_CUP_NAME = re.compile(r"(\bcup\b|\bcopa\b|coupe|pokal|coppa|\btaca\b|taça|beker|\bkupa|kupasi|kupası|puchar|"
                       r"\bcupa\b|bikar|pokalen|\bcup$|libertadores|sudamericana|champions league|"
                       r"confederation cup|super cup|supercup|supercopa)", re.I)
_NOT_CUP = re.compile(r"(friendl|club friendly|women|womens|u-?\d\d|youth|reserve|amateur|regional|qualif)", re.I)


def _cat_league(x) -> tuple[str, str, int | None, int | None]:
    get = (lambda k: x.get(k)) if isinstance(x, dict) else (lambda k: getattr(x, k, None))
    league = str(get("league") or "")
    cat = str(get("category") or "")
    if not cat and " · " in league:                       # a scanner Leg carries "Category · League"
        cat, league = league.split(" · ", 1)
    return cat, league, _id(get("tournament_id") or get("utid")), _id(get("category_id"))


def _sides(x) -> str:
    get = (lambda k: x.get(k)) if isinstance(x, dict) else (lambda k: getattr(x, k, None))
    return f"{get('home') or ''} {get('away') or ''}"


def is_cup(x) -> bool:
    """A cup competition: a cup on the top list, or a club cup by name (not friendlies / women / youth)."""
    cat, league, ut, _ = _cat_league(x)
    row = TOP_LEAGUES.get(ut) if ut is not None else None
    if row:
        return row[2] in ("cup", "uefa")
    if ut in FIRST_DIVISIONS or (cat or "").lower().startswith("international") and "club" not in cat.lower():
        return False
    return bool(_CUP_NAME.search(league)) and not _NOT_CUP.search(f"{cat} {league}")


def is_first_division(x) -> bool:
    """A country's top division (not a cup): a top-list league other than a second tier, an id on FIRST_DIVISIONS,
    or, for a country with no league on the top list, a first-division name."""
    if _SIDE_GUARD.search(_sides(x)):
        return False
    cat, league, ut, cid = _cat_league(x)
    if ut is None:
        return False
    row = TOP_LEAGUES.get(ut)
    if row:
        return row[2] == "league" and ut not in SECOND_TIER_TOP
    if ut in FIRST_DIVISIONS:
        return True
    if cid in TOP_COUNTRY_CATS or cid in (4, 393) or cat.lower().startswith("international"):
        return False
    return bool(_FIRST_NAME.search(league)) and not _NOT_FIRST.search(league) and not is_cup(x)


def wide_candidate(x) -> bool:
    """A match the widened rollover step may look at: top list, another first division, or a cup (whose two sides
    are checked against their own leagues later)."""
    if _SIDE_GUARD.search(_sides(x)):
        return False
    if is_top(x):
        return True
    return is_first_division(x) or is_cup(x)


def register_events(events) -> None:
    """Remember which competition ids in SportyBet's list are first divisions / cups (by name), so a cup team's
    home league can be recognised from the stats feed's ids."""
    for e in events or []:
        _, _, ut, _ = _cat_league(e)
        if ut is None:
            continue
        if is_cup(e):
            CUP_SEEN.add(ut)
        elif is_first_division(e):
            FIRST_TIER_SEEN.add(ut)


def top_flight_utid(ut) -> bool:
    """The competition id is a first division (a top-list league other than a second tier, FIRST_DIVISIONS, or a
    first division seen by name in SportyBet's list)."""
    ut = _id(ut)
    if ut is None:
        return False
    row = TOP_LEAGUES.get(ut)
    if row:
        return row[2] == "league" and ut not in SECOND_TIER_TOP
    return ut in FIRST_DIVISIONS or ut in FIRST_TIER_SEEN


def not_home_league(ut) -> bool:
    """Ids that are never a team's home league: cups, UEFA, national-team competitions."""
    ut = _id(ut)
    if ut is None:
        return True
    row = TOP_LEAGUES.get(ut)
    return bool(row and row[2] in ("cup", "uefa", "national")) or ut in CUP_SEEN
