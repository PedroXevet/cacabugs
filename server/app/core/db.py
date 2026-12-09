"""Acesso ao Postgres (asyncpg). Mesmos nomes de colunas do 001_schema.sql."""
from __future__ import annotations

import asyncio
import json
import logging
from decimal import Decimal
from typing import Callable, Optional

import asyncpg

from app.core.models import (
    CategoryInfo, MessageBundle, ProductRef, Rule, SettingsSnapshot, StoreInfo,
)

log = logging.getLogger(__name__)


def _dec(x: Optional[float], places: int = 2, lim: float = 999.99) -> Optional[Decimal]:
    if x is None:
        return None
    x = max(-lim, min(lim, float(x)))
    return Decimal(f"{x:.{places}f}")


class Database:
    def __init__(self, dsn: str, pool_max: int = 10) -> None:
        self.dsn = dsn
        self.pool_max = pool_max
        self.pool: asyncpg.Pool = None  # type: ignore[assignment]

    async def connect(self) -> None:
        if ":6543" in self.dsn:
            log.warning(
                "DATABASE_URL usa a porta 6543 (Transaction pooler). Isso quebra LISTEN/NOTIFY e "
                "prepared statements: use a conexão direta ou o Session pooler (porta 5432)."
            )
        self.pool = await asyncpg.create_pool(self.dsn, min_size=2, max_size=self.pool_max, command_timeout=30)

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    # ------------------------------------------------------------ loaders
    async def load_settings(self) -> SettingsSnapshot:
        r = await self.pool.fetchrow(
            """
            select a.mode, a.current_learning_id, ls.planned_end_at,
                   a.bug_threshold_pct, a.baseline_method, a.baseline_window_days,
                   a.min_samples_for_baseline, a.min_distinct_days_baseline,
                   a.vague_cheap_discount_pct, a.pix_enabled, a.pix_max_amount_cents,
                   a.pix_daily_order_limit, a.critical_alerts_enabled
              from app_settings a
              left join learning_sessions ls
                     on ls.id = a.current_learning_id and ls.ended_at is null
             where a.id
            """
        )
        if r is None:
            raise RuntimeError("app_settings vazio: rode o 001_schema.sql")
        return SettingsSnapshot(
            mode=r["mode"], learning_session_id=r["current_learning_id"],
            learning_ends_at=r["planned_end_at"],
            bug_threshold_pct=float(r["bug_threshold_pct"]), baseline_method=r["baseline_method"],
            baseline_window_days=r["baseline_window_days"], min_samples=r["min_samples_for_baseline"],
            min_distinct_days=r["min_distinct_days_baseline"],
            vague_cheap_discount_pct=float(r["vague_cheap_discount_pct"]),
            pix_enabled=r["pix_enabled"], pix_max_amount_cents=int(r["pix_max_amount_cents"]),
            pix_daily_order_limit=r["pix_daily_order_limit"],
            critical_alerts_enabled=r["critical_alerts_enabled"],
        )

    async def load_stores(self) -> list:
        rows = await self.pool.fetch(
            "select id, name, domains, pix_enabled, max_unpaid_pix_per_hour, max_unpaid_pix_per_day, is_active from stores"
        )
        return [
            StoreInfo(r["id"], tuple(r["domains"]), r["pix_enabled"], r["max_unpaid_pix_per_hour"],
                      r["max_unpaid_pix_per_day"], r["is_active"], r["name"])
            for r in rows
        ]

    async def load_categories(self) -> list:
        rows = await self.pool.fetch("select id, slug, parent_id, keywords from categories")
        return [CategoryInfo(r["id"], r["slug"], r["parent_id"], tuple(r["keywords"] or ())) for r in rows]

    async def load_rules(self) -> list:
        rows = await self.pool.fetch(
            """
            select id, rule_type, match_type, keyword, category_id, product_id::text as product_id,
                   store_id, min_discount_pct, max_price_cents, action, expires_at
              from filter_rules
             where is_active and (expires_at is null or expires_at > now())
            """
        )
        return [
            Rule(r["id"], r["rule_type"], r["match_type"], r["keyword"], r["category_id"], r["product_id"],
                 r["store_id"], float(r["min_discount_pct"]) if r["min_discount_pct"] is not None else None,
                 r["max_price_cents"], r["action"], r["expires_at"])
            for r in rows
        ]

    async def load_products(self) -> tuple:
        prods = await self.pool.fetch(
            "select id::text as id, canonical_key, canonical_name, brand, category_id, is_accessory from products"
        )
        aliases = await self.pool.fetch(
            "select product_id::text as product_id, store_id, external_id, url_hash from product_aliases"
        )
        refs = [ProductRef(r["id"], r["canonical_key"], r["canonical_name"], r["brand"], r["category_id"],
                           r["is_accessory"]) for r in prods]
        return refs, [dict(a) for a in aliases]

    async def load_price_samples(self, window_days: int, per_product: int = 200) -> list:
        rows = await self.pool.fetch(
            """
            select product_id::text as pid, extract(epoch from observed_at)::float8 as ts,
                   price_cents, store_id, exclude_from_baseline
              from (select ph.*, row_number() over (partition by product_id order by observed_at desc) rn
                      from price_history ph
                     where observed_at >= now() - make_interval(days => $1)) t
             where rn <= $2
             order by product_id, observed_at
            """,
            window_days, per_product,
        )
        return [(r["pid"], r["ts"], r["price_cents"], r["store_id"], r["exclude_from_baseline"]) for r in rows]

    async def load_sources(self) -> list:
        rows = await self.pool.fetch(
            """
            select id, input_ref, username, invite_hash, tg_chat_id, title, kind, status
              from telegram_sources where status <> 'removed' order by id
            """
        )
        return [dict(r) for r in rows]

    # ------------------------------------------------------------- escrita
    async def update_source(self, source_id: int, **fields) -> None:
        allowed = {"username", "invite_hash", "tg_chat_id", "title", "kind", "status", "status_detail"}
        cols = [k for k in fields if k in allowed]
        if not cols:
            return
        sets = ", ".join(f"{c} = ${i + 2}" for i, c in enumerate(cols))
        await self.pool.execute(
            f"update telegram_sources set {sets}, updated_at = now() where id = $1",
            source_id, *[fields[c] for c in cols],
        )

    async def bump_source_counters(self, items: list) -> None:
        """items: [(source_id, delta_messages, last_message_at)]"""
        if not items:
            return
        await self.pool.executemany(
            """update telegram_sources
                  set messages_count = messages_count + $2,
                      last_message_at = greatest(coalesce(last_message_at, $3), $3)
                where id = $1""",
            items,
        )

    async def finish_learning_if_due(self) -> bool:
        return bool(await self.pool.fetchval("select finish_learning_if_due()"))

    async def insert_alert(self, offer_id: int, kind: str, severity: str, title: str, body: str, payload: dict) -> None:
        await self.pool.execute(
            """insert into alerts (offer_id, kind, severity, title, body, payload)
               values ($1, $2, $3, $4, $5, $6::jsonb)""",
            offer_id, kind, severity, title, body, json.dumps(payload, ensure_ascii=False),
        )

    async def persist_bundle(self, b: MessageBundle) -> list:
        """Grava mensagem + produtos + atalhos + ofertas + histórico numa transação.
        Devolve os ids das ofertas, na mesma ordem de b.offers."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                for p in b.new_products:
                    await conn.execute(
                        """insert into products (id, canonical_key, canonical_name, brand, model,
                                                 category_id, attributes, is_accessory)
                           values ($1::uuid, $2, $3, $4, $5, $6, $7::jsonb, $8)
                           on conflict (canonical_key) do nothing""",
                        p.id, p.canonical_key, p.canonical_name, p.brand, p.model, p.category_id,
                        json.dumps(p.attributes, ensure_ascii=False), p.is_accessory,
                    )
                for a in b.new_aliases:
                    if a.kind == "ext":
                        await conn.execute(
                            """insert into product_aliases (product_id, store_id, external_id)
                               values ($1::uuid, $2, $3)
                               on conflict (store_id, external_id) where external_id is not null
                               do update set product_id = excluded.product_id""",
                            a.product_id, a.store_id, a.external_id,
                        )
                    else:
                        await conn.execute(
                            """insert into product_aliases (product_id, store_id, url_hash)
                               values ($1::uuid, $2, $3)
                               on conflict (url_hash) where url_hash is not null
                               do update set product_id = excluded.product_id""",
                            a.product_id, a.store_id, a.url_hash,
                        )
                raw_id = await conn.fetchval(
                    """insert into raw_messages (source_id, tg_message_id, tg_sent_at, received_at, body,
                                                 has_media, urls, regex_hits, regex_price_cents, process_status)
                       values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
                       on conflict (source_id, tg_message_id)
                       do update set process_status = excluded.process_status
                       returning id""",
                    b.source_id, b.tg_message_id, b.tg_sent_at, b.received_at, b.body, b.has_media,
                    b.urls, b.regex_hits, b.regex_price_cents, b.process_status,
                )
                ids = []
                for o in b.offers:
                    oid = await conn.fetchval(
                        """insert into offers (
                               raw_message_id, source_id, store_id, product_id, url, url_hash, title_raw,
                               price_cents, original_price_cents, item_condition, is_accessory, coupon,
                               keywords, ai_json, ai_model, ai_confidence, learning_phase, baseline_cents,
                               discount_pct, decision, decision_reason, matched_rule_id, tg_sent_at,
                               received_at, regex_done_at, ai_done_at, decided_at)
                           values ($1,$2,$3,$4::uuid,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14::jsonb,$15,$16,$17,
                                   $18,$19,$20,$21,$22,$23,$24,$25,$26,$27)
                           returning id""",
                        raw_id, o.source_id, o.store_id, o.product_id, o.url, o.url_hash, o.title_raw,
                        o.price_cents, o.original_price_cents, o.item_condition, o.is_accessory, o.coupon,
                        o.keywords, json.dumps(o.ai_json, ensure_ascii=False) if o.ai_json else None,
                        o.ai_model, _dec(o.ai_confidence, 3, 9.999), o.learning_phase, o.baseline_cents,
                        _dec(o.discount_pct), o.decision, o.decision_reason, o.matched_rule_id,
                        o.tg_sent_at, o.received_at, o.regex_done_at, o.ai_done_at, o.decided_at,
                    )
                    ids.append(oid)
                    pp = o.price_point
                    if pp is not None:
                        await conn.execute(
                            """insert into price_history (product_id, store_id, price_cents, observed_at,
                                                          offer_id, learning_phase, exclude_from_baseline)
                               values ($1::uuid, $2, $3, $4, $5, $6, $7)""",
                            pp.product_id, pp.store_id, pp.price_cents, pp.observed_at, oid,
                            pp.learning_phase, pp.exclude_from_baseline,
                        )
                        await conn.execute(
                            "update products set last_seen_at = $2 where id = $1::uuid", pp.product_id, pp.observed_at
                        )
                return ids

    # ----------------------------------------------------- LISTEN/NOTIFY
    async def listen_forever(self, channel: str, on_payload: Callable[[str], None]) -> None:
        """Mantém um LISTEN com reconexão automática."""
        while True:
            conn = None
            try:
                conn = await asyncpg.connect(self.dsn)
                await conn.add_listener(channel, lambda _c, _pid, _ch, payload: on_payload(payload))
                log.info("LISTEN %s ativo", channel)
                while True:
                    await asyncio.sleep(30)
                    await conn.execute("select 1")      # detecta conexão morta
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("LISTEN caiu (%s); reconectando em 3s", e)
            finally:
                if conn is not None:
                    try:
                        await conn.close()
                    except Exception:
                        pass
            await asyncio.sleep(3)
