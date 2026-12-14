"""Bot message ids per chat (so /clear can erase them) and the one-message loading bar.

Ids are kept in the durable history (Supabase fra_records, kind "chatlog", one row per chat: id "chat-<chat id>"),
newest 300, so a restart doesn't forget what /clear may delete. Telegram lets a bot delete its own messages for 48 h
in private chats (older ones fail silently and are dropped from the list).
"""
from __future__ import annotations

import asyncio
import logging
import time

log = logging.getLogger(__name__)
KEEP = 300
BAR_CELLS = 10
FULL, EMPTY = "\u25b0", "\u25b1"      # plain geometric shapes (not emoji)


def bar(pct: int) -> str:
    pct = max(0, min(100, int(pct)))
    n = round(pct / 100 * BAR_CELLS)
    return FULL * n + EMPTY * (BAR_CELLS - n) + f"  {pct:>3d}%"


class ChatLog:
    def __init__(self, history=None):
        self.history = history
        self._ids: dict[int, list[int]] = {}
        self._loaded: set[int] = set()
        self._lock = asyncio.Lock()

    @staticmethod
    def _rid(chat: int) -> str:
        return f"chat-{int(chat)}"

    async def _load(self, chat: int) -> list[int]:
        if chat in self._loaded or self.history is None:
            self._loaded.add(chat)
            return self._ids.setdefault(chat, [])
        try:
            rec = await self.history.get(self._rid(chat))
        except Exception:
            rec = None
        ids = [int(x) for x in ((rec or {}).get("data") or {}).get("ids", []) if str(x).isdigit()]
        cur = self._ids.setdefault(chat, [])
        self._ids[chat] = sorted(set(cur) | set(ids))[-KEEP:]
        self._loaded.add(chat)
        return self._ids[chat]

    async def _save(self, chat: int) -> None:
        if self.history is None:
            return
        try:
            await self.history.save({"id": self._rid(chat), "kind": "chatlog", "status": "active",
                                     "data": {"ids": self._ids.get(chat, [])[-KEEP:], "ts": time.time()}})
        except Exception as exc:
            log.info("chatlog save failed: %s", exc.__class__.__name__)

    async def add(self, chat: int, message_id: int) -> None:
        async with self._lock:
            ids = await self._load(chat)
            if message_id not in ids:
                ids.append(int(message_id))
                del ids[:-KEEP]
            await self._save(chat)

    async def remove(self, chat: int, message_ids) -> None:
        async with self._lock:
            ids = await self._load(chat)
            drop = {int(x) for x in message_ids}
            self._ids[chat] = [x for x in ids if x not in drop]
            await self._save(chat)

    async def all(self, chat: int) -> list[int]:
        async with self._lock:
            return list(await self._load(chat))


class Progress:
    """One message that shows a loading bar while work runs and is then edited into the result.

    edit(msg) is used when there is already a bot message to reuse (menu button, Recook); otherwise a new message is
    sent. Edits are throttled (Telegram allows about one edit per second per chat) and 'not modified' / 'too old'
    errors are ignored."""
    MIN_GAP = 1.2

    def __init__(self, bot, chat_id: int, title: str, message=None, chatlog: ChatLog | None = None):
        self.bot, self.chat_id, self.title = bot, chat_id, title
        self.msg = message
        self.chatlog = chatlog
        self._last = 0.0
        self._text = ""
        self._busy = asyncio.Lock()

    def _body(self, pct: int, stage: str) -> str:
        return f"<b>{self.title}</b>\n<code>{bar(pct)}</code>\n{stage}"

    async def start(self, stage: str = "starting") -> None:
        from telegram.constants import ParseMode
        text = self._body(0, stage)
        if self.msg is not None:
            await self._edit(text, None, force=True)
            return
        try:
            self.msg = await self.bot.send_message(self.chat_id, text, parse_mode=ParseMode.HTML)
            self._text, self._last = text, time.time()
            if self.chatlog is not None:
                await self.chatlog.add(self.chat_id, self.msg.message_id)
        except Exception as exc:
            log.warning("progress start failed: %s", exc.__class__.__name__)

    async def update(self, pct: int, stage: str) -> None:
        if time.time() - self._last < self.MIN_GAP:
            return
        await self._edit(self._body(pct, stage), None)

    async def _edit(self, text: str, markup, force: bool = False) -> bool:
        from telegram.constants import ParseMode
        if self.msg is None:
            return False
        async with self._busy:
            if text == self._text and markup is None and not force:
                return True
            try:
                await self.bot.edit_message_text(text, chat_id=self.chat_id, message_id=self.msg.message_id,
                                                 parse_mode=ParseMode.HTML, reply_markup=markup,
                                                 disable_web_page_preview=True)
                self._text, self._last = text, time.time()
                return True
            except Exception as exc:
                s = str(exc).lower()
                if "not modified" in s:
                    return True
                log.info("progress edit failed: %s", str(exc)[:120])
                return False

    async def finish(self, text: str, markup=None) -> None:
        from telegram.constants import ParseMode
        ok = await self._edit(text, markup, force=True)
        if not ok:                                  # message gone / too old: send the result fresh
            try:
                self.msg = await self.bot.send_message(self.chat_id, text, parse_mode=ParseMode.HTML,
                                                       reply_markup=markup, disable_web_page_preview=True)
                if self.chatlog is not None:
                    await self.chatlog.add(self.chat_id, self.msg.message_id)
            except Exception as exc:
                log.warning("progress finish failed: %s", exc.__class__.__name__)


class Ticker:
    """Time-based progress for work without its own progress hooks (rollover scans): eases towards 90%."""

    def __init__(self, progress: Progress, stages: list[str], expected_s: float = 40.0):
        self.p, self.stages, self.expected = progress, stages, expected_s
        self._task: asyncio.Task | None = None

    async def _run(self):
        t0 = time.time()
        while True:
            await asyncio.sleep(1.5)
            frac = min(0.9, (time.time() - t0) / self.expected)
            st = self.stages[min(len(self.stages) - 1, int(frac / 0.9 * len(self.stages)))]
            await self.p.update(int(5 + frac * 90), st)

    def __enter__(self):
        self._task = asyncio.create_task(self._run())
        return self

    def __exit__(self, *a):
        if self._task:
            self._task.cancel()
