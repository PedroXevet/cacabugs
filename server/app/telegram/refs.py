"""Interpreta o que você cola no app: @usuario, t.me/usuario, t.me/+HASH, joinchat/HASH."""
from __future__ import annotations

import re
from dataclasses import dataclass

_USER_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_PREFIX_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/", re.I)


@dataclass(frozen=True)
class ParsedRef:
    kind: str            # username | invite | invalid
    value: str = ""


def parse_ref(raw: str) -> ParsedRef:
    s = (raw or "").strip()
    if not s:
        return ParsedRef("invalid")
    s = _PREFIX_RE.sub("", s)
    s = s.split("?")[0].split("#")[0].strip("/")
    if s.startswith("@"):
        s = s[1:]
    if s.startswith("+") and len(s) > 4:
        return ParsedRef("invite", s[1:])
    m = re.match(r"^joinchat/([A-Za-z0-9_\-]{5,})$", s, re.I)
    if m:
        return ParsedRef("invite", m.group(1))
    if s.lower().startswith("s/"):          # t.me/s/canal (prévia web)
        s = s[2:]
    s = s.split("/")[0]                     # t.me/canal/123 -> canal
    if _USER_RE.match(s):
        return ParsedRef("username", s)
    return ParsedRef("invalid")
