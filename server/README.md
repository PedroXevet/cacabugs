# Caça-Bugs · servidor (Fase 2)

Listener Telegram (Telethon) + pipeline Regex/IA + Modo Aprendizado + voz→regras.

## Rodando

```bash
python -m venv .venv && source .venv/bin/activate      # Python 3.11+
pip install -r requirements.txt
cp .env.example .env                                   # preencha DATABASE_URL, TG_*, chave de IA
python scripts/login.py                                # gera TG_SESSION -> cole no .env
python -m app.main
```

No SQL Editor do Supabase:

```sql
insert into telegram_sources (input_ref) values ('@canal_de_ofertas');   -- o servidor entra e ativa sozinho
select start_learning();            -- começa o relógio dos 7 dias (modo 'learning')
select start_hunting_now();         -- botão "Iniciar Caça Agora"
update telegram_sources set status = 'paused' where id = 1;    -- ou 'removed'
```

Lojas conhecidas pelo extrator saem da tabela `stores`: rode também
[`database/002_stores_expand.sql`](../database/002_stores_expand.sql) para habilitar
KaBuM!, TerabyteShop, Pichau, AliExpress, Americanas, Casas Bahia, Carrefour, Petz e cia.
Loja que não está na tabela continua sendo aceita como link candidato, mas a oferta fica
com `store_id` nulo (sem limite de Pix por loja e sem o nome da loja no alerta).

## Links encurtados e de afiliado

| situação | como é tratada | precisa de rede? |
|---|---|---|
| `amzn.to`, `meli.la`, `shope.ee`, `shp.ee` | loja pelo próprio domínio (`stores.domains`) | não |
| `awin1.com/cread.php?...&ued=<loja>`, `...&p=<loja>` | destino desembrulhado da query e reanalisado | não |
| `prf.hn`, `lomadee`, `admitad`, `linksynergy`, `viglink` | idem (destino na query ou em `destination:`) | não |
| `bit.ly`, `tidd.ly`, `encurtador.com.br`, redirecionador do canal | segue o redirect HTTP e reanalisa o destino | sim, e é opcional |

O desembrulho sem rede vive em `app/pipeline/urls.py` (`_EMBEDDED_DEST_HOSTS`).
O que exige HTTP fica em `app/pipeline/unshorten.py`, **desligado por padrão** (custa uma
requisição por link). Para ligar:

```bash
UNSHORTEN_ENABLED=1      # liga o "seguir redirect" de encurtador
UNSHORTEN_TIMEOUT_S=4    # timeout por link
UNSHORTEN_MAX_HOPS=5     # redirects máximos
EXTRA_SHORTENER_HOSTS=encurta.link,encurta.eu   # encurtador novo que aparecer no seu canal
```

Sem rede, esses links continuam válidos como candidatos: a oferta é gravada com
`store_id` nulo em vez de ser descartada.

## Como decide

`paused` ignora tudo · `learning` só coleta (grava baseline/desconto, sem alerta nem Pix) ·
`hunting` aplica: acessório/usado → bloqueios por voz → prioridades → bug (≥ `bug_threshold_pct` abaixo da baseline).
O atalho (alias) só decide negativos; todo candidato a alerta é confirmado pela IA antes.

## API de voz (app)

```bash
curl -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: audio/m4a" \
     --data-binary @fala.m4a http://127.0.0.1:8080/v1/voice
curl -H "Authorization: Bearer $API_TOKEN" -H "Content-Type: application/json" \
     -d '{"text":"não me manda mais sofá, mas notebook gamer muito barato me avisa"}' http://127.0.0.1:8080/v1/text
```

## Diagnóstico: "mensagens entram mas nenhuma oferta é gravada"

Nada é descartado em silêncio. A linha `stats` do log (a cada 60 s) traz contadores por motivo:

| contador | significado |
|---|---|
| `drop_no_link` | a mensagem não tem nenhum link utilizável (só t.me/redes sociais, ou o link não veio) |
| `drop_no_price` | nenhum valor em R$ no texto (preço só na imagem) |
| `duplicates` | mesmo link+preço repetido dentro de `DEDUP_TTL_S` |
| `fast_path` | produto já conhecido, decidido sem IA |
| `ai_calls` / `ai_no_offer` / `ai_errors` | chamadas à IA / IA não achou oferta aproveitável / falhou |

As 10 primeiras descartadas de cada motivo aparecem no log (`descartada [...]`) com texto, links e preços.
Para testar uma mensagem específica, sem rede e sem banco:

```bash
python scripts/diagnose_message.py --text "Fone JBL por R$ 199,90" --url https://amzn.to/abc123
```

## Testes (sem rede, sem pytest)

```bash
python tests/run_all.py
```

## Limites conhecidos

- Edição de mensagens no Telegram (preço alterado depois) não é reprocessada.
- Entrar em muitos grupos de uma vez gera FloodWait: o gerenciador espaça as entradas (`JOIN_DELAY_S`).
- Pix automático e push crítico entram nas Fases 3 e 4; hoje o alerta vira linha em `alerts` + log.
- Encurtador sem destino embutido só vira loja com `UNSHORTEN_ENABLED=1` (ou pela tabela `stores`,
  quando o domínio curto for da própria loja).
