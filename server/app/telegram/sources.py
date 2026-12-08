"""Grupos/canais dinâmicos: o app insere uma linha em `telegram_sources` (status 'pending'),
o servidor resolve o link, entra no grupo se precisar e ativa. Mudar o status para
'paused' ou 'removed' tira o grupo do monitoramento na hora (dict em RAM).

Anti-flood: entradas em grupos são sequenciais, com pausa aleatória entre elas
(JOIN_DELAY_S). O Telegram limita entradas por dia; adicione poucos grupos por vez.
"""
from __future__ import annotations

import asyncio
import logging
import random
import time

import asyncpg
from telethon import errors, functions, types, utils

from app.core.models import SourceRef
from app.telegram.refs import parse_ref

log = logging.getLogger(__name__)

_ERRORS = (
    (errors.UsernameNotOccupiedError, "usuário não existe"),
    (errors.UsernameInvalidError, "@usuário inválido"),
    (errors.InviteHashExpiredError, "convite expirado"),
    (errors.InviteHashInvalidError, "convite inválido"),
    (errors.ChannelPrivateError, "canal privado: use o link de convite (t.me/+...)"),
    (errors.ChannelsTooMuchError, "limite de canais/grupos da conta atingido"),
)


class _Rejected(Exception):
    """Erro definitivo: marca a fonte como 'error' com a mensagem."""


class SourceManager:
    def __init__(self, cfg, db, cache, client) -> None:
        self.cfg, self.db, self.cache, self.client = cfg, db, cache, client
        self._wake = asyncio.Event()
        self._retry_at: dict = {}     # source_id -> monotonic

    def request_reconcile(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        while True:
            self._wake.clear()
            try:
                await self.reconcile()
            except Exception:
                log.exception("falha ao reconciliar fontes")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    async def reconcile(self) -> None:
        rows = await self.db.load_sources()
        active: dict = {}
        todo: list = []
        for r in rows:
            if r["status"] == "active" and r["tg_chat_id"]:
                active[r["tg_chat_id"]] = SourceRef(r["id"], r["tg_chat_id"], r["title"])
            elif r["status"] == "pending" or (r["status"] == "active" and not r["tg_chat_id"]):
                todo.append(r)
        before = set(self.cache.sources)
        self.cache.sources = active                   # troca atômica: remove pausados/removidos
        if set(active) != before:
            log.info("fontes ativas: %d", len(active))

        now = time.monotonic()
        todo = [r for r in todo if self._retry_at.get(r["id"], 0) <= now]
        for i, r in enumerate(todo):
            ref = await self._resolve(r)
            if ref is not None:
                self.cache.sources[ref.chat_id] = ref
            if i < len(todo) - 1:
                await asyncio.sleep(self.cfg.join_delay_s * random.uniform(0.8, 1.5))

    # ------------------------------------------------------------- resolução
    async def _resolve(self, r: dict):
        sid = r["id"]
        parsed = parse_ref(r["input_ref"])
        if parsed.kind == "invalid":
            await self.db.update_source(sid, status="error", status_detail="link ou @usuário inválido")
            return None
        try:
            if parsed.kind == "username":
                entity = await self._open_public(parsed.value)
            else:
                entity = await self._open_invite(parsed.value)
        except errors.FloodWaitError as e:
            wait = int(getattr(e, "seconds", 60))
            self._retry_at[sid] = time.monotonic() + wait + 5
            await self.db.update_source(sid, status_detail=f"Telegram pediu espera de {wait}s; tentando de novo depois")
            log.warning("FloodWait de %ss ao resolver %s", wait, r["input_ref"])
            return None
        except errors.InviteRequestSentError:
            self._retry_at[sid] = time.monotonic() + 300
            await self.db.update_source(sid, status_detail="pedido de entrada enviado: aguardando aprovação do admin")
            return None
        except _Rejected as e:
            await self.db.update_source(sid, status="error", status_detail=str(e))
            return None
        except Exception as e:
            for exc_type, msg in _ERRORS:
                if isinstance(e, exc_type):
                    await self.db.update_source(sid, status="error", status_detail=msg)
                    return None
            if isinstance(e, ValueError):         # Telethon: "No user has X as username"
                await self.db.update_source(sid, status="error", status_detail="não encontrado")
                return None
            log.exception("erro inesperado ao resolver %s", r["input_ref"])
            self._retry_at[sid] = time.monotonic() + 120
            await self.db.update_source(sid, status_detail=f"erro temporário: {type(e).__name__}")
            return None

        chat_id = utils.get_peer_id(entity)
        if getattr(entity, "broadcast", False):
            kind = "channel"
        elif getattr(entity, "megagroup", False):
            kind = "supergroup"
        else:
            kind = "group"
        title = getattr(entity, "title", None)
        try:
            await self.db.update_source(
                sid, tg_chat_id=chat_id, title=title, kind=kind,
                username=getattr(entity, "username", None) or (parsed.value if parsed.kind == "username" else None),
                invite_hash=parsed.value if parsed.kind == "invite" else None,
                status="active", status_detail=None,
            )
        except asyncpg.UniqueViolationError:
            await self.db.update_source(sid, status="error", status_detail="grupo já cadastrado em outra linha")
            return None
        log.info("fonte ativa: %s (%s, chat_id=%s)", title, kind, chat_id)
        return SourceRef(sid, chat_id, title)

    async def _open_public(self, username: str):
        entity = await self.client.get_entity(username)
        if isinstance(entity, types.User):
            raise _Rejected("isso é um usuário/bot, não um grupo ou canal")
        if isinstance(entity, types.Channel):
            try:
                await self.client(functions.channels.GetParticipantRequest(entity, "me"))
            except errors.UserNotParticipantError:
                await self.client(functions.channels.JoinChannelRequest(entity))
        return entity

    async def _open_invite(self, invite_hash: str):
        res = await self.client(functions.messages.CheckChatInviteRequest(invite_hash))
        if isinstance(res, (types.ChatInviteAlready, types.ChatInvitePeek)):
            return res.chat
        upd = await self.client(functions.messages.ImportChatInviteRequest(invite_hash))
        chats = getattr(upd, "chats", None)
        if not chats:
            raise _Rejected("entrei, mas o Telegram não devolveu o chat; tente de novo")
        return chats[0]
