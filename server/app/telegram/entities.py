"""Links escondidos e preço riscado de uma mensagem do Telegram (sem importar o Telethon).

Canais de oferta quase nunca escrevem o link cru: ele vem em palavra clicável
(MessageEntityTextUrl), em botão inline ("COMPRAR") ou só na prévia da página.
Cada fonte é lida isoladamente: se uma falhar, as outras continuam valendo.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def _url_of(obj) -> str:
    u = getattr(obj, "url", None)
    return u.strip() if isinstance(u, str) else ""


def collect_links_and_strikes(msg) -> tuple:
    """Devolve (urls_extras, trechos_riscados)."""
    urls: list = []
    struck: list = []

    # 1) palavras clicáveis: a URL está no próprio atributo da entidade (sem offsets)
    try:
        for ent in getattr(msg, "entities", None) or []:
            u = _url_of(ent)
            if u:
                urls.append(u)
    except Exception as e:
        log.debug("falha lendo entities: %r", e)

    # 2) botões inline
    try:
        markup = getattr(msg, "reply_markup", None)
        for row in getattr(markup, "rows", None) or []:
            for button in getattr(row, "buttons", None) or []:
                u = _url_of(button)
                if u:
                    urls.append(u)
    except Exception as e:
        log.debug("falha lendo botões: %r", e)

    # 3) prévia da página (último recurso)
    try:
        webpage = getattr(getattr(msg, "media", None), "webpage", None)
        u = _url_of(webpage)
        if u:
            urls.append(u)
    except Exception as e:
        log.debug("falha lendo prévia: %r", e)

    # 4) preço antigo (texto riscado). Usa offsets UTF-16, então fica separado: se falhar,
    #    os links acima NÃO se perdem.
    try:
        for ent, inner in msg.get_entities_text():
            if type(ent).__name__ == "MessageEntityStrike" and inner:
                struck.append(inner)
    except Exception as e:
        log.debug("falha lendo trechos riscados: %r", e)

    return urls, struck
