"""Diagnostica UMA mensagem sem rede e sem banco: por que passaria (ou não) pelo filtro rápido.

  python scripts/diagnose_message.py                      # cola a mensagem e termina com Ctrl-D (Ctrl-Z no Windows)
  python scripts/diagnose_message.py --text "Fone JBL por R$ 199,90 https://amzn.to/abc123"
  python scripts/diagnose_message.py --text "..." --url https://amzn.to/abc123   # link que estava em botão/palavra clicável
"""
import argparse
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

# Console do Windows (cp1252) não aceita ✓/✗: força UTF-8 para o script não quebrar no print.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

from app.pipeline import urls as urlmod  # noqa: E402
from app.pipeline.regex_layer import extract, find_prices, fmt_brl  # noqa: E402

# mesmos domínios do seed do 001_schema.sql
DOMAINS = {
    "amazon.com.br": "amazon", "amzn.to": "amazon", "amzn.com": "amazon", "a.co": "amazon",
    "mercadolivre.com.br": "mercadolivre", "mercadolivre.com": "mercadolivre", "meli.la": "mercadolivre",
    "shopee.com.br": "shopee", "shope.ee": "shopee",
    "kabum.com.br": "kabum", "kabum.com": "kabum",
    "terabyteshop.com.br": "terabyteshop", "terabyteshop.com": "terabyteshop",
    "pichau.com.br": "pichau", "pichau.com": "pichau",
    "magazineluiza.com.br": "magalu", "magalu.com": "magalu",
}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--text")
    ap.add_argument("--url", action="append", default=[], help="link extra (botão / palavra clicável)")
    ap.add_argument("--struck", action="append", default=[], help="trecho riscado")
    a = ap.parse_args()
    text = a.text if a.text is not None else sys.stdin.read()

    rx = extract(text, a.url, a.struck)
    print("\n== LINKS")
    infos = []
    for u in rx.urls:
        i = urlmod.analyze(u, DOMAINS)
        if i is None:
            print(f"  ✗ {u[:90]}\n      ignorado (rede social/Telegram ou página inicial)")
        else:
            infos.append(i)
            kind = f"loja={i.store_id}" if i.store_id else "host desconhecido (redirecionador) -> candidato"
            print(f"  ✓ {u[:90]}\n      {kind} | curto={i.is_short} | id={i.external_id}")

    print("\n== PREÇOS")
    for h in find_prices(text, a.struck):
        print(f"  {fmt_brl(h.cents):>14}  ({h.kind})")
    print(f"  preço escolhido: {fmt_brl(rx.price_cents) if rx.price_cents else '—'} | ambíguo={rx.ambiguous}"
          f" | antigo={fmt_brl(rx.original_price_cents) if rx.original_price_cents else '—'}")
    print(f"  palavras-chave: {rx.keywords or '—'} | cupom: {rx.coupon or '—'} | condição: {rx.condition_hint or '—'}")

    print("\n== VEREDITO")
    if not infos:
        print("  DESCARTADA [no_link]: nenhum link utilizável. Se o link estava em botão ou palavra clicável, "
              "use --url para simular; no servidor ele vem de entities/botões automaticamente.")
    elif rx.price_cents is None and not rx.mentioned_prices:
        print("  DESCARTADA [no_price]: nenhum valor em R$ na mensagem (o preço pode estar só na imagem).")
    elif len(infos) == 1 and rx.price_cents is not None and not rx.ambiguous:
        print("  PASSA. Produto já conhecido -> atalho sem IA (decide em ms); novo -> IA normaliza.")
    else:
        print("  PASSA para a IA (mensagem ambígua, sem preço único ou com vários links).")


if __name__ == "__main__":
    main()
