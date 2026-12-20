"""Kjør denne ÉN gang på din egen PC for å lage TG_SESSION til GitHub Secrets.

1. Gå til https://my.telegram.org → «API development tools» og lag en app. Noter api_id og api_hash.
2. pip install telethon
3. python lag_telegram_sesjon.py
4. Skriv inn api_id, api_hash, telefonnummer og koden Telegram sender deg.
5. Kopier den lange teksten som skrives ut, og legg den i GitHub Secrets som TG_SESSION.

Teksten gir full tilgang til Telegram-kontoen din. Ikke del den med noen, heller ikke i chat.
"""
from telethon.sessions import StringSession
from telethon.sync import TelegramClient

api_id = int(input("api_id: ").strip())
api_hash = input("api_hash: ").strip()
with TelegramClient(StringSession(), api_id, api_hash) as klient:
    print("\nInnlogget som:", klient.get_me().first_name)
    print("\nTG_SESSION (legg i GitHub Secrets, ikke del med noen):\n")
    print(klient.session.save())
    print("\nSjekker at gruppa finnes:")
    for d in klient.iter_dialogs():
        if d.name and "norsemen" in d.name.lower():
            print("  Fant:", d.name)
