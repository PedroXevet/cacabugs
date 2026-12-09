"""Ponto de entrada: `python -m app.main`."""
from __future__ import annotations

import asyncio
import logging
import signal
import sys

from app.config import Config
from app.core.cache import Cache
from app.core.db import Database
from app.core.metrics import Metrics
from app.core.persist import QueuePersister
from app.core.runtime import ConfigWatcher, counters_flusher, learning_watcher, load_all, stats_loop
from app.notify.dispatcher import LogDispatcher
from app.api.server import start_api
from app.pipeline.ai_layer import build_provider
from app.pipeline.processor import Processor
from app.pipeline.unshorten import Unshortener
from app.telegram.client import TelegramListener
from app.telegram.sources import SourceManager
from app.voice.rules_parser import VoiceService
from app.voice.store import VoiceStore
from app.voice.transcribe import build_transcriber

log = logging.getLogger("cacabugs")


async def amain() -> int:
    cfg = Config.from_env()
    logging.basicConfig(level=cfg.log_level, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)

    db = Database(cfg.database_url, pool_max=cfg.persist_workers + 4)
    await db.connect()

    cache = Cache(
        dedup_ttl_s=cfg.dedup_ttl_s,
        price_point_interval_s=cfg.price_point_interval_s,
        extra_shorteners=cfg.extra_shortener_hosts,
    )
    await load_all(db, cache)

    metrics = Metrics()
    persister = QueuePersister(db, workers=cfg.persist_workers)
    ai = build_provider(cfg)
    unshortener = Unshortener(
        enabled=cfg.unshorten_enabled,
        timeout_s=cfg.unshorten_timeout_s,
        max_hops=cfg.unshorten_max_hops,
    )
    processor = Processor(cfg, cache, ai, persister, LogDispatcher(db), metrics, unshortener)

    listener = TelegramListener(cfg, cache, processor)
    await listener.connect()
    sources = SourceManager(cfg, db, cache, listener.client)
    watcher = ConfigWatcher(db, cache, sources)

    coros = {
        "telegram": listener.run(),
        "sources": sources.run(),
        "config": watcher.run(),
        "persist": persister.run(),
        "learning": learning_watcher(db, cache),
        "counters": counters_flusher(db, cache),
        "stats": stats_loop(cache, metrics, persister),
    }
    tasks = {asyncio.create_task(c, name=n): n for n, c in coros.items()}

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:      # Windows
            pass
    stop_task = asyncio.create_task(stop.wait())

    api_runner = None
    if ai is not None:
        voice = VoiceService(ai, VoiceStore(db), cache, stt=build_transcriber(cfg))
        api_runner = await start_api(cfg, voice)
    else:
        log.warning("sem chave de IA: API de voz desligada")

    log.info("no ar. modo=%s | fontes ativas=%d", cache.settings.mode, len(cache.sources))
    done, _ = await asyncio.wait([stop_task, *tasks], return_when=asyncio.FIRST_COMPLETED)

    code = 0
    for t in done:
        if t is not stop_task and t.exception() is not None:
            log.error("tarefa '%s' caiu: %r", tasks[t], t.exception())
            code = 1

    log.info("desligando...")
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await persister.drain()
    await unshortener.close()
    if api_runner is not None:
        await api_runner.cleanup()
    await listener.close()
    await db.close()
    return code


def main() -> None:
    try:
        sys.exit(asyncio.run(amain()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
