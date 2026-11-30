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
    r = requests.post(
        f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage",
        data={"chat_id": TELEGRAM_CHAT_ID, "text": testo},
        timeout=15,
    )
    print("Telegram risposta:", r.status_code, r.text[:200])
    if not r.ok:
        raise SystemExit(f"ERRORE TELEGRAM {r.status_code}: {r.text[:200]}")


def notifica_foto(path: str, didascalia: str) -> None:
    try:
        with open(path, "rb") as f:
            r = requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto",
                data={"chat_id": TELEGRAM_CHAT_ID, "caption": didascalia[:200]},
                files={"photo": f},
                timeout=60,
            )
        print("Telegram foto:", r.status_code, r.text[:100])
    except Exception as e:
        print("Errore invio foto:", e)


ORARIO_ESATTO = re.compile(r"^\s*([01]?\d|2[0-3]):[0-5]\d\s*$")


def fasce_disponibili(page, url: str, foto_path=None) -> dict:
    page.goto(url, wait_until="networkidle")
    page.wait_for_timeout(7000)  # lascia caricare il widget e gli orari
    if foto_path:
        try:
            page.screenshot(path=foto_path)
        except Exception as e:
            print("Errore screenshot:", e)
    try:
        corpo = " ".join(page.inner_text("body").split())
    except Exception:
        corpo = ""
    orari = []
    frame_info = []
    # Il widget di prenotazione e' spesso dentro un iframe: cerca in tutti i frame
    for fr in page.frames:
        try:
            trovati = [
                t.strip()
                for t in fr.get_by_text(ORARIO_ESATTO).all_inner_texts()
                if ORARIO_ESATTO.match(t)
            ]
            testo = " ".join(fr.inner_text("body").split())
        except Exception:
            continue
        orari.extend(trovati)
        if fr != page.main_frame:
            frame_info.append(f"[{fr.url[:60]}] orari={len(trovati)} testo={testo[:150]}")
    pranzo = [o for o in orari if int(o.split(":")[0]) < SOGLIA_CENA]
    cena = [o for o in orari if int(o.split(":")[0]) >= SOGLIA_CENA]
    return {
        "pranzo": bool(pranzo),
        "cena": bool(cena),
        "_debug": {
            "orari": orari[:12],
            "n_frame": len(page.frames),
            "frame": frame_info[:3],
            "testo": corpo[120:520],
        },
    }


def main() -> None:
    stato = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    nuovo = {}
    riepilogo = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 1100, "height": 2200})
        manuale = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        foto = []
        for nome, template in LOCALI.items():
            giorni = GIORNI_DA_CONTROLLARE if "{date}" in template else [0]
            for offset in giorni:
                data = (dt.date.today() + dt.timedelta(days=offset)).isoformat()
                url = template.format(date=data, pax=PAX)
                chiave = f"{nome}|{data}"
                try:
                    foto_path = f"/tmp/shot_{len(foto)}.png" if manuale else None
                    attuale = fasce_disponibili(page, url, foto_path)
                    if foto_path:
                        foto.append((foto_path, f"{nome} {data}"))
                except Exception as e:
                    print(f"Errore su {chiave}: {e}")
                    riepilogo.append(f"{nome} {data}\nERRORE: {str(e)[:150]}")
                    nuovo[chiave] = stato.get(chiave, {})  # mantieni stato vecchio
                    continue
                debug = attuale.pop("_debug", {})
                nuovo[chiave] = attuale
                if os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
                    riepilogo.append(
                        f"{nome} {data}\n"
                        f"pranzo={attuale['pranzo']} cena={attuale['cena']}\n"
                        f"orari letti: {debug.get('orari')}\n"
                        f"frame: {debug.get('n_frame')}\n"
                        f"{chr(10).join(debug.get('frame', []))}\n"
                        f"testo: {debug.get('testo')}"
                    )
                prima = stato.get(chiave)
                if prima:
                    for fascia in ("pranzo", "cena"):
                        if prima.get(fascia) and not attuale[fascia]:
                            notifica(f"Berberè {nome}: {fascia} del {data} CHIUSO, non più prenotabile.")
                        elif not prima.get(fascia) and attuale[fascia]:
                            notifica(f"Berberè {nome}: {fascia} del {data} RIAPERTO, ci sono di nuovo orari.")
        browser.close()

    for percorso, didascalia in foto:
        notifica_foto(percorso, didascalia)

    if riepilogo:
        notifica(("TEST Berbere monitor (esecuzione manuale)\n\n" + "\n\n".join(riepilogo))[:4000])

    STATE_FILE.write_text(json.dumps(nuovo, indent=2))


if __name__ == "__main__":
    main()
