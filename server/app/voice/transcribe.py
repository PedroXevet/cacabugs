"""Voz -> texto. Whisper (OpenAI) por padrão se houver OPENAI_API_KEY; senão Gemini.

Formato do áudio: o expo-av grava .m4a (AAC) em iOS e Android; o Whisper aceita m4a.
No Gemini, prefira gravar em WAV/AAC/MP3 (audio/wav, audio/aac, audio/mpeg).
"""
from __future__ import annotations

import logging
from typing import Optional, Protocol

from app.config import Config

log = logging.getLogger(__name__)

_HINT = "Comandos em português do Brasil sobre filtros de ofertas: bloquear, avisar, notebook gamer, celular, sofá, cama, móveis."


class TranscribeError(Exception):
    pass


class Transcriber(Protocol):
    name: str

    async def transcribe(self, audio: bytes, mime: str) -> str: ...


def _ext(mime: str) -> str:
    m = (mime or "").lower()
    for key, ext in (("wav", "wav"), ("mpeg", "mp3"), ("mp3", "mp3"), ("ogg", "ogg"),
                     ("webm", "webm"), ("flac", "flac")):
        if key in m:
            return ext
    return "m4a"


class OpenAITranscriber:
    def __init__(self, api_key: str, model: str = "whisper-1") -> None:
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(api_key=api_key)
        self.model = model
        self.name = model

    async def transcribe(self, audio: bytes, mime: str) -> str:
        try:
            resp = await self._client.audio.transcriptions.create(
                model=self.model,
                file=(f"audio.{_ext(mime)}", audio, mime or "audio/m4a"),
                language="pt",
                prompt=_HINT,
            )
            return (resp.text or "").strip()
        except Exception as e:
            raise TranscribeError(f"openai: {e}") from e


class GeminiTranscriber:
    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(api_key=api_key)
        self.model = model
        self.name = model

    async def transcribe(self, audio: bytes, mime: str) -> str:
        t = self._types
        try:
            resp = await self._client.aio.models.generate_content(
                model=self.model,
                contents=[
                    t.Part.from_bytes(data=audio, mime_type=mime or "audio/mp4"),
                    "Transcreva fielmente este áudio em português do Brasil. "
                    "Responda somente com a transcrição, sem comentários.",
                ],
            )
            return (resp.text or "").strip()
        except Exception as e:
            raise TranscribeError(f"gemini: {e}") from e


def build_transcriber(cfg: Config) -> Optional[Transcriber]:
    provider = cfg.stt_provider or ("openai" if cfg.openai_api_key else "gemini")
    if provider == "openai" and cfg.openai_api_key:
        return OpenAITranscriber(cfg.openai_api_key)
    if provider == "gemini" and cfg.gemini_api_key:
        return GeminiTranscriber(cfg.gemini_api_key)
    log.warning("Sem chave para transcrição: o app só poderá enviar texto (/v1/text).")
    return None
