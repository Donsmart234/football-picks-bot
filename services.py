"""Glue between the bookmaker adapter, the stats feed, the cook engine and the ladder scanner (no Telegram code)."""
from __future__ import annotations

import logging
from zoneinfo import ZoneInfo

import config
from bookmakers import BookmakerAdapter, Event, SportyBetNG
from cook import Cooker
from scanner import Scanner
from srstats import MatchForm, SportradarStats
from stats import ApiFootball
from storage import Storage

log = logging.getLogger(__name__)
TZ = ZoneInfo(config.LOCAL_TZ)


class Services:
    def __init__(self, storage: Storage | None = None, bookmaker: BookmakerAdapter | None = None,
                 stats: ApiFootball | None = None):
        self.storage = storage or Storage()
        self.bookmaker = bookmaker or SportyBetNG()
        self.stats = stats or ApiFootball(self.storage)
        self.sr = SportradarStats(self.storage)
        self.scanner = Scanner(self.bookmaker, self.sr, self.stats)     # rollover / savings ladder (safety.py)
        self.cooker = Cooker(self.bookmaker, self.sr)                    # cook on command (cook.py)
        self.tracker = None
        self.slipimg = None

    async def aclose(self) -> None:
        await self.bookmaker.aclose()
        await self.stats.aclose()
        await self.sr.aclose()

    async def find_event(self, event_id: str) -> Event | None:
        return await self.bookmaker.get_event(event_id)

    async def match_form(self, event: Event) -> MatchForm | None:
        try:
            return await self.scanner.match_form(event)
        except Exception as exc:
            log.warning("form lookup failed for %s: %s", event.name, exc)
            return None
