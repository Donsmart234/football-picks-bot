"""Read a SportyBet share payload (GET /orders/share/<code>) into leg dicts (slip images of any code)."""
from __future__ import annotations

import math
from datetime import datetime, timezone

from markets import FAMILIES, pretty_pick
from matchstate import clock_overrun, sb_state

MAX_LEGS = 60


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def parse_share(data: dict) -> list[dict]:
    """Legs of a /orders/share/<code> payload, in slip order. Each: ids, teams, league, kickoff, market, pick, the
    current price, match state (upcoming / live / ended / cancelled / unavailable), score and settled result."""
    legs: list[dict] = []
    for o in (data.get("outcomes") or [])[:MAX_LEGS]:
        mk = (o.get("markets") or [{}])[0]
        oc = (mk.get("outcomes") or [{}])[0]
        sport = o.get("sport") or {}
        cat = sport.get("category") or {}
        tour = cat.get("tournament") or {}
        status = int(o.get("status") or 0)
        ms = str(o.get("matchStatus") or "")
        msl = ms.lower()
        sbst, _badge = sb_state(status, ms)
        if any(w in msl for w in ("cancel", "abandon", "postpon", "interrupt")) or sbst in ("void", "postponed"):
            state = "cancelled"
        elif sbst == "live" and not clock_overrun(ms, o.get("playedSeconds")):
            state = "live"
        elif sbst == "live":
            state = "ended"                 # clock past any real half (SportyBet's own feeds keep ticking)
        elif sbst == "ended" or status >= 3:
            state = "ended"
        else:
            state = "upcoming"
        result = None
        refund = _f(oc.get("refundFactor")) or 0.0
        if state == "ended" and oc.get("isWinning") is not None:
            result = "void" if refund >= 0.999 else ("won" if int(oc.get("isWinning") or 0) == 1 else "lost")
        elif state == "cancelled":
            result = "void"
        start = int(o.get("estimateStartTime") or 0)
        mid, spec, oid = str(mk.get("id") or ""), mk.get("specifier") or "", str(oc.get("id") or "")
        fam = FAMILIES.get(mid)
        home, away = o.get("homeTeamName") or "?", o.get("awayTeamName") or "?"
        desc = oc.get("desc") or ""
        legs.append({
            "event_id": o.get("eventId") or "", "market_id": mid, "specifier": spec, "outcome_id": oid,
            "home": home, "away": away, "match": f"{home} vs {away}",
            "league": f"{cat.get('name')} · {tour.get('name')}" if cat.get("name") else (tour.get("name") or ""),
            "category": cat.get("name") or "", "tournament_id": tour.get("id") or "",
            "category_id": cat.get("id") or "",
            "sport": sport.get("id") or "sr:sport:1",
            "kickoff": datetime.fromtimestamp(start / 1000, timezone.utc).isoformat() if start else "",
            "market": mk.get("desc") or mk.get("name") or (fam.name if fam else f"Market {mid}"),
            "pick": pretty_pick(fam, desc, home, away, spec) if fam else desc,
            "odds": _f(oc.get("odds")), "feed_prob": _f(oc.get("probability")),
            "active": bool(int(oc.get("isActive") or 0)) and int(mk.get("status") or 0) == 0,
            "group": mk.get("group") or "",
            "state": state, "match_status": ms, "score": o.get("setScore") or "",
            "minute": o.get("playedSeconds") or "", "result": result,
        })
    for u in (data.get("unavailableOutcomes") or [])[:MAX_LEGS]:
        legs.append({"event_id": u.get("eventId") or "", "market_id": str(u.get("marketId") or ""),
                     "specifier": u.get("specifier") or "", "outcome_id": str(u.get("outcomeId") or ""),
                     "home": "", "away": "", "match": u.get("eventId") or "Unavailable selection", "league": "",
                     "category": "", "tournament_id": "", "category_id": "", "sport": "", "kickoff": "", "market": "", "pick": "",
                     "odds": None, "feed_prob": None, "active": False, "group": "", "state": "unavailable",
                     "match_status": "", "score": "", "minute": "", "result": None})
    return legs
