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
from zoneinfo import ZoneInfo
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
INVIA_FOTO = True                      # screenshot di tutti i locali nelle esecuzioni manuali
FUSO = ZoneInfo("Europe/Rome")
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


ORARIO_ESATTO = re.compile(r"^\s*([01]?\d|2[0-3])[:.h][0-5]\d\s*$")


def _corpo(page) -> str:
    try:
        return " ".join(page.inner_text("body").split())
    except Exception:
        return ""


def fasce_disponibili(page, url: str, base=None) -> dict:
    # Niente "networkidle": queste pagine non smettono mai di caricare
    page.goto(url, wait_until="domcontentloaded", timeout=60000)
    try:
        page.get_by_text("Prenotare").first.wait_for(timeout=20000)
    except Exception:
        pass
    page.wait_for_timeout(3000)

    foto = []

    def scatta(suffisso: str) -> None:
        if not base:
            return
        percorso = f"{base}_{suffisso}.png"
        try:
            page.screenshot(path=percorso)
            foto.append(percorso)
        except Exception as e:
            print("Errore screenshot:", e)

    scatta("a")
    prima = _corpo(page)
    prossima = "prossima disponibilit" in prima.lower()  # giornata senza posti

    # Gli orari compaiono solo aprendo il menu "Orario"
    try:
        page.get_by_text("Orario", exact=True).first.click(timeout=5000)
        page.wait_for_timeout(2500)
    except Exception as e:
        print("Clic su Orario non riuscito:", str(e)[:100])
    scatta("b")
    dopo = _corpo(page)

    orari = []
    for fr in page.frames:
        try:
            trovati = fr.get_by_text(ORARIO_ESATTO).all_inner_texts()
        except Exception:
            continue
        for t in trovati:
            if ORARIO_ESATTO.match(t):
                orari.append(re.sub(r"[.h]", ":", t.strip()))
    if prossima:
        orari = []
    pranzo = [o for o in orari if int(o.split(":")[0]) < SOGLIA_CENA]
    cena = [o for o in orari if int(o.split(":")[0]) >= SOGLIA_CENA]
    return {
        "pranzo": bool(pranzo),
        "cena": bool(cena),
        "ultimo_pranzo": max(pranzo, key=lambda o: (int(o.split(":")[0]), o)) if pranzo else None,
        "ultimo_cena": max(cena, key=lambda o: (int(o.split(":")[0]), o)) if cena else None,
        "_foto": foto,
        "_debug": {
            "orari": orari[:12],
            "prossima": prossima,
            "testo": dopo[200:650],
        },
    }


def main() -> None:
    stato = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    nuovo = {}
    riepilogo = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": 700, "height": 900})
        manuale = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        foto = []
        n_foto = 0
        for nome, template in LOCALI.items():
            giorni = GIORNI_DA_CONTROLLARE if "{date}" in template else [0]
            for offset in giorni:
                data = (dt.datetime.now(FUSO).date() + dt.timedelta(days=offset)).isoformat()
                url = template.format(date=data, pax=PAX)
                chiave = f"{nome}|{data}"
                try:
                    base = f"/tmp/shot_{n_foto}"
                    n_foto += 1
                    attuale = fasce_disponibili(page, url, base)
                    scatti = attuale.pop("_foto", [])
                    if manuale and INVIA_FOTO:
                        for k, pth in enumerate(scatti):
                            etichetta = "prima" if k == 0 else "dopo clic Orario"
                            foto.append((pth, f"{nome} {data} ({etichetta})"))
                except Exception as e:
                    print(f"Errore su {chiave}: {e}")
                    if manuale:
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
                        f"giornata senza posti: {debug.get('prossima')}\n"
                        f"testo: {debug.get('testo')}"
                    )
                prima = stato.get(chiave)
                if prima:
                    ora = dt.datetime.now(FUSO)
                    for fascia in ("pranzo", "cena"):
                        if prima.get(fascia) and not attuale[fascia]:
                            # Se l'ultimo orario noto era gia' passato, la fascia e'
                            # solo finita naturalmente: nessun avviso.
                            ultimo = prima.get("ultimo_" + fascia)
                            scaduta = False
                            if ultimo and data == ora.date().isoformat():
                                h, m = map(int, ultimo.split(":"))
                                scaduta = (h, m) <= (ora.hour, ora.minute)
                            if not scaduta:
                                notifica(f"Berberè {nome}: {fascia} del {data} CHIUSO, non più prenotabile.")
                                if scatti:
                                    notifica_foto(scatti[-1], f"{nome} {data} (stato attuale)")
                        elif not prima.get(fascia) and attuale[fascia]:
                            notifica(f"Berberè {nome}: {fascia} del {data} RIAPERTO, ci sono di nuovo orari.")
                            if scatti:
                                notifica_foto(scatti[-1], f"{nome} {data} (stato attuale)")
        browser.close()

    for percorso, didascalia in foto:
        notifica_foto(percorso, didascalia)

    if riepilogo:
        notifica(("TEST Berbere monitor (esecuzione manuale)\n\n" + "\n\n".join(riepilogo))[:4000])

    STATE_FILE.write_text(json.dumps(nuovo, indent=2))


if __name__ == "__main__":
    main()
