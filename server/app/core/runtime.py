"""Tarefas de fundo: carga inicial do cache, recarga por NOTIFY, relógio do aprendizado."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

from app.core.cache import Cache
from app.core.metrics import Metrics
from app.core.models import ProductRef
from app.core.modes import effective_mode, learning_is_overdue

log = logging.getLogger(__name__)


async def load_all(db, cache: Cache) -> None:
    cache.settings = await db.load_settings()
    cache.set_stores(await db.load_stores())
    cache.set_categories(await db.load_categories())
    cache.set_rules(await db.load_rules())

    refs, aliases = await db.load_products()
    for r in refs:
        cache.products.add(r)
    for a in aliases:
        if a["store_id"] and a["external_id"]:
            cache.products.alias_ext[(a["store_id"], a["external_id"])] = a["product_id"]
        if a["url_hash"]:
            cache.products.alias_url[a["url_hash"]] = a["product_id"]

    cache.prices.load(await db.load_price_samples(cache.settings.baseline_window_days))
    s = cache.settings
    log.info(
        "cache carregado: modo=%s, %d produtos, %d aliases, %d produtos com histórico, %d regras",
        s.mode, len(cache.products), len(aliases), len(cache.prices), len(cache.rules),
    )


class ConfigWatcher:
    """Escuta NOTIFY config_changed e recarrega só a parte alterada do cache."""

    def __init__(self, db, cache: Cache, sources) -> None:
        self.db, self.cache, self.sources = db, cache, sources
        self._pending: set = set()
        self._event = asyncio.Event()

    def _on_payload(self, table: str) -> None:
        self._pending.add(table)
        self._event.set()

    async def run(self) -> None:
        listener = asyncio.create_task(self.db.listen_forever("config_changed", self._on_payload))
        try:
            while True:
                try:
                    await asyncio.wait_for(self._event.wait(), timeout=60)   # rede de segurança
                    await asyncio.sleep(0.3)                                  # debounce
                    self._event.clear()
                    tables, self._pending = set(self._pending), set()
                except asyncio.TimeoutError:
                    tables = {"app_settings", "stores", "categories", "filter_rules", "telegram_sources"}
                try:
                    await self.reload(tables)
                except Exception:
                    log.exception("falha ao recarregar configuração %s", tables)
        finally:
            listener.cancel()

    async def reload(self, tables: set) -> None:
        c = self.cache
        if "app_settings" in tables:
            old = c.settings.mode
            c.settings = await self.db.load_settings()
            if c.settings.mode != old:
                log.warning("MODO: %s -> %s", old, c.settings.mode)
        if "stores" in tables:
            c.set_stores(await self.db.load_stores())
        if "categories" in tables:
            c.set_categories(await self.db.load_categories())
        if "categories" in tables or "filter_rules" in tables:
            c.set_rules(await self.db.load_rules())
        if "telegram_sources" in tables:
            self.sources.request_reconcile()


async def learning_watcher(db, cache: Cache, interval: float = 20.0) -> None:
    """O servidor já age como 'hunting' no instante do prazo (effective_mode). Este laço só
    confirma a transição no banco (recalcula baselines, grava o retrato e liga o modo hunting)."""
    while True:
        await asyncio.sleep(interval)
        now = datetime.now(timezone.utc)
        if learning_is_overdue(cache.settings, now):
            try:
                if await db.finish_learning_if_due():
                    log.warning("Modo Aprendizado concluído: caçada ativada")
                cache.settings = await db.load_settings()
            except Exception:
                log.exception("falha ao encerrar o aprendizado")


async def counters_flusher(db, cache: Cache, interval: float = 30.0) -> None:
    while True:
        await asyncio.sleep(interval)
        items = cache.drain_source_counters()
        if items:
            try:
                await db.bump_source_counters(items)
            except Exception:
                log.exception("falha ao gravar contadores das fontes")


async def stats_loop(cache: Cache, metrics: Metrics, persister, interval: float = 60.0) -> None:
    while True:
        await asyncio.sleep(interval)
        snap = metrics.snapshot()
        snap["mode"] = effective_mode(cache.settings, datetime.now(timezone.utc))
        snap["persist_backlog"] = persister.backlog
        snap["sources_active"] = len(cache.sources)
        log.info("stats %s", json.dumps(snap, ensure_ascii=False, sort_keys=True))
