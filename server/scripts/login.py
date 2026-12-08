"""Gera a TG_SESSION (StringSession do Telethon). Rode UMA vez: python scripts/login.py

Vai pedir telefone, código recebido no Telegram e, se tiver, a senha de duas etapas.
A string impressa equivale a acesso TOTAL à sua conta: guarde só no .env e nunca versione.
"""
import asyncio
import os

from telethon import TelegramClient
from telethon.sessions import StringSession

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


async def main() -> None:
    api_id = int(os.getenv("TG_API_ID") or input("api_id: ").strip())
    api_hash = os.getenv("TG_API_HASH") or input("api_hash: ").strip()
    async with TelegramClient(StringSession(), api_id, api_hash) as client:   # pede telefone/código/2FA
        me = await client.get_me()
        print(f"\nLogado como: {me.first_name} (id {me.id})")
        print("\nCole no .env:\n")
        print("TG_SESSION=" + client.session.save())


if __name__ == "__main__":
    asyncio.run(main())
