"""Despachante de alertas da Fase 2: log + linha em `alerts`.

Fase 3 acrescenta o disparo do Pix (Playwright) quando `ev.wants_pix` for True.
Fase 4 acrescenta o push crítico (Expo) a partir da mesma linha de `alerts`.
"""
from __future__ import annotations

import logging

from app.core.models import ActionEvent

log = logging.getLogger(__name__)


class LogDispatcher:
    def __init__(self, db) -> None:
        self.db = db

    async def on_action(self, ev: ActionEvent) -> None:
        log.warning(
            "ALERTA %s/%s | %s | pix=%s | %s",
            ev.kind, ev.severity, ev.title, ev.wants_pix, ev.payload.get("url"),
        )
        if ev.offer_id is None:
            return
        offer_id = await ev.offer_id()          # espera a oferta ser gravada
        if offer_id is None:
            log.error("alerta sem oferta gravada: %s", ev.title)
            return
        await self.db.insert_alert(offer_id, ev.kind, ev.severity, ev.title, ev.body, ev.payload)
