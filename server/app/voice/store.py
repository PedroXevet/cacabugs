"""Gravação das instruções de voz e das regras geradas (uma transação por instrução)."""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Optional

from app.voice.rules_parser import Plan


class VoiceStore:
    def __init__(self, db) -> None:
        self.db = db

    async def active_rules(self) -> list:
        return await self.db.load_rules()

    async def save(
        self, *, transcript: str, stt_model: Optional[str], ai_model: Optional[str],
        interpretation: Optional[dict], reply: str, status: str,
        plan: Optional[Plan] = None, instruction_id: Optional[int] = None,
    ) -> tuple:
        """Cria (ou atualiza) a instrução. Se status == 'applied' e houver plano, aplica as regras
        na mesma transação. Devolve (instruction_id, regras_criadas, regras_desativadas)."""
        interp = json.dumps(interpretation, ensure_ascii=False) if interpretation is not None else None
        async with self.db.pool.acquire() as conn:
            async with conn.transaction():
                if instruction_id is None:
                    instruction_id = await conn.fetchval(
                        """insert into voice_instructions
                               (transcript, stt_model, ai_model, ai_interpretation, ai_reply, status)
                           values ($1, $2, $3, $4::jsonb, $5, $6) returning id""",
                        transcript, stt_model, ai_model, interp, reply, status,
                    )
                else:
                    await conn.execute(
                        """update voice_instructions
                              set ai_reply = $2, status = $3, ai_interpretation = coalesce($4::jsonb, ai_interpretation)
                            where id = $1""",
                        instruction_id, reply, status, interp,
                    )
                created = deactivated = 0
                if plan is not None and status == "applied":
                    if plan.deactivate:
                        res = await conn.execute(
                            """update filter_rules set is_active = false, deactivated_at = now()
                                where id = any($1::bigint[]) and is_active""",
                            plan.deactivate,
                        )
                        deactivated = int(res.split()[-1])
                    for r in plan.add:            # desativa antes de inserir (índice único das ativas)
                        await conn.execute(
                            """insert into filter_rules
                                   (instruction_id, rule_type, match_type, keyword, category_id, store_id,
                                    min_discount_pct, max_price_cents, action, expires_at, created_via, note)
                               values ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,'voice',$11)""",
                            instruction_id, r.rule_type, r.match_type, r.keyword, r.category_id, r.store_id,
                            Decimal(f"{r.min_discount_pct:.2f}") if r.min_discount_pct is not None else None,
                            r.max_price_cents, r.action, r.expires_at, r.note,
                        )
                        created += 1
                    await conn.execute(
                        "update voice_instructions set rules_created = $2, rules_deactivated = $3 where id = $1",
                        instruction_id, created, deactivated,
                    )
                return instruction_id, created, deactivated

    async def get(self, instruction_id: int) -> Optional[dict]:
        r = await self.db.pool.fetchrow(
            """select id, transcript, stt_model, ai_model, ai_interpretation::text as interp, status
                 from voice_instructions where id = $1""",
            instruction_id,
        )
        if r is None:
            return None
        d = dict(r)
        raw = d.pop("interp", None)
        d["ai_interpretation"] = json.loads(raw) if raw else None
        return d
