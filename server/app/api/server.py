"""API HTTP mínima para o app (aba "Assistente de Voz").

  POST /v1/voice                     corpo = áudio bruto, Content-Type = mime do áudio
  POST /v1/text                      {"text": "..."}  (digitar em vez de falar)
  POST /v1/voice/{id}/confirm|reject confirma/cancela uma instrução 'pending_confirmation'
  GET  /healthz                      sem autenticação

Autenticação: `Authorization: Bearer <API_TOKEN>`. Por padrão escuta só em 127.0.0.1;
para o celular alcançar, publique via HTTPS (Caddy/nginx ou túnel Cloudflare) e NUNCA em HTTP puro.
"""
from __future__ import annotations

import hmac
import json
import logging
import time
from collections import deque
from typing import Optional

from aiohttp import web

from app.config import Config
from app.voice.rules_parser import VoiceService
from app.voice.transcribe import TranscribeError

log = logging.getLogger(__name__)

MAX_AUDIO_BYTES = 10 * 1024 * 1024
MIN_AUDIO_BYTES = 800


class _RateLimiter:
    def __init__(self, max_calls: int = 30, per_s: float = 60.0) -> None:
        self.max_calls, self.per_s = max_calls, per_s
        self._t: deque = deque()

    def allow(self) -> bool:
        now = time.monotonic()
        while self._t and now - self._t[0] > self.per_s:
            self._t.popleft()
        if len(self._t) >= self.max_calls:
            return False
        self._t.append(now)
        return True


def _json(data: dict, status: int = 200) -> web.Response:
    return web.json_response(data, status=status, dumps=lambda o: json.dumps(o, ensure_ascii=False))


def build_app(cfg: Config, voice: VoiceService) -> web.Application:
    limiter = _RateLimiter()
    token = cfg.api_token.encode()

    @web.middleware
    async def guard(request: web.Request, handler):
        if request.path == "/healthz":
            return await handler(request)
        hdr = request.headers.get("Authorization", "")
        given = hdr[7:].strip().encode() if hdr.lower().startswith("bearer ") else b""
        if not token or not hmac.compare_digest(given, token):
            return _json({"error": "unauthorized"}, 401)
        if not limiter.allow():
            return _json({"error": "muitas requisições"}, 429)
        return await handler(request)

    async def healthz(_r: web.Request) -> web.Response:
        return _json({"ok": True})

    async def post_voice(request: web.Request) -> web.Response:
        if voice.stt is None:
            return _json({"error": "transcrição não configurada; use /v1/text"}, 503)
        audio = await request.read()
        if not (MIN_AUDIO_BYTES <= len(audio) <= MAX_AUDIO_BYTES):
            return _json({"error": "áudio vazio ou grande demais (máx. 10 MB)"}, 400)
        try:
            res = await voice.handle_audio(audio, request.content_type or "audio/mp4")
        except TranscribeError as e:
            log.warning("falha na transcrição: %s", e)
            return _json({"error": "não consegui transcrever o áudio"}, 502)
        return _json(res.to_dict())

    async def post_text(request: web.Request) -> web.Response:
        try:
            body = await request.json()
            text = str(body.get("text", ""))
        except Exception:
            return _json({"error": "JSON inválido; esperado {\"text\": \"...\"}"}, 400)
        return _json((await voice.handle_text(text)).to_dict())

    def _id(request: web.Request) -> Optional[int]:
        try:
            return int(request.match_info["id"])
        except (KeyError, ValueError):
            return None

    async def confirm(request: web.Request) -> web.Response:
        iid = _id(request)
        if iid is None:
            return _json({"error": "id inválido"}, 400)
        return _json((await voice.confirm(iid)).to_dict())

    async def reject(request: web.Request) -> web.Response:
        iid = _id(request)
        if iid is None:
            return _json({"error": "id inválido"}, 400)
        return _json((await voice.reject(iid)).to_dict())

    app = web.Application(middlewares=[guard], client_max_size=MAX_AUDIO_BYTES + 1024)
    app.add_routes([
        web.get("/healthz", healthz),
        web.post("/v1/voice", post_voice),
        web.post("/v1/text", post_text),
        web.post("/v1/voice/{id}/confirm", confirm),
        web.post("/v1/voice/{id}/reject", reject),
    ])
    return app


async def start_api(cfg: Config, voice: VoiceService) -> Optional[web.AppRunner]:
    if not cfg.api_token:
        log.info("API de voz desligada (defina API_TOKEN no .env para ligar)")
        return None
    runner = web.AppRunner(build_app(cfg, voice))
    await runner.setup()
    await web.TCPSite(runner, cfg.api_host, cfg.api_port).start()
    log.info("API de voz em http://%s:%s (publique via HTTPS para o celular)", cfg.api_host, cfg.api_port)
    return runner
