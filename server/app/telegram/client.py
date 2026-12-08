"""Listener ultrarrápido do Telegram (Telethon, conta pessoal / userbot).

Um ÚNICO handler `NewMessage` recebe tudo e filtra por `chat_id` num dict da RAM
(O(1)). Adicionar/remover grupos só muda esse dict (SourceManager), sem registrar
handlers de novo. O handler nunca espera o pipeline: cria uma task e devolve.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone

from telethon import TelegramClient, events
from telethon.sessions import StringSession

from app.config import Config
from app.core.cache import Cache
from app.core.models import IncomingMessage
from app.telegram.entities import collect_links_and_strikes

log = logging.getLogger(__name__)


class TelegramListener:
    def __init__(self, cfg: Config, cache: Cache, processor) -> None:
        self.cfg = cfg
        self.cache = cache
        self.processor = processor
        self.client = TelegramClient(
            StringSession(cfg.tg_session), cfg.tg_api_id, cfg.tg_api_hash,
            connection_retries=-1, retry_delay=1, auto_reconnect=True, flood_sleep_threshold=60,
        )
        self._tasks: set = set()

    async def connect(self) -> None:
        await self.client.connect()
        if not await self.client.is_user_authorized():
            raise RuntimeError("Sessão do Telegram inválida ou expirada: rode `python scripts/login.py`.")
        me = await self.client.get_me()
        log.info("Telegram conectado como %s (id %s)", getattr(me, "username", None) or me.first_name, me.id)
        if self.cfg.prime_dialogs:
            t0 = time.perf_counter()
            await self.client.get_dialogs()          # aquece entidades e estado dos canais
            log.info("diálogos carregados em %.1fs", time.perf_counter() - t0)
        self.client.add_event_handler(self._on_new_message, events.NewMessage(incoming=True))

    async def run(self) -> None:
        await self.client.run_until_disconnected()

    async def close(self) -> None:
        await self.client.disconnect()

    # ------------------------------------------------------------------ handler
    async def _on_new_message(self, event) -> None:
        perf = time.perf_counter()
        received = datetime.now(timezone.utc)
        src = self.cache.sources.get(event.chat_id)
        if src is None:                               # grupo que não monitoramos
            return
        msg = event.message
        text = msg.message or ""
        if not text:
            return
        self.cache.bump_source(src.id, received)
        extra, struck = collect_links_and_strikes(msg)
        im = IncomingMessage(
            source_id=src.id, chat_id=event.chat_id, message_id=msg.id,
            sent_at=msg.date if msg.date.tzinfo else msg.date.replace(tzinfo=timezone.utc),
            received_at=received, received_perf=perf, text=text,
            extra_urls=extra, struck_texts=struck, has_media=bool(msg.media),
        )
        task = asyncio.create_task(self.processor.handle(im))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
