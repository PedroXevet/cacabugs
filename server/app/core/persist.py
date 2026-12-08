"""Fila de gravação assíncrona: o caminho quente nunca espera o banco."""
from __future__ import annotations

import asyncio
import logging

from app.core.models import MessageBundle

log = logging.getLogger(__name__)


class QueuePersister:
    def __init__(self, db, workers: int = 4, maxsize: int = 20_000) -> None:
        self.db = db
        self.workers = workers
        self._q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)

    def submit(self, bundle: MessageBundle) -> "asyncio.Future":
        """Enfileira e devolve um Future com os ids das ofertas gravadas."""
        fut = asyncio.get_running_loop().create_future()
        try:
            self._q.put_nowait((bundle, fut))
        except asyncio.QueueFull:
            log.error("fila de persistência cheia: descartando mensagem %s", bundle.tg_message_id)
            fut.set_result([])
        return fut

    @property
    def backlog(self) -> int:
        return self._q.qsize()

    async def run(self) -> None:
        await asyncio.gather(*(self._worker(i) for i in range(self.workers)))

    async def _worker(self, n: int) -> None:
        while True:
            bundle, fut = await self._q.get()
            ids: list = []
            try:
                for attempt in (1, 2):
                    try:
                        ids = await self.db.persist_bundle(bundle)
                        break
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        if attempt == 2:
                            log.exception("falha ao gravar mensagem %s", bundle.tg_message_id)
                        else:
                            await asyncio.sleep(1.0)
            finally:
                if not fut.done():
                    fut.set_result(ids)
                self._q.task_done()

    async def drain(self, timeout: float = 15.0) -> None:
        """Espera a fila esvaziar (usado no desligamento)."""
        try:
            await asyncio.wait_for(self._q.join(), timeout)
        except asyncio.TimeoutError:
            log.warning("fila não esvaziou em %.0fs (%d pendentes)", timeout, self._q.qsize())
