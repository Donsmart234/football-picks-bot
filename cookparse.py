"""Turn a cook command or a chat phrase into a CookRequest (pure, no I/O).

Examples it understands:
  /cook fancy                       fancy, 20-50, next 48 h
  /cook mega 700 odds weekend       mega, 630-770, Saturday + Sunday
  cook fancy                        (chat, same as the command)
  cook me cards and no penalty 30 odds    fancy markets only (cards, penalty), 27-33
  give me sharp 5 odds today        normal, 4.5-5.5, rest of today
  give me 10 odds today / cook 3 odds weekend
  give me GG selection for 20th Dec UCL   market mode: GG only, 20 Dec, Champions League, every passing match
  /cook normal 5 epl arsenal        normal, Premier League, Arsenal's match only

Window: default next 48 h; today / tonight / tomorrow / weekend / week / an absolute date (20th Dec, Dec 20, 20/12)
/ a weekday (Saturday). Competitions (UCL, EPL, LaLiga, ...) are hard filters by Sportradar id. Words that are not a
mode, market, odds, window or competition are kept as possible team names; the engine keeps only the ones that match a
team playing in the window.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import config
from fancy_markets import CATALOGUE, FANCY, market_filter_from_text

TZ = ZoneInfo(config.LOCAL_TZ)

MODES = ("normal", "fancy", "mega", "market")
DEFAULT_TARGET = {"normal": (4.5, 5.5), "fancy": (20.0, 50.0), "mega": (500.0, 1000.0)}
BAND = 0.10                     # a single number = +/- 10%
MAX_HOURS = 240                 # 10 days ahead at most

# Competition words -> Sportradar unique tournament ids (leagues.py). Hard filters; cups allowed when named.
COMPETITIONS: list[tuple[str, tuple[int, ...], str]] = [
    (r"\bucl\b|\bchampions\s*league\b", (7,), "Champions League"),
    (r"\buel\b|\beuropa\s*league\b|\beuropa\b", (679,), "Europa League"),
    (r"\buecl\b|\bconference\s*league\b", (34480,), "Conference League"),
    (r"\bepl\b|\bpremier\s*league\b|\bprem\b", (17,), "Premier League"),
    (r"\bla\s*liga\b|\blaliga\b", (8,), "LaLiga"),
    (r"\bserie\s*a\b", (23,), "Serie A"),
    (r"\bbundesliga\b", (35,), "Bundesliga"),
    (r"\bligue\s*1\b|\bligue\s*one\b", (34,), "Ligue 1"),
    (r"\bchampionship\b", (18,), "Championship"),
    (r"\beredivisie\b", (37,), "Eredivisie"),
    (r"\bliga\s*portugal\b|\bprimeira\b|\bportuguese\s*league\b", (238,), "Liga Portugal"),
    (r"\bsuper\s*lig\b|\bturkish\s*league\b", (52,), "Super Lig"),
    (r"\bscottish\s*prem(?:iership)?\b|\bspfl\b", (36,), "Scottish Premiership"),
    (r"\bbelgian\s*(?:pro\s*)?league\b|\bpro\s*league\b|\bjupiler\b", (38,), "Belgian Pro League"),
    (r"\bmls\b", (242,), "MLS"),
    (r"\bfa\s*cup\b", (19,), "FA Cup"),
    (r"\befl\s*cup\b|\bcarabao\b|\bleague\s*cup\b", (21,), "EFL Cup"),
    (r"\bcopa\s*del\s*rey\b", (329,), "Copa del Rey"),
    (r"\bcoppa\s*italia\b", (328,), "Coppa Italia"),
    (r"\bdfb\s*pokal\b|\bpokal\b", (217,), "DFB Pokal"),
    (r"\bcoupe\s*de\s*france\b", (335,), "Coupe de France"),
    (r"\bafcon\b|\bafrica\s*cup(?:\s*of\s*nations)?\b", (270,), "Africa Cup of Nations"),
    (r"\bworld\s*cup\b", (16,), "World Cup"),
    (r"\bnpfl\b", (), "NPFL"),           # not on the top list: matched by name in the engine
]
NAMED_ONLY = {"NPFL": "npfl"}

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                      "dec"], 1)}
WEEKDAYS = {d: i for i, d in enumerate(["mon", "tue", "wed", "thu", "fri", "sat", "sun"])}
STOP = set("""
a an the me my i for of on in at to and or with please pls give get cook make build send show want need some any
selection selections selected pick picks tip tips ticket tickets code codes slip game games match matches odds odd
sharp normal fancy mega long legs leg sure safe safest standard option options only just from this that next today
tonight tomorrow weekend week day days date total around about all every play playing between by can you u do
book booked new fresh again recook bet bets strong well analysed analyzed good best kind type
btts gg ng no yes cards card penalty penalties corners corner over under unders overs goals goal win wins home away
clean sheet sheets row lead halves half both teams team score scores draw chance double handicap red yellow
bookings booking booked sending off nil either three dnb hours hrs
""".split())


@dataclass
class CookRequest:
    mode: str = "fancy"                         # normal | fancy | mega | market
    lo: float | None = None                     # target total odds band (None = no target: market mode)
    hi: float | None = None
    start: datetime | None = None               # window (UTC)
    end: datetime | None = None
    window_label: str = "next 48 h"
    competitions: list[int] = field(default_factory=list)
    competition_names: list[str] = field(default_factory=list)
    name_filters: list[str] = field(default_factory=list)     # league name words for comps off the id list (NPFL)
    team_words: list[str] = field(default_factory=list)
    markets: list[tuple[str, str, str]] = field(default_factory=list)   # (market_id, outcome_id|"", line|"")
    market_names: list[str] = field(default_factory=list)
    allow_unders: bool = False
    date_asked: date | None = None
    text: str = ""

    @property
    def has_target(self) -> bool:
        return self.lo is not None and self.hi is not None

    def label(self) -> str:
        if self.mode == "market":
            return (" / ".join(self.market_names) or "Market") + " cook"
        return {"normal": "Normal", "fancy": "Fancy", "mega": "Mega"}[self.mode] + " cook"

    def target_text(self) -> str:
        if not self.has_target:
            return "no odds target (every passing match)"
        return f"{_fmt(self.lo)}-{_fmt(self.hi)}"

    def to_json(self) -> dict:
        return {"mode": self.mode, "lo": self.lo, "hi": self.hi, "window": self.window_label,
                "start": self.start.isoformat() if self.start else None,
                "end": self.end.isoformat() if self.end else None, "competitions": self.competitions,
                "competition_names": self.competition_names, "teams": self.team_words,
                "markets": [list(m) for m in self.markets], "market_names": self.market_names,
                "allow_unders": self.allow_unders, "text": self.text}


def _fmt(x: float) -> str:
    return f"{x:,.0f}" if x >= 100 else f"{x:g}" if x >= 10 else f"{x:.2f}".rstrip("0").rstrip(".")


# ------------------------------------------------------------------ pieces
_ODDS_RANGE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)\s*(?:odds?|x)?(?![\d.])", re.I)
_ODDS_ONE = re.compile(r"(?<![\d.:/])(\d+(?:\.\d+)?)\s*(?:odds?\b|x\b)|\bodds?\s*(?:of\s*)?(\d+(?:\.\d+)?)\b|@\s*(\d+(?:\.\d+)?)",
                       re.I)


def parse_odds(text: str, bare_ok: bool = False) -> tuple[float, float] | None:
    t = text
    m = _ODDS_RANGE.search(t)
    if m:
        a, b = float(m.group(1)), float(m.group(2))
        if a > b:
            a, b = b, a
        if a >= 1.01 and b > a and (bare_ok or re.search(r"odds?|x\b", t[m.start():m.end() + 6], re.I)):
            return a, b
    m = _ODDS_ONE.search(t)
    if m:
        v = float(next(g for g in m.groups() if g))
        if v >= 1.2:
            return round(v * (1 - BAND), 2), round(v * (1 + BAND), 2)
    if bare_ok:
        m = re.search(r"(?<![\d.:/])(\d+(?:\.\d+)?)(?![\d.:/])", t)
        if m:
            v = float(m.group(1))
            if v >= 1.2:
                return round(v * (1 - BAND), 2), round(v * (1 + BAND), 2)
    return None


def _local_midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=TZ)


def parse_window(text: str, now: datetime | None = None) -> tuple[datetime, datetime, str, date | None, str]:
    """(start UTC, end UTC, label, asked date or None, text with the window words removed)."""
    now = (now or datetime.now(timezone.utc)).astimezone(TZ)
    t = text
    today = now.date()

    def span(d0: date, d1: date, label: str, asked: date | None = None):
        s = max(now, _local_midnight(d0))
        e = _local_midnight(d1 + timedelta(days=1))
        return s.astimezone(timezone.utc), e.astimezone(timezone.utc), label, asked

    out = None
    # absolute dates: 20th Dec, Dec 20, 20 December, 20/12
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s*)?(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", t, re.I) \
        or None
    dm = None
    if m:
        dm = (int(m.group(1)), MONTHS[m.group(2).lower()[:3]])
    else:
        m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(\d{1,2})(?:st|nd|rd|th)?\b", t, re.I)
        if m:
            dm = (int(m.group(2)), MONTHS[m.group(1).lower()[:3]])
        else:
            m = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\b", t)
            if m and 1 <= int(m.group(2)) <= 12:
                dm = (int(m.group(1)), int(m.group(2)))
    if dm:
        day, mon = dm
        try:
            d = date(today.year, mon, day)
            if d < today - timedelta(days=1):
                d = date(today.year + 1, mon, day)
            out = span(d, d, d.strftime("%a %d %b"), d)
        except ValueError:
            out = None
        if out:
            t = t[:m.start()] + " " + t[m.end():]
    if out is None:
        low = t.lower()
        if re.search(r"\btoday\b|\btonight\b|\bthis\s*evening\b", low):
            out = span(today, today, "today")
            t = re.sub(r"\btoday\b|\btonight\b|\bthis\s*evening\b", " ", t, flags=re.I)
        elif re.search(r"\btomorrow\b|\btmr\b|\btmrw\b", low):
            d = today + timedelta(days=1)
            out = span(d, d, "tomorrow", d)
            t = re.sub(r"\btomorrow\b|\btmr\b|\btmrw\b", " ", t, flags=re.I)
        elif re.search(r"\bweekend\b", low):
            wd = today.weekday()
            sat = today + timedelta(days=(5 - wd) % 7) if wd < 5 else today
            sun = sat + timedelta(days=1) if wd <= 5 else today
            out = span(sat, sun, "weekend")
            t = re.sub(r"\b(?:this\s*)?weekend\b", " ", t, flags=re.I)
        elif re.search(r"\b(?:this\s*)?week\b|\b7\s*days\b", low):
            s = now.astimezone(timezone.utc)
            out = (s, s + timedelta(days=7), "next 7 days", None)
            t = re.sub(r"\b(?:this\s*|next\s*)?week\b|\b7\s*days\b", " ", t, flags=re.I)
        else:
            mm = re.search(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\b", low)
            if mm:
                target = WEEKDAYS[mm.group(1)]
                d = today + timedelta(days=(target - today.weekday()) % 7)
                out = span(d, d, d.strftime("%a %d %b"), d)
                t = t[:mm.start()] + " " + t[mm.end():]
    if out is None:
        s = now.astimezone(timezone.utc)
        mh = re.search(r"\b(\d{1,3})\s*(?:h|hrs?|hours)\b", t, re.I)
        hours = 48
        if mh:
            hours = max(1, min(MAX_HOURS, int(mh.group(1))))
            t = t[:mh.start()] + " " + t[mh.end():]
        out = (s, s + timedelta(hours=hours), f"next {hours} h", None)
    s, e, label, asked = out
    cap = now.astimezone(timezone.utc) + timedelta(hours=MAX_HOURS)
    if e > cap:
        e = cap
    return s, e, label, asked, t


def parse_competitions(text: str) -> tuple[list[int], list[str], list[str], str]:
    ids: list[int] = []
    names: list[str] = []
    name_words: list[str] = []
    t = text
    for rx, ut, name in COMPETITIONS:
        if re.search(rx, t, re.I):
            ids += list(ut)
            names.append(name)
            if not ut:
                name_words.append(NAMED_ONLY.get(name, name.lower()))
            t = re.sub(rx, " ", t, flags=re.I)
    return list(dict.fromkeys(ids)), names, name_words, t


# ------------------------------------------------------------------ main
COOK_WORDS = re.compile(r"\bcook\b|\bodds?\b|\bmega\b|\bfancy\b|\bsharp\b|\bselections?\b|\bticket\b|\bslip\b|"
                        r"\bcode\b|\bgive\s+me\b|\bbook\s+me\b|\bpicks?\b|\btips?\b", re.I)


def parse(text: str, now: datetime | None = None, command: bool = False, mode_hint: str | None = None) -> CookRequest | None:
    """Parse a cook request. command=True: text is the argument of /cook (a bare number counts as odds).
    Returns None for chat text that isn't a cook request."""
    raw = (text or "").strip()
    low = re.sub(r"\s+", " ", raw.lower())
    if not command and not mode_hint:
        if not COOK_WORDS.search(low) and not market_filter_from_text(low)[0]:
            return None
    req = CookRequest(text=raw)
    # mode
    mode = mode_hint
    for w in ("mega", "fancy", "normal"):
        if re.search(rf"\b{w}\b", low):
            mode = mode or w
    if re.search(r"\blong\s*tickets?\b|\bmega\s*odds\b", low):
        mode = mode or "mega"
    body = re.sub(r"\b(mega|fancy|normal|sharp|cook(?:ed|ing)?)\b", " ", low)
    # window first (dates contain numbers that must not be read as odds)
    req.start, req.end, req.window_label, req.date_asked, body = parse_window(body, now)
    # competitions
    req.competitions, req.competition_names, req.name_filters, body = parse_competitions(body)
    # markets (before odds: "over 2.5", "3 in a row", "lead by 3" carry numbers)
    req.markets, req.market_names = market_filter_from_text(body)
    req.allow_unders = bool(re.search(r"\bunders?\b", low)) or any(
        CATALOGUE[m].goal_under and o in CATALOGUE[m].goal_under for m, o, _ in req.markets if m in CATALOGUE)
    stripped = re.sub(r"\b(?:over|under)\s*\d(?:\.5)?\b|\b(?:3|three)\s*(?:goals?\s*)?in\s*a\s*row\b|\blead\s*by\s*\d\b",
                      " ", body)
    odds = parse_odds(stripped, bare_ok=command)
    if odds:
        req.lo, req.hi = odds
    if mode is None:
        if req.markets and not odds:
            mode = "market"
        elif req.markets and all(CATALOGUE.get(m) and CATALOGUE[m].group == FANCY for m, _, _ in req.markets):
            mode = "fancy"
        elif odds and odds[0] >= 400:
            mode = "mega"
        elif odds or re.search(r"\bsharp\b|\bnormal\b", low):
            mode = "normal"
        elif command or re.search(r"\bcook\b", low):
            mode = "fancy"
        else:
            return None
    req.mode = mode
    if req.mode in DEFAULT_TARGET and not req.has_target:
        req.lo, req.hi = DEFAULT_TARGET[req.mode]
    if req.mode == "market":
        req.lo = req.hi = None
    # what is left: possible team names
    rest = re.sub(r"[^a-z0-9' ]+", " ", stripped)
    rest = re.sub(r"\b\d+(?:\.\d+)?\b", " ", rest)
    words = [w for w in rest.split() if len(w) >= 3 and w not in STOP]
    req.team_words = words[:6]
    return req


def from_fields(data: dict, now: datetime | None = None) -> CookRequest:
    """Mini App / API body -> CookRequest. Fields: text, mode, odds ("20-50" or 30), window ("48h" | "today" |
    "tomorrow" | "weekend" | "week" | "2026-12-20"), leagues (list of words), markets (list of words), teams (list)."""
    bits = [str(data.get("text") or "")]
    mode = str(data.get("mode") or "").lower() or None
    if mode not in MODES:
        mode = None
    if data.get("odds") not in (None, ""):
        o = str(data["odds"]).strip()
        bits.append(o + ("" if "odd" in o else " odds"))
    w = str(data.get("window") or "").strip().lower()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", w):
        y, mo, d = (int(x) for x in w.split("-"))
        bits.append(f"{d} {list(MONTHS)[mo - 1]}")
    elif w in ("today", "tomorrow", "weekend", "week"):
        bits.append(w)
    elif re.fullmatch(r"\d{1,3}h", w):
        bits.append(w[:-1] + " hours")
    for k in ("leagues", "markets", "teams"):
        v = data.get(k) or []
        if isinstance(v, str):
            v = [v]
        bits += [str(x) for x in v if str(x).strip()]
    text = " ".join(b for b in bits if b).strip()
    req = parse(text, now, command=True, mode_hint=None if mode in (None, "market") else mode)
    if mode == "market" or (mode is None and req and req.markets and data.get("odds") in (None, "")):
        req.mode, req.lo, req.hi = "market", None, None
    return req


def describe(req: CookRequest) -> str:
    """Plain 'Rules:' line."""
    bits = [req.label(), f"odds {req.target_text()}", req.window_label]
    if req.competition_names:
        bits.append(", ".join(req.competition_names))
    else:
        bits.append("top leagues first")
    if req.team_words:
        bits.append("teams: " + ", ".join(req.team_words))
    if req.market_names and req.mode != "market":
        bits.append("markets: " + ", ".join(req.market_names))
    bits.append("one per match")
    bits.append("unders allowed (asked)" if req.allow_unders else "no goal unders")
    return "Rules: " + " · ".join(bits)
