"""
Monitor fasce orarie Berberè (widget di prenotazione Zenchef).
Avvisa su Telegram quando una fascia (pranzo / cena) passa da
"con orari disponibili" a "nessun orario disponibile" per una data.

Setup:
  pip install playwright requests
  playwright install chromium
  python berbere_monitor.py        # da schedulare ogni 5-10 minuti (cron)
"""
import json
import os
import re
import datetime as dt
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

# ---------------- CONFIGURAZIONE ----------------
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "INSERISCI_TOKEN_BOT")      # da @BotFather
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "INSERISCI_CHAT_ID")      # da @userinfobot

# Link "PRENOTA" presi da https://www.berberepizza.it/prenota/
# Nota: "Benci" = Firenze Santa Croce (Via dei Benci 7).
# Se trovi il parametro data nell'URL del widget, sostituiscila con {date}
# (YYYY-MM-DD) e le persone con {pax}; senza segnaposto viene controllata
# solo la data mostrata di default dal widget.
LOCALI = {
    "Firenze San Frediano": "https://reservations.1001menus.com/indexv2.php?rid=349654&pid=1001&type=web&lang=it",
    "Firenze Benci (Santa Croce)": "https://reservations.1001menus.com/indexv2.php?rid=352280&pid=1001&type=web&lang=it",
    "Firenze Manifattura Tabacchi": "https://bookings.zenchef.com/results?rid=364348&pid=1001",
    "Roma Porta Pia": "https://reservations.1001menus.com/indexv2.php?rid=349649&pid=1001&type=web&lang=it",
    "Roma San Lorenzo": "https://bookings.zenchef.com/results?rid=374128&fullscreen=1&lang=it",
}
PAX = 2
GIORNI_DA_CONTROLLARE = [0, 1, 2, 3]   # oggi e i prossimi giorni
SOGLIA_CENA = 17                       # orari < 17:00 = pranzo, altrimenti cena
STATE_FILE = Path("stato_fasce.json")
# ------------------------------------------------

ORARIO = re.compile(r"\b([01]?\d|2[0-3]):[0-5]\d\b")


def notifica(testo: str) -> None:
    requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        data={"chat_id": TELEGRAM_CHAT_ID, "text": testo},
        timeout=15,
    )


def fasce_disponibili(page, url: str) -> dict:
    page.goto(url, wait_until="networkidle")
    page.wait_for_timeout(3000)  # lascia caricare gli slot
    # Prende solo gli orari mostrati come bottoni/link cliccabili
    testi = page.locator("button, a").all_inner_texts()
    orari = []
    for t in testi:
        t = t.strip()
        if ORARIO.fullmatch(t):
            orari.append(t)
    pranzo = [o for o in orari if int(o.split(":")[0]) < SOGLIA_CENA]
    cena = [o for o in orari if int(o.split(":")[0]) >= SOGLIA_CENA]
    return {"pranzo": bool(pranzo), "cena": bool(cena)}


def main() -> None:
    stato = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    nuovo = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        for nome, template in LOCALI.items():
            giorni = GIORNI_DA_CONTROLLARE if "{date}" in template else [0]
            for offset in giorni:
                data = (dt.date.today() + dt.timedelta(days=offset)).isoformat()
                url = template.format(date=data, pax=PAX)
                chiave = f"{nome}|{data}"
                try:
                    attuale = fasce_disponibili(page, url)
                except Exception as e:
                    print(f"Errore su {chiave}: {e}")
                    nuovo[chiave] = stato.get(chiave, {})  # mantieni stato vecchio
                    continue
                nuovo[chiave] = attuale
                prima = stato.get(chiave)
                if prima:
                    for fascia in ("pranzo", "cena"):
                        if prima.get(fascia) and not attuale[fascia]:
                            notifica(f"Berberè {nome}: {fascia} del {data} non più prenotabile.")
        browser.close()

    STATE_FILE.write_text(json.dumps(nuovo, indent=2))


if __name__ == "__main__":
    main()
