"""Máquina de estados do Modo Aprendizado (lógica pura, sem I/O).

  paused ──start_learning()──▶ learning ──(relógio ou botão)──▶ hunting
                                  ▲                               │
                                  └────────start_learning()───────┘

O servidor NÃO espera o banco para virar a chave: assim que `now` passa de
`learning_ends_at`, o modo efetivo na RAM já é `hunting`. Um watcher assíncrono
(ver runtime.py) só confirma a transição no banco (finish_learning_if_due()).
"""
from __future__ import annotations

from datetime import datetime

from app.core.models import SettingsSnapshot

PAUSED, LEARNING, HUNTING = "paused", "learning", "hunting"


def effective_mode(s: SettingsSnapshot, now: datetime) -> str:
    if s.mode == LEARNING and s.learning_ends_at is not None and now >= s.learning_ends_at:
        return HUNTING
    return s.mode


def learning_is_overdue(s: SettingsSnapshot, now: datetime) -> bool:
    """True quando o banco ainda diz 'learning' mas o prazo já passou."""
    return s.mode == LEARNING and s.learning_ends_at is not None and now >= s.learning_ends_at
