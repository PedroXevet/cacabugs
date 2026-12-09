"""Configuração via variáveis de ambiente (.env)."""
from __future__ import annotations

import os
from dataclasses import dataclass


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "sim", "on")


def _req(name: str) -> str:
    v = os.getenv(name, "").strip()
    if not v:
        raise RuntimeError(f"Variável obrigatória ausente: {name} (veja .env.example)")
    return v


def _num(name: str, default: float) -> float:
    v = os.getenv(name)
    return float(v) if v not in (None, "") else default


@dataclass(frozen=True)
class Config:
    database_url: str
    tg_api_id: int
    tg_api_hash: str
    tg_session: str

    ai_provider: str = "gemini"            # gemini | openai
    ai_model: str = "gemini-2.5-flash"
    gemini_api_key: str = ""
    openai_api_key: str = ""
    ai_timeout_s: float = 4.0
    ai_concurrency: int = 8

    alias_min_confidence: float = 0.75     # confiança mínima da IA para gravar atalho (alias)
    dedup_ttl_s: int = 600                 # mesmo link+preço em vários grupos conta 1 vez
    price_point_interval_s: int = 6 * 3600 # reposta o mesmo preço no histórico só após este tempo
    store_all_raw: bool = False            # grava também mensagens sem link/preço
    prime_dialogs: bool = True             # get_dialogs() no boot (aquece o cache de entidades)
    join_delay_s: float = 10.0             # pausa entre entradas em grupos (anti-flood)
    persist_workers: int = 4
    extra_shortener_hosts: tuple = ()
    unshorten_enabled: bool = False        # segue redirect HTTP de encurtador (custa 1 request/link)
    unshorten_timeout_s: float = 4.0
    unshorten_max_hops: int = 5
    log_level: str = "INFO"

    # voz -> regras (API HTTP usada pelo app)
    stt_provider: str = ""                 # "" = automático | gemini | openai
    api_token: str = ""                    # vazio = API desligada
    api_host: str = "127.0.0.1"            # 127.0.0.1 = só local; exponha via HTTPS (proxy/túnel)
    api_port: int = 8080

    @classmethod
    def from_env(cls) -> "Config":
        try:
            from dotenv import load_dotenv

            load_dotenv()
        except ImportError:
            pass

        provider = os.getenv("AI_PROVIDER", "gemini").strip().lower()
        if provider not in ("gemini", "openai"):
            raise RuntimeError("AI_PROVIDER deve ser 'gemini' ou 'openai'")
        stt = os.getenv("STT_PROVIDER", "").strip().lower()
        if stt not in ("", "gemini", "openai"):
            raise RuntimeError("STT_PROVIDER deve ser vazio, 'gemini' ou 'openai'")
        default_model = "gemini-2.5-flash" if provider == "gemini" else "gpt-4o-mini"
        extra = tuple(
            h.strip().lower()
            for h in os.getenv("EXTRA_SHORTENER_HOSTS", "").split(",")
            if h.strip()
        )
        return cls(
            database_url=_req("DATABASE_URL"),
            tg_api_id=int(_req("TG_API_ID")),
            tg_api_hash=_req("TG_API_HASH"),
            tg_session=_req("TG_SESSION"),
            ai_provider=provider,
            ai_model=os.getenv("AI_MODEL", "").strip() or default_model,
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            ai_timeout_s=_num("AI_TIMEOUT_S", 4.0),
            ai_concurrency=int(_num("AI_CONCURRENCY", 8)),
            alias_min_confidence=_num("ALIAS_MIN_CONFIDENCE", 0.75),
            dedup_ttl_s=int(_num("DEDUP_TTL_S", 600)),
            price_point_interval_s=int(_num("PRICE_POINT_INTERVAL_S", 6 * 3600)),
            store_all_raw=_bool("STORE_ALL_RAW", False),
            prime_dialogs=_bool("PRIME_DIALOGS", True),
            join_delay_s=_num("JOIN_DELAY_S", 10.0),
            persist_workers=int(_num("PERSIST_WORKERS", 4)),
            extra_shortener_hosts=extra,
            unshorten_enabled=_bool("UNSHORTEN_ENABLED", False),
            unshorten_timeout_s=_num("UNSHORTEN_TIMEOUT_S", 4.0),
            unshorten_max_hops=int(_num("UNSHORTEN_MAX_HOPS", 5)),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
            stt_provider=stt,
            api_token=os.getenv("API_TOKEN", "").strip(),
            api_host=os.getenv("API_HOST", "127.0.0.1").strip(),
            api_port=int(_num("API_PORT", 8080)),
        )
