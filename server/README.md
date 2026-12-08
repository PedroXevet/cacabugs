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
