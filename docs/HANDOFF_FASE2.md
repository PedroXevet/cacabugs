# HANDOFF — endurecer a Fase 2 (ingestão → extração → decisão)

Documento para o próximo agente. **Não comece a Fase 3 (Playwright/Pix) antes de fechar os itens P0–P2.**
Todo o contexto abaixo foi verificado no código desta pasta, não é suposição.

---

## 1. Estado atual do repositório

- Repo: `PedroXevet/cacabugs` (branch `main`), deploy Render `srv-dcc77enlk1mc738t1cj0`. Python 3.12.
- `server/tests/run_all.py` → **69 testes passando** (runner próprio, sem pytest):
  `python server/tests/run_all.py`
- Módulos já prontos e testados:

| arquivo | responsabilidade |
|---|---|
| `server/app/main.py` | monta tudo (`Database`, `Cache`, `Processor`, `TelegramListener`, `SourceManager`, `VoiceService`) |
| `server/app/core/{cache,db,models,persist,runtime,modes,metrics}.py` | cache RAM, asyncpg + LISTEN/NOTIFY, fila de gravação, relógios |
| `server/app/pipeline/regex_layer.py` | camada 1: links, preços, cupom, condição, keywords (sem I/O) |
| `server/app/pipeline/urls.py` | loja, canônica, `url_hash`, `external_id`, encurtador/afiliado |
| `server/app/pipeline/unshorten.py` | segue redirect HTTP de encurtador (**desligado por padrão**) |
| `server/app/pipeline/{ai_layer,ai_types,normalize,decision,processor}.py` | IA, normalização de produto, decisão pura, orquestração |
| `server/app/telegram/{client,entities,refs,sources}.py` | Telethon, links de entities/botões, canais dinâmicos |
| `server/app/voice/{transcribe,rules_parser,store}.py` + `server/app/api/server.py` | voz → regras e API aiohttp |
| `server/scripts/diagnose_message.py` | testa UMA mensagem sem rede/banco (`--text`, `--url`, `--struck`) |

### O que já foi endurecido nesta rodada (não refaça)

- Catálogo de lojas: **42 lojas / 63 domínios** na tabela `stores` (ver `database/002_stores_expand.sql`).
- `urls.py`: `external_id` para Amazon/ML/Shopee/AliExpress/Magalu/Americanas/Submarino/KaBuM!/Terabyte/Pichau;
  domínio mais específico vence; canônica remove afiliado/tracking.
- `urls.py`: desembrulho **sem HTTP** de rede de afiliado com destino embutido
  (`awin1` `ued`/`p`, `prf.hn` `destination:`, `linksynergy` `murl`, `admitad` `ulp`, viglink, lomadee).
- `unshorten.py` + `UNSHORTEN_ENABLED` (off por padrão): segue redirect de `bit.ly`/`tidd.ly`/`shope.ee`.
- Alerta usa `stores.name` ("em KaBuM!") via `Processor._store_label`.
- Repo não versiona mais `__pycache__` (`.gitignore`).

### Variáveis de ambiente relevantes

```
DATABASE_URL TG_API_ID TG_API_HASH TG_SESSION
AI_PROVIDER AI_MODEL GEMINI_API_KEY OPENAI_API_KEY AI_TIMEOUT_S AI_CONCURRENCY
STT_PROVIDER API_TOKEN API_HOST API_PORT
EXTRA_SHORTENER_HOSTS   UNSHORTEN_ENABLED   UNSHORTEN_TIMEOUT_S   UNSHORTEN_MAX_HOPS
STORE_ALL_RAW   DEDUP_TTL_S   PRICE_POINT_INTERVAL_S   ALIAS_MIN_CONFIDENCE
```

### Fatos do schema (descobertos em produção, não invente colunas)

- `stores` → `id, name (NOT NULL), domains, pix_enabled, max_unpaid_pix_per_hour,
  max_unpaid_pix_per_day, <?>='unknown', <?>=null, is_active, <timestamp>`.
- `offers` aceita `store_id` nulo (link sem loja reconhecida é gravado assim).
- Baseline: `ProductIndex`/`PriceIndex` espelham `price_history`; produto confiável exige
  `min_samples_for_baseline = 5` amostras em `min_distinct_days_baseline = 2` dias distintos
  (`app_settings`). Ponto ≥ `bug_threshold_pct` abaixo da mediana entra no histórico
  **fora** da baseline.

---

## 2. Regras do projeto (valem para todo PR)

1. **Não mexa no schema** nesta fase. Se precisar de coluna/tabela nova, entregue um
   `database/00X_*.sql` idempotente + explique como rodar. Nada de `alter table` escondido no código.
2. **Não ligue Pix** (`stores.pix_enabled` fica `false`), nem crie pedido. Fase 3 não começou.
3. **Testes sem rede**: `tests/run_all.py` não pode abrir socket. Provedor de IA, encurtador e
   Telethon entram por fake/mock. Método de rede que falta, teste a **regra** (função pura).
4. **Não invente domínio de loja no código**: a fonte é a tabela `stores` (FK em `offers`).
5. `UNSHORTEN_ENABLED` continua **off** por padrão; `store_all_raw` continua **off** por padrão.
6. Português do Brasil em log/mensagem; comentário explica o *porquê*, não o *o quê*.
7. Windows PowerShell 5.1 é o terminal do dono: nada de bash, `&&` ou heredoc; JSON com aspas escapadas.
8. Cada item entregue com teste que **falha antes e passa depois**.

---

## 3. Backlog priorizado

### P0 — Preço que existe só na imagem (maior ganho de recall)

Problema: canal de oferta manda foto/print com o preço dentro da imagem. Hoje `IncomingMessage.has_media`
é registrado e **nunca usado**; sem preço no texto a mensagem morre em `drop_no_price`.

Fazer:
- `telegram/client.py`: quando houver `msg.photo`/`msg.document` (imagem) e **nenhum** preço no texto,
  baixar os bytes (limite ~3 MB, `download_media`) e mandar para o pipeline.
- `IncomingMessage`: campo novo opcional `image: Optional[bytes] = None` (default, não quebra chamadas).
- `ai_layer.py`: novo método `extract_from_image(image, caption, urls, categories)` no `AIProvider`
  (Gemini aceita `Part.from_bytes`; OpenAI `image_url` base64). Saída **igual** a `AIResult`.
- `processor.py`: se `ai` não for `None` e houver imagem, tentar a visão **antes** do `drop_no_price`;
  em falha, cai no comportamento atual (descarta). Nunca inventar preço: `price_reliable=false` se incerto.
- Contador `vision_calls` / `vision_offers` no `Metrics`.

Aceite:
- Teste com `FakeAI` que só responde à imagem: mensagem sem texto-preço + link de loja gera oferta.
- Teste de falha da visão: comportamento antigo (drop) preservado, sem exceção vazando.
- Sem rede em teste; imagem de exemplo em bytes falsos (`b"\xff\xd8..."`).

### P1 — Não perder oferta quando a IA falha/cai

Problema: `_ai_flow` engole a exceção, marca `process_status='error'` e, se `store_all_raw=false`,
a mensagem **não é gravada**: oferta some sem rastro.

Fazer:
- Persistir `raw_messages` **sempre** que houver link de loja + preço (mesmo com IA fora), com
  `process_status='error'` e `store_all_raw` respeitado para o resto.
- Fila de reparse em RAM com backoff (`asyncio` task, limite de tentativas e TTL):
  ao recuperar a IA, reprocessar a mensagem (ids: `source_id, tg_message_id`) com uma flag
  `reparse=True` que pula o dedup (usar chave `dedup|reparse`).
- Contador `ai_recovered`.

Aceite:
- Teste: IA falha 2× e volta na 3ª → oferta aparece uma única vez (`offers` sem duplicata).
- Teste: TTL estourado descarta a mensagem da fila e incrementa `ai_reparse_expired`.

### P2 — Mensagem editada (preço corrigido no grupo)

Problema: canal publica errado e edita minutos depois; o Telethon só escuta `NewMessage`.
Hoje a edição nunca é reingerida.

Fazer:
- `telegram/client.py`: handler `MessageEdited` (mesmo filtro `cache.sources`), reaproveitando
  `IncomingMessage` com um campo `edited=True`.
- `MessageBundle`/persistência: `raw_messages` já faz upsert por `(source_id, tg_message_id)`;
  garantir que a nova oferta substitui a anterior sem duplicar `price_history`
  (chave de dedup inclui `edited` → permitir 1 reprocessamento por edição).
- Contador `edited_messages`.

Aceite:
- Teste: mesma mensagem com preço 199 → 149 gera preço novo no histórico e não duplica oferta antiga.
- Teste: edição sem mudança de preço não gera segunda oferta (dedup).

### P3 — Observabilidade de descarte (barato e destrava todo o resto)

- `stats_loop` (60 s) já loga contadores; incluir `unshortener.stats` (`resolved/failed/skipped`)
  e `dropped_*` no mesmo JSON.
- `drop_no_price`/`drop_no_link`: logar as 10 primeiras com `source_id` e trecho (já existe parcialmente);
  garantir que `store_all_raw=true` durante calibração grave `raw_messages` de tudo.
- Métrica `store_missing` (link aceito com `store_id is None`): é o termômetro de encurtador não resolvido.

Aceite: teste puro do `Metrics.snapshot()` com os campos novos; resto é log.

### P4 — Precisão do extrator (pequenos, com teste cada)

1. `urls.py` — Pichau: `^/([a-z0-9][a-z0-9\-]{8,})(?:/|$)` casa **página de categoria**
   (`pichau.com.br/placas-de-video`). Exigir slug de produto (≥ 2 hífens ou sufixo alfanumérico do SKU)
   e teste negativo com categoria.
2. `regex_layer.py` — cupom com hífen (`CUPOM SAVE-20`) e preço sem centavos sem `R$` (`por 1299`).
   Teste os dois; não deixar `1299` virar preço quando for número de parcela (`12x 1299`).
3. `urls.py` — `store_for_host` já escolhe o domínio mais específico: cobrir com teste
   `s.click.aliexpress.com` → `aliexpress` e `produto.mercadolivre.com.br` → `mercadolivre`.
4. `unshorten.py` — cache TTL por URL (dict com `(url → (final, expira_em))`) e `User-Agent` de
   navegador no GET (vários encurtadores devolvem 403 para `aiohttp` puro). Teste da regra de cache
   com clock falso; sem rede.

### P5 — Qualidade do baseline (investigação, pode virar ajuste)

Sintoma em produção: sessão de aprendizado com `products_mapped=3`, `offers_collected=51`,
`reliable_products=0`. Suspeita: normalização fragmentando o mesmo produto em vários `canonical_key`
(cada fragmento fica abaixo do mínimo de 5 amostras).

Fazer: script `server/scripts/audit_products.py` (só leitura) que lista, por produto, amostras e dias
distintos, e sugere pares com similaridade ≥ 0,8 que **não** foram fundidos (`normalize.similarity`).
Se confirmar fragmentação, ajustar `VARIANT_WORDS`/`key_tokens`, nunca relaxar a trava de fusão
(tokens numéricos e variantes têm que bater).

Aceite: relatório impresso + teste de regressão com 2 nomes reais do canal que deveriam dar a mesma chave.

---

## 4. Fora de escopo agora

Fase 3 (Playwright/Pix: pool de browsers, adapter Mercado Livre/Amazon, Pix copia-e-cola, print do pedido)
só depois de P0–P2 fechados. Motivo: Pix com ingestão que perde preço-de-imagem e mensagem editada
dispara pedido no preço errado.

## 5. Como entregar

1. Plano curto (5 linhas) antes de codar, para o dono validar a ordem.
2. Um item por vez: código + teste + `python server/tests/run_all.py` verde (mínimo 69 passando).
3. Se precisar de SQL novo: arquivo `database/00X_*.sql` idempotente, com `select` de conferência.
4. No relatório final: o que mudou por arquivo, qual teste cobre, o que **não** foi possível testar sem rede.
