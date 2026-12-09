"""Resolve links encurtados/redirecionadores seguindo o HTTP (301/302/303/307/308).

Dois níveis, de propósito:

1. **Sem rede** — `urls.analyze()` já desembrulha as redes de afiliado que carregam
   o destino dentro da própria URL (`awin1.com/cread.php?...&ued=<loja>`). Isso
   resolve KaBuM!, Pichau, TerabyteShop e afins sem nenhuma requisição.
2. **Com rede (aqui)** — encurtadores como `bit.ly`, `tidd.ly`, `shope.ee` e os
   redirecionadores próprios dos canais só revelam a loja quando o redirect é
   seguido. Custa uma requisição por link, então fica **desligado por padrão**
   (`UNSHORTEN_ENABLED=1` para ligar).

A decisão de resolver é pura (`needs_resolution`): assim dá para testar a regra
sem tocar a rede.
"""
from __future__ import annotations

import logging
from typing import Optional

log = logging.getLogger(__name__)


class Unshortener:
    def __init__(self, enabled: bool = False, timeout_s: float = 4.0, max_hops: int = 5) -> None:
        self.enabled = enabled
        self.timeout_s = timeout_s
        self.max_hops = max(1, int(max_hops))
        self.stats = {"resolved": 0, "failed": 0, "skipped": 0}
        self._session = None

    # ------------------------------------------------------------- decisão pura
    @staticmethod
    def needs_resolution(info) -> bool:
        """Vale a pena seguir o redirect?

        Sim quando o link é curto/redirecionador E ainda não sabemos o id do produto
        (`external_id`). Exemplos: `bit.ly/...` (loja desconhecida) e `amzn.to/...`
        (loja conhecida, mas o ASIN só aparece depois do redirect — resolvido, o
        atalho de produto passa a valer para qualquer link curto da mesma oferta).

        Não quando a URL já identifica o produto (`/dp/ASIN`, `/produto/123`, slug da
        Pichau) nem para redirecionador de canal com URL longa e legível.
        """
        if info is None or not info.is_short:
            return False
        return info.external_id is None

    # ------------------------------------------------------------------- rede
    async def _get_session(self):
        if self._session is None:
            import aiohttp       # import tardio: quem não liga o recurso não paga o custo

            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self.timeout_s)
            )
        return self._session

    async def resolve(self, url: str) -> Optional[str]:
        """Devolve a URL final (já depois de todos os redirects) ou None."""
        if not self.enabled or not url:
            self.stats["skipped"] += 1
            return None
        session = await self._get_session()
        try:
            async with session.get(url, allow_redirects=True, max_redirects=self.max_hops) as resp:
                final = str(resp.url)
        except Exception as e:                      # rede caiu, host bloqueado, timeout...
            self.stats["failed"] += 1
            log.debug("não consegui resolver %s: %r", url, e)
            return None
        if not final.lower().startswith(("http://", "https://")) or final.rstrip("/") == url.rstrip("/"):
            self.stats["skipped"] += 1
            return None
        self.stats["resolved"] += 1
        return final

    async def close(self) -> None:
        if self._session is not None:
            try:
                await self._session.close()
            finally:
                self._session = None
