#!/usr/bin/env python3
"""
MTG Spike Tool – alles in einem:
  * Spikes (heute + Verlauf 30 Tage + 7-Tage-Ansicht)
  * Hype: Spoiler-Radar, Turnierdaten, YouTube-Erwähnungen
  * Kandidaten (US-Preis steigt, Cardmarket hinkt hinterher, geschätzter Gewinn >= 3 EUR)
  * CM-Spikes (Spikes direkt aus Cardmarket-Preisen, mit US-Vergleich)
  * Daten für Watchlist (prices.json)
Läuft 1x täglich über GitHub Actions. Datenquelle: Scryfall (USD = TCGplayer, EUR = Cardmarket-Trend),
dazu der offizielle Cardmarket-Preis-Führer (Durchschnitt der Verkäufe gestern / 7 / 30 Tage).
"""
import datetime as dt
import gzip
import html
import json
import os
import re
import xml.etree.ElementTree as ET

import ijson
import requests

# ------------------------- Einstellungen -------------------------
RARITIES = {"uncommon", "rare", "mythic"}  # Uncommons, Rares, Mythics (Reserved List: alle Seltenheiten)
MIN_PRICE_USD = 3.0             # Preis nach Spike mindestens $3
MIN_CHANGE = 0.20               # mindestens +20 %
RL_MIN_PRICE_USD = 10.0         # Reserved List: Preis mind. $10
RL_MIN_CHANGE = 0.10            # Reserved List: Tages-Spike ab +10 % ...
RL_MIN_ABS_USD = 10.0           # ... oder ab +$10
RL_WEEK_EXTRA = 0.10            # Reserved List: 7 Tage mind. 10 Prozentpunkte über dem RL-Schnitt
RL_HOLD = 0.90                  # Spike "bestätigt", wenn der Preis am Folgetag noch mind. 90 % hält
HOLD_DAYS = 3                   # Spike "hält", wenn der US-Preis mind. 3 Tage lang ...
HOLD_MIN = 0.80                 # ... jeden Tag bei mind. 80 % des Spike-Preises bleibt -> Ampel Rot wird Gelb
CM_LAG_FACTOR = 3.0             # "CM hinkt stark hinterher": US-Preis (in EUR) mind. 3x so hoch wie die CM-Verkäufe
CM_FOLLOW = 0.20                # "CM zieht schon nach": Verkäufe 7 Tage mind. 20 % über dem 30-Tage-Schnitt
HOLD_LOOKBACK = 14              # haltende Spikes bis 14 Tage zurück dürfen in die Kandidaten
HISTORY_DAYS = 8                # so viele Tage Preis-Schnappschüsse aufheben
SPIKELOG_DAYS = 90              # Spike-Verlauf wird 90 Tage aufbewahrt (für die Ergebnis-Auswertung)
LOG_SHOW_DAYS = 30              # ... auf der Webseite werden davon die letzten 30 Tage gezeigt
OUTCOME_DAYS = (7, 14, 30)      # Ergebnis-Archiv: Preise X Tage nach dem Spike festhalten
CM_FEE = 0.05                   # Cardmarket-Verkaufsgebühr (ca. 5 %)
SHIP_LOW_EUR = 1.50             # Versand beim Einkauf, Karte unter der Grenze (normaler Brief, Pauschale)
SHIP_HIGH_EUR = 5.00            # Versand ab der Grenze (Einschreiben, ab 25 EUR Pflicht; Pauschale, leicht aufgerundet)
SHIP_LIMIT_EUR = 25.0           # ab diesem Kartenpreis gilt der teure Versand
PACK_EUR = 0.50                 # Verpackung beim eigenen Verkauf (Hülle, Toploader, Kuvert) pro Karte
MIN_PROFIT_EUR = 3.0            # Kandidat erst ab 3 EUR geschätztem Netto-Gewinn
BUY_MARKUP = 0.15               # Einkauf realistisch: Cardmarket-Trend + 15 % (Englisch/EX+, Verkäuferland, Zoll)
# Erwarteter Cardmarket-Preis: EU-Preis VOR dem Spike x (1 + US-Anstieg) – jede Karte mit ihrem eigenen EU/US-Verhältnis
STAPLE_RANK = 2000              # "Staple": EDHREC-Rang bis 2.000 (nur Abzeichen/Filter, zählt nicht für die Ampel)
# CM-Spikes: Spikes direkt aus den Cardmarket-Preisen (Trend, EUR)
CM_MIN_EUR = 3.0                # Cardmarket-Preis nach Spike mind. 3 EUR
CM_MIN_CHANGE = 0.20            # mind. +20 %
CM_RL_MIN_EUR = 10.0            # Reserved List: mind. 10 EUR ...
CM_RL_MIN_CHANGE = 0.10         # ... und +10 % ...
CM_RL_MIN_ABS = 10.0            # ... oder +10 EUR
CM_US_CONFIRM = 0.10            # US zieht mit, wenn dort im gleichen Zeitraum mind. +10 %
CM_US_FLAT = 0.03               # US gilt als "ruhig" bis +3 %
CM_HOLD = 0.90                  # Spike hält, wenn der CM-Preis am Folgetag noch mind. 90 % hat
CM_LOG_DAYS = 30                # CM-Spike-Verlauf: 30 Tage
CM_WEEK_MAX = 300               # 7-Tage-Ansicht: höchstens so viele Karten
# Dauerläufer: Karten, deren Cardmarket-Preis über ~90 Tage stetig steigt (Daten: MTGJSON, CM-Trend + TCGplayer)
DL_MIN_EUR = 5.0                # Cardmarket-Preis heute mind. 5 EUR (feiner filtern auf der Webseite)
DL_MIN_CHANGE = 0.10            # CM heute mind. +10 % gegenüber vor 90 Tagen (feiner filtern auf der Webseite)
DL_MAX_DROP = 0.15              # zwischendurch nie mehr als 15 % unter dem bisherigen Höchststand
DL_MAX_JUMP = 0.50              # kein einzelner Tagessprung, der mehr als die Hälfte des Anstiegs ausmacht
DL_US_UP = 0.10                 # Ampel grün: US im gleichen Zeitraum mind. +10 %
DL_US_DOWN = -0.10              # Ampel rot: US im gleichen Zeitraum -10 % oder schlechter
DL_OUTCOME_DAYS = (30, 60, 90)  # Dauerläufer-Bilanz: Ergebnis nach 30/60/90 Tagen
DL_LOG_KEEP = 200               # gemerkte Dauerläufer 200 Tage aufheben
WEEKLY_MIN = 5.0                # Wochen-Schnappschuss: Karten mit einem Preis ab 5 (USD oder EUR)
WEEKLY_KEEP_DAYS = 800          # Wochen-Schnappschüsse gut 2 Jahre aufheben
# Reprint-Lücke (langfristige Kandidaten, 1–2 Jahre halten): Staple wurde günstig nachgedruckt
RG_MAX_AGE_DAYS = 365           # neuester Druck höchstens 12 Monate alt
RG_TYPES = {"masters", "commander", "masterpiece"}   # Masters-Set, Commander-Deck (Precon), Bonusblatt
RG_SKIP_TYPES = {"promo", "funny", "memorabilia", "token", "alchemy", "minigame", "treasure_chest",
                 "box", "vanguard", "planechase", "archenemy"}   # zählen weder als neuer noch als alter Druck
RG_SKIP_SETS = {"plst"}         # "The List" (Scryfall führt sie als Masters) – kein echter Nachdruck
RG_SPECIAL_FX = {"showcase", "extendedart", "etched", "inverted", "shatteredglass", "fullart"}
RG_MIN_EUR = 5.0                # neuer Druck kostet mind. 5 EUR
RG_MAX_GAP = 0.70               # neuer Druck höchstens 70 % der älteren Drucke (Mittelwert/Median)
RG_TARGET = 0.70                # Zielpreis = 70 % der älteren Drucke
RG_MIN_PROFIT = 3.0             # geschätzter Gewinn (ohne Versand) mind. 3 EUR
RG_RANK = 5000                  # EDHREC-Rang höchstens 5.000 ...
RG_RANK_SAFE = 1000             # ... ab 1.000 Abzeichen "weniger gespielt"
RG_RECENT_DAYS = 730            # Nachdruck in den 2 Jahren davor -> Abzeichen "schon öfter nachgedruckt"
RG_COLLECTOR_GAP = 0.25         # Lücke riesig (neu unter 25 %) -> alte Drucke sind wohl Sammlerware
RG_OUTCOME_DAYS = (182, 365, 730)   # Bilanz nach 6 / 12 / 24 Monaten
RG_LOG_KEEP = 800               # gemerkte Karten gut 2 Jahre aufheben
# Top-Kaufideen (Übersicht für das Gewerbe): nur Gründe, die sich in den eigenen Bilanzen bewähren
TOP_MAX = 20                    # höchstens 20 Karten
TOP_PER_SRC = 8                 # höchstens 8 pro Grund (Mischung)
TOP_MIN_EUR = 5.0               # nur Karten ab 5 EUR (Verkaufsziel des Users)
TOP_MIN_N = 10                  # ein Grund braucht mind. 10 Ergebnisse ...
TOP_MIN_WIN = 0.40              # ... und mind. 40 % davon mit Gewinn (und Gewinn-Median nicht im Minus), sonst fliegt er raus
TOP_WATCH = 12                  # zusätzlich bis zu 12 Karten "nur beobachten" (Gründe noch nicht bewährt)
# Spoiler-Radar: neue Sets (Vorschau/gerade erschienen) -> gehäufte Kreaturtypen/Mechaniken -> ältere passende Karten
SR_RECENT_DAYS = int(os.environ.get("SR_RECENT_DAYS") or 30)            # Sets, die höchstens 3 Wochen draußen sind oder noch kommen
SR_SET_TYPES = {"expansion", "core", "masters", "draft_innovation", "commander"}
SR_SKIP_TYPES = {"token", "memorabilia", "funny", "alchemy", "minigame", "vanguard", "treasure_chest"}
SR_MIN_NEW = 3                  # Typ/Mechanik kommt auf mind. 3 neuen Karten vor ...
SR_MIN_LIFT = 4.0               # ... und mind. 4x so oft wie im Durchschnitt aller Karten (Kreaturtypen)
SR_MIN_LIFT_MECH = 8.0          # Mechaniken: mind. 8x so oft (sonst z. B. jede Landfall-Karte)
SR_MIN_PAYOFF = 5               # Kreaturtyp zählt nur, wenn mind. 5 ältere Karten ihn im Regeltext belohnen
SR_MIN_SET = 6                  # Set braucht mind. 6 neue Karten (früh in der Vorschau-Zeit reicht das)
SR_SKIP_SETS = {"plst", "mb2", "sld"}
SR_BASE_MIN = 5                 # es gibt mind. 5 ältere Karten damit (sonst ganz neue Mechanik)
SR_BASE_MAX = 600               # ... aber höchstens 600 (sonst zu allgemein, z. B. Human, Flying)
SR_MIN_EUR = 3.0                # ältere Karte kostet auf Cardmarket mind. 3 EUR
SR_RANK = 15000                 # und wird in Commander gespielt (EDHREC-Platz bis 15.000)
SR_PER_THEME = 25               # höchstens 25 Karten pro Thema (die meistgespielten)
SR_RISEN = 0.10                 # ab +10 % seit dem Spoiler gilt die Karte als "schon gestiegen"
SR_OUTCOME_DAYS = (7, 30, 90)   # Bilanz nach 7 / 30 / 90 Tagen
SR_LOG_KEEP = 200
SR_STOP = {"aura", "equipment", "vehicle", "saga", "plains", "island", "swamp", "mountain", "forest",
           "human", "soldier", "wizard", "warrior", "cleric", "rogue", "shaman", "knight"}
SF_MAX_AGE_DAYS = 365           # "Set fällt noch": nur Sets, die höchstens 12 Monate draußen sind
SF_MIN_EUR = 2.0                # nur Karten, die vor 30 Tagen auf Cardmarket mind. 2 EUR kosteten (kein Kleinkram)
SF_MIN_N = 8                    # Set braucht mind. 8 solche Karten
SF_FALL = -0.05                 # Set "fällt noch", wenn der Cardmarket-Preis im Mittel (Median) in 30 Tagen um mind. 5 % fiel
SEALED_KEEP_DAYS = 400          # Display-Preise gut 1 Jahr aufheben (nur gespeichert, noch nicht angezeigt)
LOOK_MIN_EUR = 3.0              # Kartensuche: Zusatzdaten (Verlauf, CM-Verkäufe) für Karten ab ca. 3 EUR (CM oder US umgerechnet)
MJ = "https://mtgjson.com/api/v5/"
STORE = "store"                 # wird im Branch "daten" aufbewahrt
SITE = "site"                   # wird als Webseite veröffentlicht
UA = {"User-Agent": "MTGSpikeTool/2.0", "Accept": "application/json"}

# YouTube: neueste Videos dieser Kanäle werden täglich nach Kartennamen durchsucht.
# Eintragen als @Handle (wie in der YouTube-Adresse) oder als Kanal-ID (beginnt mit UC).
YT_CHANNELS = [
    "@MTGGoldfish",
    "@TolarianCommunityCollege",
    "@commandcast",                  # The Command Zone
    "UCTp-iVOtTrKau0skmfZlo5Q",      # Alpha Investments (MTG-Finanz)
    "UC8ZGymAvfP97qJabgqUkz4A",      # Magic: The Gathering (offiziell, Vorschauen/Spoiler)
    "@tcgplayerofficial",            # TCGplayer (alter Kanal ist jetzt "TCGplayer Archive")
    "@sbmtg",                        # Strictly Better MtG
    "@jimdavismtg",                  # Jim Davis
    "@BoshNRoll",
    "@MTGMOXMAN",                    # MTG MOX MAN (Name geschätzt – Kanalliste im Tab prüfen)
    "UCXHeKSasBxxFIDTFSnvPWyw",      # Heroes and Legends MTG (@HeroesandLegendsMTG1)
    "@VintageMagic",                 # Vintage Magic / Daniel Chang (Name geschätzt)
    "@MagicAids",                    # Magic Aids (Name geschätzt)
]
TN_FORMATS = ["standard", "pioneer", "modern", "legacy", "vintage"]   # MTGGoldfish Format-Staples
TN_LABEL = {"standard": "Standard", "pioneer": "Pioneer", "modern": "Modern", "legacy": "Legacy",
            "vintage": "Vintage", "cedh": "cEDH"}
TN_UP = 5.0                     # Signal: Anteil der Decks mind. +5 Prozentpunkte in ~14 Tagen ...
TN_NEW = 10.0                   # ... oder neu in den Top 50 mit mind. 10 % der Decks
TN_KEEP = 100                   # Turnierdaten 100 Tage aufheben
YT_DAYS = 7                     # Erwähnungen der letzten 7 Tage zählen
YT_STALE_DAYS = 30              # Kanal ohne neues Video seit so vielen Tagen -> Hinweis im Tab
YT_DESC_CHARS = 400             # nur den Anfang der Videobeschreibung durchsuchen (weniger Fehltreffer)
# -----------------------------------------------------------------


def load(path, default):
    try:
        opener = gzip.open if path.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, obj, gz=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    opener = gzip.open if gz else open
    with opener(path, "wt", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def num(x):
    try:
        v = round(float(x), 2)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def pct(new, old):
    if not new or not old:
        return None
    return round((new - old) / old, 3)


def get_fx():
    for url in ("https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR",
                "https://api.frankfurter.app/latest?from=USD&to=EUR"):
        try:
            r = requests.get(url, headers=UA, timeout=20)
            r.raise_for_status()
            return float(r.json()["rates"]["EUR"])
        except Exception:
            pass
    return 0.86  # Notfall-Wert


def download_bulk(path="cards.json"):
    r = requests.get("https://api.scryfall.com/bulk-data", headers=UA, timeout=60)
    print("Scryfall-Antwort:", r.status_code)
    r.raise_for_status()
    entries = r.json().get("data", [])
    entry = next((e for e in entries if e.get("type") == "default_cards"), None)
    if entry is None:
        raise SystemExit("Scryfall: Eintrag default_cards fehlt. Typen: " + str([e.get("type") for e in entries]))

    def find_url(obj):
        for k, v in obj.items():
            if "download" in k and isinstance(v, str) and v.startswith("http"):
                return v
        return None

    url = find_url(entry)
    if not url and entry.get("uri"):  # Detailseite des Eintrags nachladen
        url = find_url(requests.get(entry["uri"], headers=UA, timeout=60).json())
    if not url:
        raise SystemExit("Scryfall: Download-Link nicht gefunden. Eintrag: " + json.dumps(entry)[:800])
    print("Lade Kartendatei:", url)
    with requests.get(url, headers=UA, stream=True, timeout=900) as r:
        r.raise_for_status()
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return path


def cm_guide():
    """Offizieller Cardmarket-Preis-Führer (täglich neu). Fehler -> leer, dann nur Scryfall."""
    try:
        if os.environ.get("CM_GUIDE_FILE"):   # nur zum Testen: Datei statt Download
            pg = load(os.environ["CM_GUIDE_FILE"], {})
            return {x["idProduct"]: x for x in pg.get("priceGuides", [])}
        r = requests.get("https://downloads.s3.cardmarket.com/productCatalog/priceGuide/price_guide_1.json",
                         headers=UA, timeout=300)
        r.raise_for_status()
        pg = r.json()
        g = {x["idProduct"]: x for x in pg.get("priceGuides", []) if x.get("idProduct")}
        print(f"Cardmarket-Preis-Führer: {len(g)} Einträge, Stand {pg.get('createdAt')}")
        return g
    except Exception as ex:
        print("Cardmarket-Preis-Führer nicht geladen (nur Scryfall):", ex)
        return {}


def cm_list(name):
    """Cardmarket-Produktliste (products_singles_1 / products_nonsingles_1). Fehler -> []."""
    try:
        r = requests.get(f"https://downloads.s3.cardmarket.com/productCatalog/productList/{name}_1.json",
                         headers=UA, timeout=300)
        r.raise_for_status()
        js = r.json()
        items = js.get("products") or next((v for v in js.values() if isinstance(v, list)), [])
        print(f"Cardmarket-Produktliste {name}: {len(items)} Einträge; Felder: {sorted(items[0])[:12] if items else '-'}")
        return items
    except Exception as ex:
        print(f"Cardmarket-Produktliste {name} nicht geladen:", ex)
        return []


SEALED_RE = re.compile(r"booster (box|display)|display", re.I)
SEALED_SKIP = re.compile(r"\bcase\b|bundle|prerelease|starter|deck|kit|sleeve|tin\b|blister|empty|leer", re.I)


def sealed_prices(guide, cards, today):
    """Speichert täglich den Cardmarket-Trend aller Booster-Displays (nur sammeln, noch keine Anzeige).
    Später prüfen wir damit, ob billige/fallende Displays (= viel geöffnet) etwas über die Kartenpreise verraten.
    Datei: {"p": {idProduct: {"n": Name, "e": idExpansion, "s": Set-Name, "c": Kategorie, "t": {Datum: Trend}}}}"""
    path = f"{STORE}/sealed.json.gz"
    data = load(path, {"p": {}})
    if not guide:
        return
    try:
        ns = cm_list("products_nonsingles")
        if not ns:
            return
        # idExpansion -> Set-Name über die Einzelkarten (Scryfall kennt die Cardmarket-Produkt-ID jeder Karte)
        cm2set = {c["cmid"]: c["s"] for c in cards.values() if c.get("cmid")}
        votes = {}
        for x in cm_list("products_singles"):
            sname = cm2set.get(x.get("idProduct"))
            if sname and x.get("idExpansion"):
                v = votes.setdefault(x["idExpansion"], {})
                v[sname] = v.get(sname, 0) + 1
        exp2set = {k: max(v, key=v.get) for k, v in votes.items()}
        n_new = n_price = 0
        for x in ns:
            nm = x.get("name") or ""
            cat = x.get("categoryName") or ""
            if not SEALED_RE.search(nm + " " + cat) or SEALED_SKIP.search(nm):
                continue
            pid = x.get("idProduct")
            g = guide.get(pid)
            tr = num((g or {}).get("trend")) or num((g or {}).get("avg7"))
            if not pid or not tr:
                continue
            e = data["p"].setdefault(str(pid), {"t": {}})
            if not e.get("n"):
                n_new += 1
            e.update({"n": nm, "e": x.get("idExpansion"), "s": exp2set.get(x.get("idExpansion")), "c": cat})
            e["t"][today] = tr
            n_price += 1
        cut = (dt.date.fromisoformat(today) - dt.timedelta(days=SEALED_KEEP_DAYS)).isoformat()
        for e in data["p"].values():
            e["t"] = {d: v for d, v in e["t"].items() if d >= cut}
        data["p"] = {k: e for k, e in data["p"].items() if e["t"]}
        save(path, data, gz=True)
        print(f"Display-Preise gespeichert: {n_price} heute ({n_new} neu), {sum(1 for e in data['p'].values() if e.get('s'))} "
              f"mit Set zugeordnet, {len(exp2set)} Cardmarket-Erweiterungen erkannt")
    except Exception as ex:   # darf das restliche Tool nie stoppen
        print("Display-Preise übersprungen:", ex)


def cm_sales(g, foil, has_foil_us):
    """Durchschnitt der Verkäufe [gestern, 7 Tage, 30 Tage] für Normal oder Foil – oder None."""
    if not g or (foil and not has_foil_us):
        return None   # Foil-Werte nur, wenn es die Karte wirklich als Foil gibt
    sfx = "-foil" if foil else ""
    vals = [num(g.get(k + sfx)) for k in ("avg1", "avg7", "avg30")]
    return vals if any(vals) else None


def look_stats(row, today):
    """Kurzfassung des 90-Tage-Verlaufs für die Kartensuche: je Preisart (c/cf = CM-Trend, u/uf = US)
    [vor 30 Tagen, vor 90 Tagen] und bei CM zusätzlich [Höchstwert 90 Tage, Wochenwerte für die Kurve]."""
    t = dt.date.fromisoformat(today)
    day = lambda n: (t - dt.timedelta(days=n)).isoformat()
    out = {}
    for k in ("c", "cf", "u", "uf"):
        s = row.get(k)
        if not s:
            continue
        first = min(s)
        v30 = value_at(s, day(30)) if first <= day(27) else None
        v90 = value_at(s, day(90)) if first <= day(85) else None
        x = [v30, v90]
        if k in ("c", "cf"):
            vals = [v for d, v in s.items() if d >= day(90)]
            weeks = [value_at(s, day(n)) for n in range(91, -1, -7)]
            x += [max(vals) if vals else None, [w for w in weeks if w]]
        if any(v is not None and v != [] for v in x):
            out[k] = x
    return out


def set_trend_add(acc, card, series, today):
    """Merkt sich für "Set fällt noch" die 30/60-Tage-Veränderung des Cardmarket-Preises (Non-Foil) einer Karte."""
    rd = card.get("rd")
    if not rd or not series or rd > today:
        return
    t = dt.date.fromisoformat(today)
    if (t - dt.date.fromisoformat(rd)).days > SF_MAX_AGE_DAYS:
        return
    ds = sorted(series)
    if ds[-1] < (t - dt.timedelta(days=3)).isoformat():
        return
    p0 = series[ds[-1]]
    p30 = value_at(series, (t - dt.timedelta(days=30)).isoformat())
    p60 = value_at(series, (t - dt.timedelta(days=60)).isoformat())
    if not p0 or not p30 or p30 < SF_MIN_EUR:
        return
    a = acc.setdefault(card.get("s") or "?", {"c30": [], "c60": [], "rd": rd})
    a["rd"] = min(a["rd"], rd)
    a["c30"].append(p0 / p30 - 1)
    if p60 and p60 >= SF_MIN_EUR:
        a["c60"].append(p0 / p60 - 1)


def set_trends(acc):
    """{Set-Name: {"m30", "m60", "n", "rd"}} für junge Sets; "Set fällt noch" entscheidet die Webseite (SF_FALL)."""
    out = {}
    for name, a in acc.items():
        if len(a["c30"]) >= SF_MIN_N:
            out[name] = {"m30": round(median(a["c30"]), 3),
                         "m60": round(median(a["c60"]), 3) if len(a["c60"]) >= SF_MIN_N else None,
                         "n": len(a["c30"]), "rd": a["rd"]}
    return out


def mj_series(cards, today, keep=(), look_ids=None, look_out=None, set_acc=None):
    """MTGJSON-Preise der letzten ~90 Tage, nur für Dauerläufer: {scryfall_id: {"c","cf","u","uf": {datum: preis}}}
    c/cf = Cardmarket-Trend (EUR) normal/Foil, u/uf = TCGplayer (USD). Fehler -> {} (Tab bleibt dann leer).
    look_ids/look_out: für diese Karten zusätzlich die Kurzfassung (look_stats) in look_out ablegen (Kartensuche)."""
    import csv, io, lzma
    look_ids = look_ids or set()
    if look_out is None:
        look_out = {}
    if os.environ.get("MJ_FILE"):   # nur zum Testen: fertige Datei statt Download
        rows = load(os.environ["MJ_FILE"], {})
        for sid, row in rows.items():
            if set_acc is not None and sid in cards:
                set_trend_add(set_acc, cards[sid], row.get("c"), today)
            if sid in look_ids:
                look_out[sid] = look_stats(row, today)
        return {sid: row for sid, row in rows.items() if sid in cards and (sid in keep
                or any(steady_riser(row[k], today) for k in ("c", "cf") if k in row))}
    try:
        r = requests.get(MJ + "csv/cardIdentifiers.csv.gz", headers=UA, timeout=300)
        r.raise_for_status()
        raw = r.content
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        ids = {}
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8"))):
            if row.get("scryfallId") in cards:
                ids[row["uuid"]] = row["scryfallId"]
        out, n = {}, 0
        with requests.get(MJ + "AllPrices.json.xz", headers=UA, stream=True, timeout=900) as r:
            r.raise_for_status()
            r.raw.decode_content = True
            for uuid, v in ijson.kvitems(lzma.open(r.raw), "data", use_float=True):
                sid = ids.get(uuid)
                if not sid:
                    continue
                paper = v.get("paper") or {}
                cm = (paper.get("cardmarket") or {}).get("retail") or {}
                tc = (paper.get("tcgplayer") or {}).get("retail") or {}
                row = {k: {d: round(p, 2) for d, p in s.items() if p}
                       for k, s in (("c", cm.get("normal")), ("cf", cm.get("foil")),
                                    ("u", tc.get("normal")), ("uf", tc.get("foil"))) if s}
                n += 1
                if set_acc is not None:
                    try:
                        set_trend_add(set_acc, cards[sid], row.get("c"), today)
                    except Exception:
                        pass
                if sid in look_ids:
                    try:
                        look_out[sid] = look_stats(row, today)
                    except Exception:
                        pass
                if sid in keep or any(steady_riser(row[k], today) for k in ("c", "cf") if k in row):
                    out[sid] = row   # nur Treffer (und Reprint-Lücke-Karten) aufheben, sonst zu viel Speicher
        print(f"MTGJSON: {n} Karten mit Preisverlauf, {len(out)} Dauerläufer-Karten")
        return out
    except Exception as ex:
        print("MTGJSON nicht geladen (Dauerläufer übersprungen):", ex)
        return {}


def value_at(series, day):
    """Letzter Preis an oder vor dem Datum 'day' (oder None)."""
    ks = [d for d in series if d <= day]
    return series[max(ks)] if ks else None


def steady_riser(series, today):
    """Prüft, ob ein Preis über ~90 Tage stetig steigt. Ergebnis: dict mit Werten oder None."""
    t = dt.date.fromisoformat(today)
    day = lambda n: (t - dt.timedelta(days=n)).isoformat()
    ds = sorted(d for d in series if d >= day(90))
    if not ds or ds[0] > day(85) or ds[-1] < day(3):   # zu wenig Verlauf oder veraltet
        return None
    p0, p90 = series[ds[-1]], series[ds[0]]
    p60, p30 = value_at(series, day(60)), value_at(series, day(30))
    if not (p0 and p90 and p60 and p30) or p0 < DL_MIN_EUR:
        return None
    ch = p0 / p90 - 1
    if ch < DL_MIN_CHANGE or not (p90 < p60 < p30 < p0):
        return None
    vals = [series[d] for d in ds]
    peak, drop = vals[0], 0.0
    for v in vals:
        peak = max(peak, v)
        drop = min(drop, v / peak - 1)
    jump = max((b - a for a, b in zip(vals, vals[1:])), default=0)
    if drop < -DL_MAX_DROP or jump > DL_MAX_JUMP * (p0 - p90):
        return None
    weeks = [value_at(series, day(n)) for n in range(91, -1, -7)]   # Wochenwerte für die kleine Kurve
    return {"p90": p90, "p60": p60, "p30": p30, "p0": p0, "ch": round(ch, 3), "dd": round(drop, 3),
            "w": [w for w in weeks if w]}


def no_sales(g, foil):
    """True, wenn die Karte im CM-Preis-Führer steht, aber in den letzten 7 Tagen keinen Verkauf hatte."""
    return bool(g) and not num(g.get("avg7-foil" if foil else "avg7"))


def cm_link(url):
    """Cardmarket-Link mit Filter: Englisch, Zustand ab Excellent."""
    if not url:
        return None
    return url + ("&" if "?" in url else "?") + "language=1&minCondition=3"


def iter_cards(path):
    """Liest die Scryfall-Datei: egal ob gepackt (.gz) oder nicht,
    als große Liste ([...]) oder eine Karte pro Zeile (JSON Lines)."""
    with open(path, "rb") as raw:
        gz = raw.read(2) == b"\x1f\x8b"
    opener = gzip.open if gz else open
    with opener(path, "rb") as f:
        first = f.read(64).lstrip()[:1]
    with opener(path, "rb") as f:
        if first == b"[":
            yield from ijson.items(f, "item", use_float=True)
        else:
            for line in f:
                line = line.strip().rstrip(b",")
                if line and line not in (b"[", b"]"):
                    yield json.loads(line)


SETNAMES = {}   # Set-Kürzel -> Set-Name (für die Listen-Prüfung, site/names.json)


def parse(path, today=None):
    """Liest alle Karten. Zusätzlich (für den Spoiler-Radar): Regeltext/Typen aller Karten (oinfo)
    und die Karten neuer bzw. noch nicht erschienener Sets (spoil)."""
    cards, snap, by_oracle, meta = {}, {}, {}, {}
    oinfo, spoil = {}, []
    recent = ((dt.date.fromisoformat(today) - dt.timedelta(days=SR_RECENT_DAYS)).isoformat() if today else None)
    if True:
        for c in iter_cards(path):
            if c.get("lang") == "en" and not c.get("digital") and c.get("oracle_id") and c.get("set_type") not in SR_SKIP_TYPES:
                o, rd0 = c["oracle_id"], c.get("released_at") or "9999"
                if c.get("set") and c.get("set_type") not in ("promo", "memorabilia", "token"):
                    SETNAMES.setdefault(c["set"], c.get("set_name") or "")
                if o not in oinfo:
                    faces = c.get("card_faces") or [c]
                    txt = "\n".join(f.get("oracle_text") or "" for f in faces) or c.get("oracle_text") or ""
                    oinfo[o] = [c.get("type_line") or "", txt.lower(), tuple(c.get("keywords") or ()), rd0, c.get("name")]
                elif rd0 < oinfo[o][3]:
                    oinfo[o][3] = rd0   # Erstdruck merken
                if recent and rd0 >= recent and c.get("set_type") in SR_SET_TYPES and c.get("set") not in SR_SKIP_SETS:
                    sn = re.sub(r"\s+(Commander|Commander Decks)$", "", c.get("set_name") or "")
                    spoil.append({"k": sn, "set": c.get("set"), "rd": rd0, "o": o, "n": c.get("name"),
                                  "pv": (c.get("preview") or {}).get("previewed_at")})
            rl = bool(c.get("reserved"))
            if c.get("lang") != "en" or c.get("digital") or (c.get("rarity") not in RARITIES and not rl):
                continue
            p = c.get("prices") or {}
            usd, usdf, eur, eurf = (num(p.get(k)) for k in ("usd", "usd_foil", "eur", "eur_foil"))
            if not any((usd, usdf, eur, eurf)):
                continue
            rank = c.get("edhrec_rank")
            snap[c["id"]] = [usd, usdf, eur, eurf, rank]
            faces = c.get("card_faces") or [{}]
            img = (c.get("image_uris") or {}).get("small") or (faces[0].get("image_uris") or {}).get("small")
            oid = c.get("oracle_id") or c["id"]
            cards[c["id"]] = {
                "n": c.get("name"), "s": c.get("set_name"), "r": c.get("rarity", "?")[0].upper(),
                "o": oid, "sf": c.get("scryfall_uri"), "rl": 1 if rl else 0,
                "cm": cm_link((c.get("purchase_uris") or {}).get("cardmarket")),
                "ed": (c.get("related_uris") or {}).get("edhrec"), "img": img,
                "rd": c.get("released_at"),   # Erscheinungsdatum dieser Druckversion
                "cmid": c.get("cardmarket_id"),
            }
            by_oracle.setdefault(oid, []).append(c["id"])
            # für die Reprint-Lücke: Set-Kürzel, Set-Art, Sonderversion (Promo, randlos, Showcase …)
            special = bool(c.get("promo") or c.get("border_color") == "borderless" or c.get("full_art")
                           or c.get("variation") or RG_SPECIAL_FX & set(c.get("frame_effects") or []))
            meta[c["id"]] = (c.get("set"), c.get("set_type"), special)
    return cards, snap, by_oracle, meta, oinfo, spoil


# ------------------------- YouTube -------------------------
YT_NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
         "m": "http://search.yahoo.com/mrss/"}
YT_HDR = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
          "Accept-Language": "en-US,en;q=0.8", "Cookie": "CONSENT=YES+1; SOCS=CAI"}


YT_ID_PATTERNS = (r"feeds/videos\.xml\?channel_id=(UC[\w-]{22})", r'"externalId":"(UC[\w-]{22})"',
                  r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[\w-]{22})"',
                  r'itemprop="identifier" content="(UC[\w-]{22})"', r'"browseId":"(UC[\w-]{22})"',
                  r'"channelId":"(UC[\w-]{22})"')


def yt_resolve(handle, cache):
    """@Handle -> Kanal-ID (UC...). Ergebnis wird gespeichert, damit es nur einmal nachgeschaut wird.
    Probiert mehrere Seiten des Kanals, weil YouTube nicht immer dieselbe Seite ausliefert."""
    if handle.startswith("UC"):
        return handle
    if cache.get(handle):
        return cache[handle]
    for suffix in ("", "/videos", "/about"):
        try:
            r = requests.get("https://www.youtube.com/" + handle + suffix, headers=YT_HDR, timeout=30)
        except Exception as ex:
            print(f"YouTube {handle}{suffix}: nicht erreichbar ({ex})")
            continue
        if r.status_code == 404:
            print(f"YouTube {handle}: Kanal existiert nicht (404) – Handle prüfen")
            return None
        for pat in YT_ID_PATTERNS:
            m = re.search(pat, r.text)
            if m:
                cache[handle] = m.group(1)
                return m.group(1)
        print(f"YouTube {handle}{suffix}: keine Kanal-ID gefunden (Status {r.status_code})")
    return None


def yt_videos(channel_id):
    r = requests.get("https://www.youtube.com/feeds/videos.xml?channel_id=" + channel_id,
                     headers=YT_HDR, timeout=30)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ch = root.findtext("a:title", "", YT_NS)
    out = []
    for e in root.findall("a:entry", YT_NS):
        vid = e.findtext("yt:videoId", "", YT_NS)
        desc = e.findtext("m:group/m:description", "", YT_NS) or ""
        out.append({"v": vid, "t": e.findtext("a:title", "", YT_NS), "ch": ch,
                    "d": (e.findtext("a:published", "", YT_NS) or "")[:10],
                    "txt": desc[:YT_DESC_CHARS]})
    return out


def yt_videos_api(channel_id, key):
    """Wie yt_videos, aber über die offizielle YouTube-Schnittstelle (mit Schlüssel): bis zu 50 neueste Videos
    statt 15 – wichtig für Kanäle, die viele Videos pro Woche hochladen."""
    r = requests.get("https://www.googleapis.com/youtube/v3/playlistItems",
                     params={"part": "snippet", "playlistId": "UU" + channel_id[2:], "maxResults": 50, "key": key},
                     headers=UA, timeout=30)
    r.raise_for_status()
    out = []
    for it in r.json().get("items", []):
        sn = it.get("snippet") or {}
        out.append({"v": (sn.get("resourceId") or {}).get("videoId", ""), "t": sn.get("title", ""),
                    "ch": sn.get("channelTitle", ""), "d": (sn.get("publishedAt") or "")[:10],
                    "txt": (sn.get("description") or "")[:YT_DESC_CHARS]})
    return out


def name_index(names):
    """Kartennamen nach erstem Wort sortiert, damit die Suche im Text schnell geht."""
    idx = {}
    for n in names:
        n = n.split(" // ")[0].strip()
        if not n or not n[0].isupper():
            continue
        if " " not in n and len(n) < 8:   # kurze Einwort-Namen (z. B. "Opt") ergeben zu viele Fehltreffer
            continue
        idx.setdefault(n.split(" ")[0].rstrip(",:"), set()).add(n)
    return {k: sorted(v, key=len, reverse=True) for k, v in idx.items()}


def find_names(text, idx):
    found = set()
    text = text.replace("\u2019", "'")  # typografisches Apostroph vereinheitlichen
    for m in re.finditer(r"[A-Z][\w'\-]*", text):
        for n in idx.get(m.group(0).rstrip(",:"), ()):
            end = m.start() + len(n)
            if text.startswith(n, m.start()) and (end == len(text) or not text[end].isalnum()):
                found.add(n)
                break
    return found


def youtube(names, today):
    """Sammelt Videos der Kanäle und zählt, in wie vielen Videos (7 Tage) eine Karte erwähnt wird."""
    store = load(f"{STORE}/yt.json", {})
    cache, videos = store.get("ids", {}), store.get("videos", {})
    ok, bad, chans = [], [], []
    key, api_ok = os.environ.get("YT_API_KEY", "").strip(), 0
    for h in YT_CHANNELS:
        cid = yt_resolve(h, cache)
        if not cid:
            bad.append(h)
            continue
        try:
            vids = None
            if key:
                try:
                    vids = yt_videos_api(cid, key)
                    api_ok += 1
                except Exception as ex:
                    print(f"YouTube-Schnittstelle {h}: {ex} – nehme den normalen Feed")
            if vids is None:
                vids = yt_videos(cid)
            for v in vids:
                if v["v"]:
                    videos[v["v"]] = v
            ok.append(h)
            # Kontrolle: welcher Kanal steckt wirklich dahinter, wann kam das letzte Video?
            last = max((v["d"] for v in vids if v.get("d")), default="")
            age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(last)).days if last else None
            chans.append({"h": h, "n": vids[0]["ch"] if vids else "", "last": last, "age": age,
                          "stale": age is None or age > YT_STALE_DAYS})
        except Exception as ex:
            print(f"YouTube {h}: Video-Liste nicht ladbar ({ex})")
            cache.pop(h, None)   # gespeicherte ID evtl. veraltet -> beim nächsten Lauf neu suchen
            bad.append(h)
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=YT_DAYS)).isoformat()
    videos = {k: v for k, v in videos.items() if v.get("d", "") >= cutoff}
    idx = name_index(names)
    hits = {}
    for v in sorted(videos.values(), key=lambda v: v["d"], reverse=True):
        for n in find_names(v["t"] + "\n" + v.get("txt", ""), idx):
            hits.setdefault(n, []).append({"t": v["t"], "u": "https://www.youtube.com/watch?v=" + v["v"],
                                           "ch": v["ch"], "d": v["d"]})
    save(f"{STORE}/yt.json", {"ids": cache, "videos": videos})
    print(f"YouTube: {len(ok)} Kanäle ok, nicht erreichbar: {bad or '-'}; {len(videos)} Videos, {len(hits)} Karten erwähnt"
          f"{f' (Schlüssel: {api_ok} Kanäle über die Schnittstelle)' if key else ' (ohne Schlüssel)'}")
    for c in chans:
        if c["stale"]:
            print(f"YouTube {c['h']} ({c['n']}): kein Video seit {c['age']} Tagen")
    return hits, {"ok": ok, "bad": bad, "videos": len(videos), "chans": chans, "stale_days": YT_STALE_DAYS,
                  "api": bool(key), "api_ok": api_ok}


# ------------------------- Turnierdaten -------------------------
def goldfish_staples(fmt):
    """MTGGoldfish Format-Staples: die 50 meistgespielten Karten eines Formats mit Anteil der Decks in %."""
    r = requests.get(f"https://www.mtggoldfish.com/format-staples/{fmt}/full/all", headers=YT_HDR, timeout=60)
    r.raise_for_status()
    out = {}
    for tr in r.text.split("<tr")[1:]:
        m = re.search(r'data-card-id="([^"]+)"', tr)
        p = re.search(r">\s*(\d+(?:\.\d+)?)\s*%\s*<", tr)
        if m and p:
            name = re.sub(r"\s*<[^>]*>|\s*\[[^\]]*\]", "", html.unescape(m.group(1))).strip()
            out.setdefault(name, float(p.group(1)))
    return out


def edhtop16_staples():
    """EDHTop16 (cEDH-Turniere): Spielrate jeder Staple-Karte über das letzte Jahr (in %)."""
    r = requests.get("https://edhtop16.com/staples", headers=YT_HDR, timeout=90)
    r.raise_for_status()
    out = {}
    for m in re.finditer(r'"name":"((?:[^"\\]|\\.)+)"', r.text):
        p = re.search(r'"playRateLastYear":([\d.eE+-]+)', r.text[m.end():m.end() + 300])
        if p and m.group(1)[:1].isupper():   # nur Kartennamen (keine Technik-Felder wie "imageUrls")
            try:
                out.setdefault(json.loads('"' + m.group(1) + '"'), float(p.group(1)))
            except ValueError:
                pass
    if out and max(out.values()) <= 1.0:   # als Anteil (0,08) geliefert -> in Prozent umrechnen
        out = {k: round(v * 100, 2) for k, v in out.items()}
    return out


def tournaments(today):
    """Sammelt täglich die Turnier-Spielraten (cEDH + Konstruiert-Formate) und meldet Karten, die zulegen.
    Signal Formate: Anteil der Decks mind. +TN_UP Prozentpunkte gegenüber vor ~14 Tagen (oder neu in den Top 50
    mit mind. TN_NEW %). Signal cEDH (nur Jahreswert verfügbar): mind. +1 Punkt UND +20 % gegenüber vor ~30 Tagen."""
    store = load(f"{STORE}/tourn.json", {})
    day = {}
    for fmt in TN_FORMATS:
        try:
            day[fmt] = goldfish_staples(fmt)
        except Exception as ex:
            print(f"Turnierdaten {fmt}: nicht geladen ({ex})")
    try:
        day["cedh"] = edhtop16_staples()
    except Exception as ex:
        print(f"Turnierdaten cEDH: nicht geladen ({ex})")
    store[today] = {k: v for k, v in day.items() if v}
    t = dt.date.fromisoformat(today)
    store = {d: v for d, v in store.items() if (t - dt.date.fromisoformat(d)).days <= TN_KEEP}
    save(f"{STORE}/tourn.json", store)
    print("Turnierdaten: " + ", ".join(f"{TN_LABEL[k]} {len(v)}" for k, v in store[today].items())
          + f" Karten ({len(store)} Tage gesammelt)")

    def old_day(fmt, back, min_back):
        ds = [d for d in store if d < today and fmt in store[d]
              and (t - dt.date.fromisoformat(d)).days >= min_back]
        if not ds:
            return None, None
        target = (t - dt.timedelta(days=back)).isoformat()
        d = min(ds, key=lambda d: abs((dt.date.fromisoformat(d) - dt.date.fromisoformat(target)).days))
        return d, store[d][fmt]

    sig = {}
    for fmt, now in store[today].items():
        if fmt == "cedh":
            d, old = old_day(fmt, 30, 21)
            if not old:
                continue
            for n, v in now.items():
                o = old.get(n)
                if o is not None and v - o >= 1.0 and v >= o * 1.2:
                    sig.setdefault(n, []).append({"f": TN_LABEL[fmt], "now": v, "old": o, "d": d})
        else:
            d, old = old_day(fmt, 14, 7)
            if not old:
                continue
            for n, v in now.items():
                o = old.get(n)
                if (o is not None and v - o >= TN_UP) or (o is None and v >= TN_NEW):
                    sig.setdefault(n, []).append({"f": TN_LABEL[fmt], "now": v, "old": o, "d": d})
    first = min(store) if store else today
    return sig, {"days": len(store), "from": first,
                 "n": {TN_LABEL[k]: len(v) for k, v in store[today].items()},
                 "top": {TN_LABEL[k]: sorted(v.items(), key=lambda kv: -kv[1])[:10] for k, v in store[today].items()}}


def pick_base(hist, today, days_back):
    """Schnappschuss, der am nächsten an 'vor X Tagen' liegt (aber vor heute)."""
    dates = sorted(d for d in hist if d < today)
    if not dates:
        return None, {}
    if days_back == 1:
        return dates[-1], hist[dates[-1]]
    target = (dt.date.fromisoformat(today) - dt.timedelta(days=days_back)).isoformat()
    best = min(dates, key=lambda d: abs((dt.date.fromisoformat(d) - dt.date.fromisoformat(target)).days))
    return best, hist[best]


def is_spike(new, old, rl):
    if not new or not old:
        return False
    if rl:
        return new >= RL_MIN_PRICE_USD and ((new - old) / old >= RL_MIN_CHANGE or new - old >= RL_MIN_ABS_USD)
    return new >= MIN_PRICE_USD and (new - old) / old >= MIN_CHANGE


def is_cm_spike(new, old, rl):
    if not new or not old:
        return False
    if rl:
        return new >= CM_RL_MIN_EUR and ((new - old) / old >= CM_RL_MIN_CHANGE or new - old >= CM_RL_MIN_ABS)
    return new >= CM_MIN_EUR and (new - old) / old >= CM_MIN_CHANGE


def ship_for(price):
    return SHIP_HIGH_EUR if price >= SHIP_LIMIT_EUR else SHIP_LOW_EUR


def estimate(eur_now, eur_old, usd_new, usd_old, fx, normal=None):
    """Gewinn-Schätzung: (erwarteter CM-Preis, Einkaufspreis, Versand, Gewinn) oder Nones.
    normal = Cardmarket-Normalpreis (Verkäufe 30 Tage Ø); fehlt er, zählt der Trend vor dem Spike."""
    eur_old = normal or eur_old
    if not (eur_now and eur_old and usd_new and usd_old):
        return None, None, None, None
    target = eur_old * usd_new / usd_old
    # Deckel: Cardmarket steigt nicht über das US-Niveau (in EUR) – außer es lag schon vorher darüber
    target = round(min(target, max(eur_old, usd_new * fx)), 2)
    buy = round(eur_now * (1 + BUY_MARKUP), 2)
    ship = ship_for(buy)
    return target, buy, ship, round(target * (1 - CM_FEE) - PACK_EUR - ship - buy, 2)


def median(vals):
    vals = sorted(vals)
    if not vals:
        return None
    m = len(vals) // 2
    return vals[m] if len(vals) % 2 else (vals[m - 1] + vals[m]) / 2


def reprint_gap(cards, snap, meta, by_oracle, guide, today):
    """Langfristige Kandidaten: Commander-Staple wurde in den letzten 12 Monaten günstig nachgedruckt
    (Masters, Commander-Deck oder Bonusblatt), der neue Druck kostet deutlich weniger als die älteren."""
    t = dt.date.fromisoformat(today)
    out = []
    for oid, ids in by_oracle.items():
        prints = [i for i in ids if meta[i][1] not in RG_SKIP_TYPES and meta[i][0] not in RG_SKIP_SETS
                  and cards[i]["rd"] and cards[i]["rd"] <= today]
        if not prints:
            continue
        newest_rd = max(cards[i]["rd"] for i in prints)
        age = (t - dt.date.fromisoformat(newest_rd)).days
        if age > RG_MAX_AGE_DAYS:
            continue
        newest = [i for i in prints if cards[i]["rd"] == newest_rd]
        nset, ntype = meta[newest[0]][0], meta[newest[0]][1]
        if ntype not in RG_TYPES:
            continue
        cands = [i for i in newest if meta[i][0] == nset and snap[i][2]]
        normal = [i for i in cands if not meta[i][2]] or cands
        if not normal:
            continue
        nid = min(normal, key=lambda i: snap[i][2])     # günstigste normale Version des neuen Drucks
        new = snap[nid][2]
        rank = min((snap[i][4] for i in ids if snap[i][4]), default=None)
        if new < RG_MIN_EUR or not rank or rank >= RG_RANK:
            continue
        per_set = {}
        for i in prints:
            st = meta[i][0]
            if cards[i]["rd"] < newest_rd and st != nset and not meta[i][2] and snap[i][2]:
                per_set[st] = min(per_set.get(st, 1e9), snap[i][2])
        if not per_set:
            continue
        old = median(list(per_set.values()))
        gap = new / old
        target = round(old * RG_TARGET, 2)
        rg_buy = new * (1 + BUY_MARKUP)
        profit = round(target * (1 - CM_FEE) - PACK_EUR - rg_buy, 2)        # als Beilage (Versand zahlt die Bestellung ohnehin)
        profit_single = round(profit - ship_for(rg_buy), 2)                  # einzeln bestellt (voller Versand)
        if gap > RG_MAX_GAP or profit < RG_MIN_PROFIT:
            continue
        cut = (dt.date.fromisoformat(newest_rd) - dt.timedelta(days=RG_RECENT_DAYS)).isoformat()
        recent = sorted({meta[i][0].upper() for i in prints if cut <= cards[i]["rd"] < newest_rd and meta[i][0] != nset})
        c = cards[nid]
        e = {k: c.get(k) for k in ("n", "s", "r", "o", "sf", "rl", "ed", "img", "rd", "cm")}
        e.update({"id": nid, "f": False, "eur": new, "u": snap[nid][0], "rk": rank, "set": nset.upper(), "st": ntype,
                  "m": round(age / 30.44, 1), "ol": round(old, 2), "gap": round(gap, 3), "ch": round(old / new - 1, 3),
                  "tg": target, "p": profit, "pe": profit_single,
                  "olds": [[k.upper(), v] for k, v in sorted(per_set.items(), key=lambda kv: kv[1])][:6]})
        fl = []
        if ntype == "commander":
            fl.append("pc")      # Precon-Nachdruck: ungetestet, Tief kommt oft später
        if rank >= RG_RANK_SAFE:
            fl.append("lr")      # weniger gespielt
        if recent:
            fl.append("rp")      # schon öfter nachgedruckt
            e["rr"] = recent
        if gap < RG_COLLECTOR_GAP:
            fl.append("co")      # alte Drucke wohl Sammlerware -> Ziel/Gewinn wären unrealistisch, nicht anzeigen
            e["tg"] = e["p"] = e["pe"] = None
        e["fl"] = fl
        e["safe"] = 0 if {"lr", "rp", "co"} & set(fl) else 1
        sales = cm_sales(guide.get(c.get("cmid")), False, True)
        if sales:
            e["cs"] = sales
        if no_sales(guide.get(c.get("cmid")), False):
            e["ns"] = 1
        out.append(e)
    out.sort(key=lambda e: -(e["p"] if e["p"] is not None else -1e9))
    return out


def rg_trend(row, today):
    """Preisrichtung des neuen Drucks aus dem MTGJSON-Verlauf (Cardmarket-Trend)."""
    if not row:
        return "nd", []
    t = dt.date.fromisoformat(today)
    day = lambda n: (t - dt.timedelta(days=n)).isoformat()
    now = row[max(row)]
    weeks = [w for w in (value_at(row, day(n)) for n in range(91, -1, -7)) if w]
    if min(row) > day(28):
        return "neu", weeks        # weniger als ~4 Wochen Verlauf
    p30 = value_at(row, day(30)) or row[min(row)]
    if now < p30 * 0.95:
        return "fall", weeks
    if now > p30 * 1.05:
        return "up", weeks
    return "flat", weeks


SUBTYPE_SPLIT = re.compile(r"\s+—\s+|\s+-\s+")


def subtypes(type_line):
    """Untertypen (z. B. Whale, Kraken) aus der Typzeile, alle Kartenseiten."""
    out = set()
    for face in (type_line or "").split(" // "):
        parts = SUBTYPE_SPLIT.split(face, maxsplit=1)
        if len(parts) == 2:
            out.update(w for w in parts[1].split() if w[:1].isupper())
    return out


def word_re(w):
    """Wort im Regeltext finden, auch in der Mehrzahl (Whale/Whales, Octopus/Octopuses, Elf/Elves)."""
    w = w.lower()
    alts = {w, w + "s", w + "es"}
    if w.endswith("f"):
        alts.add(w[:-1] + "ves")
    if w.endswith("y"):
        alts.add(w[:-1] + "ies")
    return re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, alts), key=len, reverse=True)) + r")\b")


def price_back(cid, day, hist, wk):
    """CM-Trend und US-Preis einer Karte am Tag 'day' (oder dem letzten Tag davor).
    Quelle: Tages-Schnappschüsse (8 Tage), sonst Wochen-Schnappschüsse. Liegt 'day' vor allen Daten,
    zählt der älteste vorhandene Wert. Ergebnis: (eur, usd, benutztes Datum) oder (None, None, None)."""
    rows = []
    for d, h in hist.items():
        r = h.get(cid)
        if r and r[2]:
            rows.append((d, r[2], r[0]))
    for i, d in enumerate(wk.get("d", [])):
        lst = (wk.get("p") or {}).get(cid) or []
        r = lst[i] if i < len(lst) else None
        if r and r[2]:
            rows.append((d, r[2], r[0]))
    if not rows:
        return None, None, None
    rows.sort()
    before = [r for r in rows if r[0] <= day]
    d, e, u = before[-1] if before else rows[0]
    return e, u, d


def spoiler_radar(spoil, oinfo, cards, snap, by_oracle, meta, guide, hist, wk, today):
    """Spoiler-Radar: In neuen Sets gehäufte Kreaturtypen und Mechaniken -> ältere Commander-Karten damit.
    Ergebnis: (Karten, Themen)"""
    if not spoil:
        return [], []
    n_all = len(oinfo)
    sub_cnt, kw_cnt = {}, {}
    for tl, txt, kws, rd0, nm in oinfo.values():
        for t in subtypes(tl):
            sub_cnt[t] = sub_cnt.get(t, 0) + 1
        for k in kws:
            kw_cnt[k] = kw_cnt.get(k, 0) + 1
    groups = {}
    for x in spoil:
        groups.setdefault(x["k"], []).append(x)
    print("Spoiler-Radar Sets: " + "; ".join(f"{k} ({min(x['rd'] for x in v)}): {len({x['o'] for x in v})} Karten"
                                             for k, v in sorted(groups.items(), key=lambda kv: min(x['rd'] for x in kv[1]))))
    themes, out, seen = [], [], set()
    for key, xs in groups.items():
        rel = min(x["rd"] for x in xs)
        sets = sorted({x["set"].upper() for x in xs})
        # nur NEUE Karten zählen (Erstdruck in diesem Set); Nachdrucke im Set -> ältere Karte fällt eher
        new = {x["o"]: x for x in xs if oinfo.get(x["o"]) and oinfo[x["o"]][3] >= rel}
        reprinted = {x["o"] for x in xs} - set(new)
        if len(new) < SR_MIN_SET:
            continue
        pv_all = [x["pv"] for x in new.values() if x.get("pv")]
        for kind, counter, getter in (("typ", sub_cnt, lambda o: subtypes(oinfo[o][0])),
                                      ("mech", kw_cnt, lambda o: set(oinfo[o][2]))):
            hits = {}
            for o in new:
                for t in getter(o):
                    hits.setdefault(t, []).append(o)
            for t, os_ in hits.items():
                if t.lower() in SR_STOP:
                    continue
                base = counter.get(t, 0) - len(os_)
                if len(os_) < SR_MIN_NEW or base < SR_BASE_MIN or base > SR_BASE_MAX:
                    continue
                lift = len(os_) / (max(base, 1) / n_all * len(new))
                if lift < (SR_MIN_LIFT if kind == "typ" else SR_MIN_LIFT_MECH):
                    continue
                rx = word_re(t)
                payoff = sum(1 for o, v in oinfo.items() if o not in new and v[3] < rel and rx.search(v[1]))
                if kind == "typ" and payoff < SR_MIN_PAYOFF:
                    continue   # kein echtes Stammes-Thema (z. B. "Advisor", "Noble")
                pvs = [new[o]["pv"] for o in os_ if new[o].get("pv")]
                sd = min(pvs) if pvs else (min(pv_all) if pv_all else
                                           (dt.date.fromisoformat(rel) - dt.timedelta(days=28)).isoformat())
                th = {"t": t, "kind": kind, "set": key, "sets": sets, "rel": rel, "sd": sd, "nn": len(os_),
                      "lift": round(lift, 1), "ex": sorted(new[o]["n"] for o in os_)[:4], "po": payoff}
                found = []
                for o, (tl, txt, kws, rd0, nm) in oinfo.items():
                    if o in new or rd0 >= rel or o not in by_oracle:
                        continue
                    named = bool(rx.search(txt))   # nennt den Typ/die Mechanik im Regeltext (belohnt sie)
                    if not (named or (t in subtypes(tl) if kind == "typ" else t in kws)):
                        continue
                    ids = [i for i in by_oracle[o] if snap[i][2]]
                    if not ids:
                        continue
                    normal = ([i for i in ids if not meta[i][2] and meta[i][1] not in RG_SKIP_TYPES]
                              or [i for i in ids if not meta[i][2]] or ids)   # möglichst normaler Druck (kein Secret Lair/Promo)
                    rep = min(normal, key=lambda i: snap[i][2])
                    rank = min((snap[i][4] for i in by_oracle[o] if snap[i][4]), default=None)
                    if snap[rep][2] < SR_MIN_EUR or not rank or rank > SR_RANK:
                        continue
                    found.append((rank, o, rep, named))
                found.sort(key=lambda f: (not f[3], f[0]))   # Karten, die das Thema belohnen, zuerst
                th["n"] = len(found)
                if found:
                    themes.append(th)
                for rank, o, rep, named in found[:SR_PER_THEME]:
                    c = cards[rep]
                    e = {k: c.get(k) for k in ("n", "s", "r", "o", "sf", "rl", "ed", "img", "rd", "cm")}
                    now_e, now_u = snap[rep][2], snap[rep][0]
                    b_e, b_u, bd = price_back(rep, sd, hist, wk)
                    e.update({"id": rep, "f": False, "eur": now_e, "u": now_u, "rk": rank, "th": t, "tk": kind,
                              "set": key, "sets": sets, "sd": sd, "rel": rel, "b": b_e, "bd": bd, "ub": b_u,
                              "ch": pct(now_e, b_e), "uch": pct(now_u, b_u), "nn": len(os_), "ex": th["ex"],
                              "nm": 1 if named else 0})
                    if o in reprinted:
                        e["rp"] = 1    # wird im neuen Set nachgedruckt -> Preis fällt eher
                    ch, uch = e["ch"] or 0, e["uch"] or 0
                    # Ampel: rot = wird nachgedruckt oder CM schon +30 %; grün = US steigt, CM noch nicht; sonst gelb
                    if e.get("rp") or ch >= 0.30:
                        e["l"] = "r"
                    elif ch < SR_RISEN and uch >= SR_RISEN:
                        e["l"] = "g"
                    else:
                        e["l"] = "y"
                    e["up"] = 1 if ch >= SR_RISEN else 0
                    sales = cm_sales(guide.get(c.get("cmid")), False, True)
                    if sales:
                        e["cs"] = sales
                    if no_sales(guide.get(c.get("cmid")), False):
                        e["ns"] = 1
                    k = (o, t, key)
                    if k not in seen:
                        seen.add(k)
                        out.append(e)
    themes.sort(key=lambda th: (th["sd"], th["nn"]), reverse=True)
    return out, themes


def save_look(look_ids, look_mj, cards, guide, today):
    """site/look/<0-f>.json: {id: {"s": CM-Verkäufe Ø [gestern, 7, 30 Tage], "sf": dasselbe Foil,
    "c"/"cf"/"u"/"uf": Verlauf-Kurzfassung (look_stats)}} und site/look/tn.json (Turnier-Spielraten heute)."""
    shards = {}
    for cid in look_ids:
        g = guide.get(cards[cid].get("cmid"))
        e = dict(look_mj.get(cid) or {})
        if g:
            for k, foil in (("s", False), ("sf", True)):
                v = cm_sales(g, foil, True)
                if v:
                    e[k] = v
        if e:
            shards.setdefault(cid[0], {})[cid] = e
    size = 0
    for x in "0123456789abcdef":
        path = f"{SITE}/look/{x}.json"
        save(path, {"d": today, "c": shards.get(x, {})})
        size += os.path.getsize(path)
    tn = load(f"{STORE}/tourn.json", {})
    last = max(tn) if tn else None
    rates = {}
    for fmt, lst in (tn.get(last) or {}).items():
        for n, v in lst.items():
            rates.setdefault(n.split(" // ")[0].strip().lower(), {})[TN_LABEL.get(fmt, fmt)] = v
    save(f"{SITE}/look/tn.json", {"d": last, "r": rates})
    print(f"Kartensuche: {sum(len(v) for v in shards.values())} Karten mit Zusatzdaten "
          f"({len(look_mj)} mit Verlauf), {round(size / 1e6, 2)} MB in 16 Dateien, Turnier-Spielraten {len(rates)} Karten")


def save_names(oinfo, today):
    """site/names.json: alle englischen Kartennamen + Set-Namen, damit die Listen-Prüfung im Browser
    Kartennamen in beliebigem Text (Cardmarket-Seite, Bestell-E-Mail) erkennen kann."""
    try:
        names = sorted({v[4] for v in oinfo.values() if v[4]})
        sets = sorted([k, v] for k, v in SETNAMES.items() if v)
        save(f"{SITE}/names.json", {"d": today, "n": names, "s": sets})
        print(f"Listen-Prüfung: {len(names)} Kartennamen, {len(sets)} Sets, "
              f"{round(os.path.getsize(f'{SITE}/names.json') / 1e6, 2)} MB")
    except Exception as ex:   # darf das restliche Tool nie stoppen
        print("names.json übersprungen:", ex)


def main():
    today = os.environ.get("TODAY") or dt.date.today().isoformat()
    fx = get_fx()
    path = os.environ.get("BULK_FILE") or download_bulk()
    cards, snap, by_oracle, meta, oinfo, spoil = parse(path, today)
    print(f"{len(snap)} Karten eingelesen, Kurs 1 USD = {fx} EUR")
    save_names(oinfo, today)

    guide = cm_guide()
    hist = load(f"{STORE}/history.json.gz", {})
    hist.pop(today, None)
    d1, base1 = pick_base(hist, today, 1)
    d7, base7 = pick_base(hist, today, 7)
    empty = [None] * 5

    # YouTube-Erwähnungen (ein Fehler hier darf das restliche Tool nie stoppen)
    try:
        yt, yt_info = youtube({c["n"] for c in cards.values()}, today)
    except Exception as ex:
        print("YouTube übersprungen:", ex)
        yt, yt_info = {}, {"ok": [], "bad": YT_CHANNELS, "videos": 0}

    def front(n):
        return (n or "").split(" // ")[0].strip()

    def make(cid, foil, base):
        s, b, w = snap[cid], base.get(cid) or empty, base7.get(cid) or empty
        ui, ei = (1, 3) if foil else (0, 2)
        new, old = s[ui], b[ui]
        eur_now, eur_old = s[ei], b[ei]
        rank_now, rank_old = s[4], w[4]
        att = pct(rank_old, rank_now) if rank_now and rank_old else None  # >0 = Aufmerksamkeit steigt
        eu = pct(eur_now, eur_old)
        ytn = len(yt.get(front(cards[cid]["n"]), []))
        # EDHREC-Trend zählt nicht mehr für die Ampel (Auswertung Okt. 2026: schwaches Signal)
        if ytn:
            light = "g"   # auf YouTube erwähnt = echte Aufmerksamkeit
        elif eu is None:
            light = "y"
        elif eu >= 0.10:
            light = "g"   # Cardmarket zieht mit
        else:
            light = "r"
        sales = cm_sales(guide.get(cards[cid].get("cmid")), foil, bool(s[1]))
        target, buy, ship, profit = estimate(eur_now, eur_old, new, old, fx, sales[2] if sales else None)
        e = dict(cards[cid])
        e.pop("cmid", None)
        ch = pct(new, old)
        e.update({"id": cid, "f": foil, "old": old, "new": new, "ch": ch,
                  "eur": eur_now, "euch": eu, "rk": rank_now, "att": att, "l": light, "p": profit,
                  "tg": target, "bp": buy, "sh": ship})
        if ytn:
            e["yt"] = ytn
        if no_sales(guide.get(cards[cid].get("cmid")), foil):
            e["ns"] = 1       # kaum gehandelt: keine CM-Verkäufe in 7 Tagen
        if sales:
            e["cs"] = sales   # CM-Verkäufe Ø [gestern, 7 Tage, 30 Tage]
            if sales[1] and sales[2] and sales[1] >= sales[2] * (1 + CM_FOLLOW):
                e["cz"] = 1   # Cardmarket zieht schon nach
        ref = (sales and (sales[1] or sales[2])) or eur_now
        if new and ref and new * fx >= ref * CM_LAG_FACTOR:
            e["lag"] = round(new * fx / ref, 1)   # CM hinkt stark hinterher (US-Preis ist X-mal so hoch)
        if e["rl"] and light == "r" and (ch or 0) > 0:
            e["bo"] = 1  # Preis steigt ohne Aufmerksamkeit und ohne Cardmarket -> möglicher Buyout
        return e

    def spikes_vs(base):
        out = []
        for cid, s in snap.items():
            b = base.get(cid)
            if not b:
                continue
            for foil, i in ((False, 0), (True, 1)):
                if is_spike(s[i], b[i], cards[cid]["rl"]):
                    out.append(make(cid, foil, base))
        return sorted(out, key=lambda e: -e["ch"])

    # RL-Schnitt: typische Preisänderung aller RL-Karten (ab $10) in ca. 7 Tagen (Median)
    rl_avg = None
    if base7:
        rl_avg = median([(s[0] - base7[cid][0]) / base7[cid][0] for cid, s in snap.items()
                         if cards[cid]["rl"] and cid in base7 and s[0] and base7[cid][0]
                         and base7[cid][0] >= RL_MIN_PRICE_USD])
        rl_avg = round(rl_avg, 3) if rl_avg is not None else None

    def rl_week():
        out = []
        if rl_avg is None:
            return out
        for cid, s in snap.items():
            b = base7.get(cid)
            if not b or not cards[cid]["rl"]:
                continue
            for foil, i in ((False, 0), (True, 1)):
                new, old = s[i], b[i]
                if new and old and new >= RL_MIN_PRICE_USD and (new - old) / old - rl_avg >= RL_WEEK_EXTRA:
                    e = make(cid, foil, base7)
                    e["vs"] = round(e["ch"] - rl_avg, 3)
                    out.append(e)
        return out

    today_spikes = spikes_vs(base1) if base1 else []
    week = []
    if base7:
        week = [e for e in spikes_vs(base7) if not e["rl"]][:300] + rl_week()
        week.sort(key=lambda e: -e["ch"])

    # Kandidaten: US steigt, EU hinkt hinterher, Gewinn >= MIN_PROFIT_EUR, Ampel nicht rot
    # (haltende Spikes kommen weiter unten dazu, sobald der Spike-Verlauf geladen ist)
    cand, seen = [], set()
    for e in today_spikes + week:
        k = (e["id"], e["f"])
        if k in seen or e["l"] == "r" or e["p"] is None or e["p"] < MIN_PROFIT_EUR:
            continue
        if e["euch"] is not None and e["ch"] and e["euch"] > e["ch"] / 2:
            continue  # Cardmarket ist schon nachgezogen
        seen.add(k)
        e["k"] = 1  # war Kandidat (für das Ergebnis-Archiv)
        cand.append(e)
    cand.sort(key=lambda e: -e["p"])

    # Spike-Verlauf (90 Tage gespeichert, 30 Tage angezeigt)
    log = load(f"{STORE}/spikelog.json", [])
    log = [e for e in log if e.get("d") != today]
    for e in today_spikes:
        log.append(dict(e, d=today))
    cutoff = (dt.date.fromisoformat(today) - dt.timedelta(days=SPIKELOG_DAYS)).isoformat()
    log = [e for e in log if e["d"] >= cutoff]
    # RL-Spikes: hält der Preis am Folgetag? (1 = bestätigt, 0 = nicht gehalten, fehlt = unbestätigt)
    for e in log:
        if e.get("rl") and e["d"] < today and "ok" not in e and e["id"] in snap:
            cur = snap[e["id"]][1 if e["f"] else 0]
            if cur and e.get("new"):
                e["ok"] = 1 if cur >= e["new"] * RL_HOLD else 0
    log.sort(key=lambda e: (e["d"], e["ch"] or 0), reverse=True)

    # Spikes, die halten: US-Preis seit dem Spike-Tag jeden Tag bei mind. 80 % des Spike-Preises
    # -> Ampel von Rot auf Gelb, und sie dürfen in die Kandidaten (Fall Leech Bonder)
    tday = dt.date.fromisoformat(today)
    held = {}
    for e in log:
        age = (tday - dt.date.fromisoformat(e["d"])).days
        if age < HOLD_DAYS or age > HOLD_LOOKBACK or e["id"] not in snap or not e.get("new"):
            continue
        i = 1 if e["f"] else 0
        after = [h[e["id"]][i] for d, h in sorted(hist.items()) if d > e["d"] and e["id"] in h]
        after.append(snap[e["id"]][i])
        if len(after) >= HOLD_DAYS and all((p or 0) >= e["new"] * HOLD_MIN for p in after):
            e["h"] = age
            if e["l"] == "r":
                e["l"], e["l0"] = "y", "r"
            k = (e["id"], e["f"])
            if k not in held or held[k]["d"] < e["d"]:
                held[k] = e
        elif "h" in e:   # hält nicht mehr -> alte Ampel zurück
            e.pop("h")
            if e.get("l0"):
                e["l"] = e.pop("l0")
    for e in today_spikes + week:
        le = held.get((e["id"], e["f"]))
        if le:
            e["h"] = le["h"]
            if e["l"] == "r":
                e["l"] = "y"
    for k, le in held.items():
        if k in seen:
            continue
        cid, foil = k
        b = [None] * 5
        b[1 if foil else 0], b[3 if foil else 2] = le["old"], le.get("eur")
        e = make(cid, foil, {cid: b})
        e.pop("bo", None)
        e.update({"l": "y" if e["l"] == "r" else e["l"], "h": le["h"], "sd": le["d"]})
        if e["p"] is None or e["p"] < MIN_PROFIT_EUR:
            continue
        if e["euch"] is not None and e["ch"] and e["euch"] > e["ch"] / 2:
            continue  # Cardmarket ist schon nachgezogen
        seen.add(k)
        e["k"] = le["k"] = 1
        cand.append(e)
    cand.sort(key=lambda e: -e["p"])

    # Ergebnis-Archiv: Preis 7/14/30 Tage nach dem Spike festhalten ("x7" = [US, CM-Trend, CM-Verkäufe 7 Tage Ø])
    for e in log:
        if e["id"] in cards:   # Erscheinungsdatum auch bei älteren Einträgen nachtragen
            e["rd"] = cards[e["id"]].get("rd")
        age = (tday - dt.date.fromisoformat(e["d"])).days
        s = snap.get(e["id"])
        if not s:
            continue
        for n in OUTCOME_DAYS:
            if age >= n and f"x{n}" not in e:
                cs = cm_sales(guide.get((cards.get(e["id"]) or {}).get("cmid")), e["f"], bool(s[1]))
                e[f"x{n}"] = [s[1 if e["f"] else 0], s[3 if e["f"] else 2], cs[1] if cs else None]

    def result(e, n):
        """Was wäre nach n Tagen netto geblieben? (Kauf am Spike-Tag zu Trend + Aufschlag,
        Verkauf zum Ø der CM-Verkäufe der letzten 7 Tage – fehlt der, zum dann aktuellen Trend)"""
        x = e.get(f"x{n}")
        if not x or not x[1] or not e.get("eur"):
            return None, None
        buy = e.get("bp") or round(e["eur"] * (1 + BUY_MARKUP), 2)
        ship = ship_for(buy)   # immer mit den aktuellen Versand-Pauschalen rechnen
        sell = (x[2] if len(x) > 2 else None) or x[1]
        return round(x[1] / e["eur"] - 1, 3), round(sell * (1 - CM_FEE) - PACK_EUR - ship - buy, 2)

    res = {}
    for n in OUTCOME_DAYS:
        all_r = [result(e, n) for e in log]
        all_r = [r for r in all_r if r[0] is not None]
        cand_r = [result(e, n) for e in log if e.get("k")]
        cand_r = [r for r in cand_r if r[0] is not None]
        res[n] = {
            "n": len(all_r),
            "eu": median([r[0] for r in all_r]),
            "eu10": round(sum(r[0] >= 0.10 for r in all_r) / len(all_r), 3) if all_r else None,
            "kn": len(cand_r),
            "kp": median([r[1] for r in cand_r]),
            "kwin": sum(r[1] >= MIN_PROFIT_EUR for r in cand_r),
        }

    # YouTube-Liste: Karten, die in den letzten Tagen in Videos vorkamen
    by_name = {}
    for oid, ids in by_oracle.items():
        by_name.setdefault(front(cards[ids[0]]["n"]), []).extend(ids)
    ytl = []
    for n, vids in yt.items():
        ids = by_name.get(n)
        if not ids:
            continue
        with_eur = [i for i in ids if snap[i][2]]
        rep = min(with_eur, key=lambda i: snap[i][2]) if with_eur else ids[0]
        e = make(rep, False, base7)
        e["ytv"] = vids[:5]
        ytl.append(e)
    ytl.sort(key=lambda e: (-e["yt"], -(e["ch"] or 0)))
    ytl = ytl[:150]

    # Turniere: Karten, deren Spielrate in Turnieren (cEDH, Standard … Vintage) zulegt – nur Info
    try:
        tn, tn_info = tournaments(today)
    except Exception as ex:
        print("Turnierdaten übersprungen:", ex)
        tn, tn_info = {}, {}
    tnl = []
    for n, sigs in tn.items():
        ids = by_name.get(front(n))
        if not ids:
            continue
        with_eur = [i for i in ids if snap[i][2]]
        rep = min(with_eur, key=lambda i: snap[i][2]) if with_eur else ids[0]
        e = make(rep, False, base7)
        e["tn"] = sigs
        tnl.append(e)
    tnl.sort(key=lambda e: -max(x["now"] - (x["old"] or 0) for x in e["tn"]))
    print(f"Turnier-Signale: {len(tnl)} Karten")

    # ---------------- CM-Spikes: Spikes direkt aus Cardmarket-Daten ----------------
    snaps = dict(hist)
    snaps[today] = snap
    sdates = sorted(snaps)

    def cm_entry(cid, foil, s, b):
        """Eintrag für einen Cardmarket-Spike: s = neuer, b = alter Schnappschuss derselben Karte."""
        ui, ei = (1, 3) if foil else (0, 2)
        c = cards[cid]
        w = base7.get(cid) or empty
        rank_now, rank_old = snap[cid][4] if cid in snap else None, w[4]
        att = pct(rank_old, rank_now) if rank_now and rank_old else None
        uch = pct(s[ui], b[ui])
        ytn = len(yt.get(front(c["n"]), []))
        if uch is not None and uch >= CM_US_CONFIRM:
            light = "g"   # US zieht im gleichen Zeitraum mit
        elif ytn:
            light = "g"   # echte Aufmerksamkeit (YouTube)
        elif uch is None:
            light = "y"   # kein US-Preis zum Vergleich
        elif uch <= CM_US_FLAT:
            light = "r"   # nur Cardmarket steigt, US ruhig, kein Hype
        else:
            light = "y"
        e = {k: c.get(k) for k in ("n", "s", "r", "o", "sf", "rl", "ed", "img", "rd")}
        e.update({"id": cid, "f": foil, "old": b[ei], "new": s[ei], "ch": pct(s[ei], b[ei]),
                  "uo": b[ui], "un": s[ui], "uch": uch, "att": att, "rk": rank_now, "l": light})
        if ytn:
            e["yt"] = ytn
        if c["rl"] and light == "r":
            e["bo"] = 1   # RL-Karte springt nur auf Cardmarket -> möglicher Buyout
        if no_sales(guide.get(c.get("cmid")), foil):
            e["ns"] = 1   # kaum gehandelt
        return e

    def cm_spikes(new_snap, old_snap):
        out = []
        for cid, s in new_snap.items():
            b = old_snap.get(cid)
            if not b or cid not in cards:
                continue
            for foil, i in ((False, 2), (True, 3)):
                if is_cm_spike(s[i], b[i], cards[cid]["rl"]):
                    out.append(cm_entry(cid, foil, s, b))
        return sorted(out, key=lambda e: -e["ch"])

    cmlog = load(f"{STORE}/cmlog.json", [])
    cmlog = [e for e in cmlog if e.get("d") != today]
    known = {e["d"] for e in cmlog}
    # Heute + fehlende Tage aus dem gespeicherten Preisverlauf nachtragen (beim ersten Lauf: ganze Woche)
    for i in range(1, len(sdates)):
        d = sdates[i]
        if d in known:
            continue
        for e in cm_spikes(snaps[d], snaps[sdates[i - 1]]):
            e["d"] = d
            cmlog.append(e)
    cm_cut = (tday - dt.timedelta(days=CM_LOG_DAYS)).isoformat()
    cmlog = [e for e in cmlog if e["d"] >= cm_cut]
    # Hält der Spike? Preis am nächsten verfügbaren Tag (1 = gehalten, 0 = eingebrochen)
    for e in cmlog:
        if "ok" in e:
            continue
        nxt = next((d for d in sdates if d > e["d"]), None)
        if nxt:
            cur = (snaps[nxt].get(e["id"]) or empty)[3 if e["f"] else 2]
            if cur and e.get("new"):
                e["ok"] = 1 if cur >= e["new"] * CM_HOLD else 0
    cmlog.sort(key=lambda e: (e["d"], e["ch"] or 0), reverse=True)
    for e in cmlog:   # aktueller Cardmarket-Preis (nur für die Anzeige)
        s = snap.get(e["id"])
        e["nw"] = s[3 if e["f"] else 2] if s else None
        if e["id"] in cards:
            e["cm"] = cards[e["id"]]["cm"]
            e["rd"] = cards[e["id"]].get("rd")
    cm_today = [e for e in cmlog if e["d"] == today]
    cm_week = []
    if base7:
        allw = cm_spikes(snap, base7)
        cm_week = [e for e in allw if not e["rl"]][:CM_WEEK_MAX] + [e for e in allw if e["rl"]]
        for e in cm_week:
            e["cm"] = cards[e["id"]]["cm"]
        cm_week.sort(key=lambda e: -e["ch"])
    print(f"CM-Spikes heute: {len(cm_today)}, 7 Tage: {len(cm_week)}, Verlauf: {len(cmlog)}")

    # ---------------- Dauerläufer: CM-Preis steigt stetig über ~90 Tage ----------------
    # ---------------- Reprint-Lücke (langfristige Kandidaten) ----------------
    rg = reprint_gap(cards, snap, meta, by_oracle, guide, today)
    print(f"Reprint-Lücke: {len(rg)} Karten ({sum(e['safe'] for e in rg)} ohne Unsicherheits-Abzeichen)")

    # ---------------- Spoiler-Radar ----------------
    wk = load(f"{STORE}/weekly.json.gz", {"d": [], "p": {}})
    try:
        sr, sr_th = spoiler_radar(spoil, oinfo, cards, snap, by_oracle, meta, guide, hist, wk, today)
    except Exception as ex:   # ein Fehler hier darf das restliche Tool nie stoppen
        print("Spoiler-Radar übersprungen:", ex)
        sr, sr_th = [], []
    print(f"Spoiler-Radar: {len(spoil)} neue/kommende Karten, {len(sr_th)} Themen, {len(sr)} ältere Karten "
          f"({sum(1 for e in sr if not e['up'])} noch nicht gestiegen)")
    for th in sr_th[:15]:
        print(f"  Thema {th['t']} ({th['kind']}) in {th['set']}: {th['nn']} neue Karten, x{th['lift']}, "
              f"{th['n']} ältere Karten ({th['po']} belohnen es im Text), gespoilert ab {th['sd']}, z. B. {', '.join(th['ex'])}")
    # Bilanz Spoiler-Radar: jede Karte (pro Thema) beim ersten Auftauchen merken, nach 7/30/90 Tagen prüfen
    srlog = load(f"{STORE}/srlog.json", [])
    known = {(x["o"], x["th"], x["set"]) for x in srlog}
    for e in sr:
        if (e["o"], e["th"], e["set"]) not in known:
            srlog.append({"o": e["o"], "id": e["id"], "n": e["n"], "th": e["th"], "set": e["set"], "d": today,
                          "p": e["eur"], "u": e["u"], "ch0": e["ch"], "up": e["up"], "rk": e["rk"],
                          **({"rp": 1} if e.get("rp") else {})})
    for x in srlog:
        age = (tday - dt.date.fromisoformat(x["d"])).days
        s_ = snap.get(x["id"])
        for n in SR_OUTCOME_DAYS:
            if age >= n and f"x{n}" not in x and s_:
                g = guide.get((cards.get(x["id"]) or {}).get("cmid"))
                x[f"x{n}"] = [s_[2], num(g.get("avg7")) if g else None]
    srlog = [x for x in srlog if (tday - dt.date.fromisoformat(x["d"])).days <= SR_LOG_KEEP]
    save(f"{STORE}/srlog.json", srlog)

    def sr_result(x, n):
        """Netto: Kauf am Merk-Tag zum CM-Trend + Aufschlag + Versand, Verkauf zum Ø 7 Tage (sonst Trend) - Gebühr."""
        r = x.get(f"x{n}")
        if not r or not r[0] or not x.get("p"):
            return None
        buy = round(x["p"] * (1 + BUY_MARKUP), 2)
        return r[0] / x["p"] - 1, (r[1] or r[0]) * (1 - CM_FEE) - PACK_EUR - ship_for(buy) - buy

    sr_res = {}
    for n in SR_OUTCOME_DAYS:
        rows = []
        for label, cond in (("Alle", lambda x: True), ("noch nicht gestiegen", lambda x: not x.get("up")),
                            ("schon gestiegen", lambda x: x.get("up")),
                            ("Staple", lambda x: x.get("rk") and x["rk"] <= STAPLE_RANK),
                            ("ab 5 €", lambda x: x["p"] >= 5)):
            rs = [r for r in (sr_result(x, n) for x in srlog if cond(x)) if r]
            if rs:
                rows.append({"g": label, "n": len(rs), "ch": round(median([r[0] for r in rs]), 3),
                             "up": round(sum(r[0] >= SR_RISEN for r in rs) / len(rs), 3),
                             "pm": round(median([r[1] for r in rs]), 2),
                             "win": round(sum(r[1] > 0 for r in rs) / len(rs), 3)})
        sr_res[n] = rows

    dl = []
    look_ids = {cid for cid, s_ in snap.items()
                if max(s_[2] or 0, s_[3] or 0, (s_[0] or 0) * fx, (s_[1] or 0) * fx) >= LOOK_MIN_EUR}
    look_mj = {}
    sf_acc = {}
    mj = mj_series(cards, today, keep={e["id"] for e in rg}, look_ids=look_ids, look_out=look_mj, set_acc=sf_acc)
    sf = set_trends(sf_acc)
    print(f"Set-Trend: {len(sf)} junge Sets, davon {sum(1 for v in sf.values() if v['m30'] <= SF_FALL)} fallen noch")
    for e in rg:
        e["tr"], e["w"] = rg_trend((mj.get(e["id"]) or {}).get("c") or {}, today)
        e["l"] = {"fall": "r", "flat": "g", "up": "g"}.get(e["tr"], "y")

    # Bilanz Reprint-Lücke: jede Karte beim ersten Auftauchen merken, nach 6/12/24 Monaten prüfen
    rglog = load(f"{STORE}/rglog.json", [])
    known = {x["o"] for x in rglog if (tday - dt.date.fromisoformat(x["d"])).days <= max(RG_OUTCOME_DAYS)}
    for e in rg:
        if e["o"] not in known:
            rglog.append({"o": e["o"], "id": e["id"], "n": e["n"], "set": e["set"], "d": today, "p": e["eur"],
                          "ol": e["ol"], "gap": e["gap"], "rk": e["rk"], "fl": e["fl"], "safe": e["safe"]})
    for x in rglog:
        age = (tday - dt.date.fromisoformat(x["d"])).days
        s = snap.get(x["id"])
        for n in RG_OUTCOME_DAYS:
            if age >= n and f"x{n}" not in x and s:
                g = guide.get((cards.get(x["id"]) or {}).get("cmid"))
                x[f"x{n}"] = [s[2], num(g.get("avg7")) if g else None]   # [CM-Trend, CM-Verkäufe Ø 7 Tage]
    rglog = [x for x in rglog if (tday - dt.date.fromisoformat(x["d"])).days <= RG_LOG_KEEP]
    rg_res = {}
    for n in RG_OUTCOME_DAYS:
        rows = []
        for label, cond in (("Alle", lambda x: True), ("ohne Abzeichen", lambda x: x["safe"]),
                            ("mit Abzeichen", lambda x: not x["safe"]), ("Precon", lambda x: "pc" in x["fl"]),
                            ("Masters/Bonusblatt", lambda x: "pc" not in x["fl"])):
            rs = []
            for x in rglog:
                r = x.get(f"x{n}")
                if cond(x) and r and r[0] and x.get("p"):
                    sell = r[1] or r[0]
                    rs.append((r[0] / x["p"] - 1, sell * (1 - CM_FEE) - PACK_EUR - x["p"] * (1 + BUY_MARKUP)))   # als Beilage
            if rs:
                rows.append({"g": label, "n": len(rs), "ch": round(median([r[0] for r in rs]), 3),
                             "up": round(sum(r[0] > 0 for r in rs) / len(rs), 3),
                             "pm": round(median([r[1] for r in rs]), 2),
                             "win": round(sum(r[1] > 0 for r in rs) / len(rs), 3)})
        rg_res[n] = rows
    save(f"{STORE}/rglog.json", rglog)
    for cid, row in mj.items():
        c = cards[cid]
        for foil, ck, uk in ((False, "c", "u"), (True, "cf", "uf")):
            r = steady_riser(row.get(ck) or {}, today)
            if not r:
                continue
            u = row.get(uk) or {}
            u0 = u[max(u)] if u else None
            u_ds = [d for d in u if d >= (tday - dt.timedelta(days=90)).isoformat()]
            u90 = u[min(u_ds)] if u_ds else None   # erster US-Preis im 90-Tage-Zeitraum
            uch = pct(u0, u90)
            light = "y" if uch is None else "g" if uch >= DL_US_UP else "r" if uch <= DL_US_DOWN else "y"
            e = {k: c.get(k) for k in ("n", "s", "r", "o", "sf", "rl", "ed", "img", "rd", "cm")}
            e.update(r)
            e.update({"id": cid, "f": foil, "eur": r["p0"], "u0": u0, "u90": u90, "uch": uch, "l": light,
                      "rk": snap[cid][4] if cid in snap else None})
            sales = cm_sales(guide.get(c.get("cmid")), foil, True)
            if sales:
                e["cs"] = sales
            if no_sales(guide.get(c.get("cmid")), foil):
                e["ns"] = 1
            dl.append(e)
    dl.sort(key=lambda e: -e["ch"])
    print(f"Dauerläufer: {len(dl)}")

    # Dauerläufer-Bilanz: jede Karte am ersten Tag als Dauerläufer merken und nach 30/60/90 Tagen prüfen
    dllog = load(f"{STORE}/dllog.json", [])
    open_keys = {(x["id"], x["f"]) for x in dllog
                 if (tday - dt.date.fromisoformat(x["d"])).days <= max(DL_OUTCOME_DAYS)}
    for e in dl:
        if (e["id"], e["f"]) not in open_keys:
            dllog.append({"id": e["id"], "f": e["f"], "n": e["n"], "s": e["s"], "d": today, "p": e["p0"],
                          "ch": e["ch"], "u": e["u0"], "uch": e["uch"], "rk": e["rk"],
                          **({"ns": 1} if e.get("ns") else {})})
    for x in dllog:
        age = (tday - dt.date.fromisoformat(x["d"])).days
        s = snap.get(x["id"])
        for n in DL_OUTCOME_DAYS:
            if age >= n and f"x{n}" not in x and s:
                g = guide.get((cards.get(x["id"]) or {}).get("cmid"))
                a7 = num(g.get("avg7-foil" if x["f"] else "avg7")) if g else None
                x[f"x{n}"] = [s[3 if x["f"] else 2], a7]   # [CM-Trend, CM-Verkäufe Ø 7 Tage]
    dllog = [x for x in dllog if (tday - dt.date.fromisoformat(x["d"])).days <= DL_LOG_KEEP]

    def dl_result(x, n):
        """Netto-Ergebnis: Kauf zum CM-Preis + Aufschlag + Versand, Verkauf zum Ø 7 Tage (sonst Trend) - Gebühr."""
        r = x.get(f"x{n}")
        if not r or not r[0] or not x.get("p"):
            return None
        buy = round(x["p"] * (1 + BUY_MARKUP), 2)
        sell = r[1] or r[0]
        return r[0] / x["p"] - 1, sell * (1 - CM_FEE) - PACK_EUR - ship_for(buy) - buy

    groups = [("Alle", lambda x: True), ("Non-Foil", lambda x: not x["f"]), ("Foil", lambda x: x["f"]),
              ("ruhig (+10–30 %)", lambda x: x["ch"] <= 0.30), ("stark (über +30 %)", lambda x: x["ch"] > 0.30),
              ("US steigt mit", lambda x: (x.get("uch") or 0) >= DL_US_UP),
              ("Staple", lambda x: x.get("rk") and x["rk"] <= STAPLE_RANK), ("kaum gehandelt", lambda x: x.get("ns")),
              ("ab 20 €", lambda x: x["p"] >= 20)]
    dl_res = {}
    for n in DL_OUTCOME_DAYS:
        rows = []
        for label, cond in groups:
            rs = [r for r in (dl_result(x, n) for x in dllog if cond(x)) if r]
            if rs:
                rows.append({"g": label, "n": len(rs), "ch": round(median([r[0] for r in rs]), 3),
                             "up": round(sum(r[0] > 0 for r in rs) / len(rs), 3),
                             "pm": round(median([r[1] for r in rs]), 2),
                             "win": round(sum(r[1] > 0 for r in rs) / len(rs), 3)})
        dl_res[n] = rows
    pending = sum(1 for x in dllog if f"x{DL_OUTCOME_DAYS[0]}" not in x)
    print(f"Dauerläufer-Bilanz: {len(dllog)} gemerkt, {pending} noch ohne {DL_OUTCOME_DAYS[0]}-Tage-Ergebnis")
    save(f"{STORE}/dllog.json", dllog)

    # ---------------- Top-Kaufideen: höchstens 20 Karten aus allen Quellen, je mit Grund + Trefferquote ----------------
    def ca(e):   # Cardmarket zieht am Spike-Tag schon an (stärkstes Merkmal in der Auswertung 06.12.)
        return (e.get("euch") or 0) > 0 and (e.get("eur") or 0) >= TOP_MIN_EUR

    def gn(e):   # gute Nachzieh-Chance: neuere Karte, großer US/CM-Abstand, Non-Foil, keine RL, kein Buyout
        y = int((e.get("rd") or "0")[:4] or 0)
        return (y >= 2020 and not e.get("f") and not e.get("rl") and not e.get("bo") and e.get("new") and e.get("eur")
                and e["new"] / e["eur"] >= 1.5 and e["eur"] >= TOP_MIN_EUR)

    def spike_stats(cond):
        rs = []
        for e in log:
            if not cond(e):
                continue
            for n in (30, 14, 7):
                r = result(e, n)
                if r[0] is not None:
                    rs.append(r[1])
                    break
        if not rs:
            return {"n": 0}
        return {"n": len(rs), "win": sum(r > 0 for r in rs), "win3": sum(r >= MIN_PROFIT_EUR for r in rs),
                "pm": round(median(rs), 2)}

    def bilanz_stats(rows, group):
        r = next((x for x in rows or [] if x["g"] == group), None)
        return {"n": r["n"], "win": round(r["win"] * r["n"]), "pm": r["pm"]} if r else {"n": 0}

    reasons = {
        "ca": {"label": "US-Spike, Cardmarket zieht schon an", "src": "Kandidaten", "st": spike_stats(ca),
               "basis": "eigene Bilanz der US-Spikes (Ergebnis nach 30 Tagen, sonst 14/7)"},
        "gn": {"label": "US-Spike mit guter Nachzieh-Chance", "src": "Kandidaten", "st": spike_stats(gn),
               "basis": "eigene Bilanz der US-Spikes (Ergebnis nach 30 Tagen, sonst 14/7)"},
        "rg": {"label": "Reprint-Lücke (1–2 Jahre halten)", "src": "Reprint-Lücke",
               "st": bilanz_stats(rg_res.get(182), "ohne Abzeichen"), "basis": "eigene Bilanz nach 6 Monaten",
               "pre": "Vortest mit US-Preisen: nach 6 Monaten 12 von 18 Fällen mind. +20 %, nach 18–24 Monaten 14 von 18 mind. +50 %"},
        "sr": {"label": "Spoiler-Radar: passt zu neuem Set, noch nicht gestiegen", "src": "Spoiler-Radar",
               "st": bilanz_stats(sr_res.get(30), "noch nicht gestiegen"), "basis": "eigene Bilanz nach 30 Tagen"},
        "dl": {"label": "Dauerläufer (CM steigt seit 90 Tagen stetig)", "src": "Dauerläufer",
               "st": bilanz_stats(dl_res.get(30), "Non-Foil"), "basis": "eigene Bilanz nach 30 Tagen"},
    }
    for k, r in reasons.items():
        st = r["st"]
        if st["n"] >= TOP_MIN_N:
            r["ok"] = st["win"] / st["n"] >= TOP_MIN_WIN and (st.get("pm") or 0) >= 0
            pm = str(st.get("pm")).replace(".", ",")
            r["why_ok"] = (f"{st['win']} von {st['n']} mit Gewinn, Gewinn Median {pm} €" + (" – bewährt" if r["ok"] else
                           f" – fliegt raus (nötig: mind. {round(TOP_MIN_WIN * 100)} % mit Gewinn und Median nicht im Minus)"))
        elif r.get("pre"):
            r["ok"] = True
            r["why_ok"] = "eigene Bilanz noch zu klein – zählt vorerst der Vortest"
        else:
            r["ok"] = False
            r["why_ok"] = f"noch zu wenig Ergebnisse ({st['n']} von mind. {TOP_MIN_N}) – kommt erst danach in die Liste"

    def quote(k):
        r, st = reasons[k], reasons[k]["st"]
        if st["n"] >= TOP_MIN_N:
            return f"Bisher {st['win']} von {st['n']} mit Gewinn ({r['basis']}), Gewinn Median {str(st['pm']).replace('.', ',')} €"
        return r.get("pre", "")

    ideas = []

    def add(e, k, why, profit):
        x = dict(e)
        q = quote(k) or ("Noch keine eigene Bilanz für diesen Grund" if not reasons[k]["st"]["n"] else
                         f"Bisher {reasons[k]['st']['win']} von {reasons[k]['st']['n']} mit Gewinn – noch nicht bewährt")
        if not reasons[k]["ok"] and reasons[k]["st"]["n"] >= TOP_MIN_N:
            q = f"Bisher {reasons[k]['st']['win']} von {reasons[k]['st']['n']} mit Gewinn, Gewinn Median {str(reasons[k]['st']['pm']).replace('.', ',')} € – noch nicht bewährt"
        x.update({"why": why, "src": reasons[k]["src"], "rk_": k, "q": q, "pp": profit})
        (ideas if reasons[k]["ok"] else watch_ideas).append(x)

    # Karten je Grund sammeln; bewährte Gründe -> Top-Liste, noch nicht bewährte -> "nur beobachten"
    pick = {"ca": [], "gn": [], "rg": [], "sr": [], "dl": []}
    for e in cand:
        if e.get("f") or e["p"] is None:
            continue
        if ca(e):
            pick["ca"].append(e)
        elif gn(e):
            pick["gn"].append(e)
    watch_ideas = []
    for k in ("ca", "gn"):
        for e in sorted(pick[k], key=lambda e: -e["p"])[:TOP_PER_SRC]:
            up = f"+{round(e['ch'] * 100)} %" if e.get("ch") is not None else "gestiegen"
            why = (f"US-Preis {up}, Cardmarket zieht schon an ({'+' if (e.get('euch') or 0) >= 0 else ''}{round((e.get('euch') or 0) * 100)} %)."
                   if k == "ca" else
                   f"US-Preis {up}; neuere Karte ({(e.get('rd') or '')[:4]}), US-Preis {str(round(e['new'] / e['eur'], 1)).replace('.', ',')}× so hoch wie Cardmarket.")
            add(e, k, why, e["p"])
    # Reprint-Lücke: Vortest gilt nur für Masters-Sets/Bonusblätter – Precon-Nachdrucke nur "beobachten"
    for e in [e for e in rg if e["safe"] and e.get("l") != "r" and e.get("p") is not None][:TOP_PER_SRC]:
        if "pc" in e["fl"]:
            x = dict(e)
            x.update({"why": f"Günstiger Precon-Nachdruck ({e['set']}): {str(e['eur']).replace('.', ',')} € statt im Mittel "
                             f"{str(e['ol']).replace('.', ',')} € für ältere Drucke.", "src": "Reprint-Lücke", "rk_": "rg",
                      "q": "Precon-Nachdrucke sind ungetestet – im Vortest erholten sie sich deutlich seltener", "pp": e["p"]})
            watch_ideas.append(x)
            continue
        add(e, "rg", f"Günstiger Nachdruck ({e['set']}): {str(e['eur']).replace('.', ',')} € statt im Mittel "
                     f"{str(e['ol']).replace('.', ',')} € für ältere Drucke (Lücke {round((1 - e['gap']) * 100)} %).", e["p"])
    for e in [e for e in sr if not e["up"] and not e.get("rp") and (e.get("eur") or 0) >= TOP_MIN_EUR
              and (e.get("rk") or 1e9) <= 5000][:TOP_PER_SRC]:
        add(e, "sr", f"{e['set']} bringt {e['nn']} neue {e['th']}-Karten (gespoilert ab "
                     f"{'.'.join(reversed(e['sd'].split('-')))}) – diese Karte ist seitdem kaum gestiegen.", None)
    if reasons["dl"]["ok"]:   # Dauerläufer ohne Bilanz nicht beobachten (zu viele Karten, eigener Tab)
        for e in [e for e in dl if not e["f"] and e.get("l") != "r"][:TOP_PER_SRC]:
            add(e, "dl", f"Cardmarket-Preis steigt seit 90 Tagen stetig (+{round(e['ch'] * 100)} %).", None)
    ideas.sort(key=lambda x: -(x["pp"] if x["pp"] is not None else 0))
    ideas = ideas[:TOP_MAX]
    watch_ideas.sort(key=lambda x: -(x["pp"] if x["pp"] is not None else 0))
    watch_ideas = watch_ideas[:TOP_WATCH]
    top = {"items": ideas, "watch": watch_ideas, "reasons": {k: {kk: v for kk, v in r.items()} for k, r in reasons.items()},
           "min_n": TOP_MIN_N, "min_win": TOP_MIN_WIN, "max": TOP_MAX}
    print(f"Top-Kaufideen: {len(ideas)} Karten, {len(watch_ideas)} zum Beobachten; Gründe: " +
          "; ".join(f"{k} {'ok' if r['ok'] else 'raus'} ({r['why_ok']})" for k, r in reasons.items()))

    # Wochen-Schnappschuss für den Langzeit-Verlauf: {"d": [Daten], "p": {id: [[usd, usd_foil, eur, eur_foil] je Datum]}}
    if not wk["d"] or (tday - dt.date.fromisoformat(wk["d"][-1])).days >= 7:
        wk["d"].append(today)
        n = len(wk["d"])
        for cid, s in snap.items():
            if max(x or 0 for x in s[:4]) >= WEEKLY_MIN:
                wk["p"].setdefault(cid, [])
        for cid, lst in wk["p"].items():
            lst.extend([None] * (n - 1 - len(lst)))   # fehlende Wochen auffüllen
            lst.append(snap[cid][:4] if cid in snap else None)
        keep = sum(1 for d in wk["d"] if (tday - dt.date.fromisoformat(d)).days > WEEKLY_KEEP_DAYS)
        if keep:
            wk["d"] = wk["d"][keep:]
            wk["p"] = {k: v[keep:] for k, v in wk["p"].items() if any(v[keep:])}
        print(f"Wochen-Schnappschuss gespeichert ({len(wk['d'])} Wochen, {len(wk['p'])} Karten)")
    save(f"{STORE}/weekly.json.gz", wk, gz=True)

    # Preise für Watchlist
    prices = {}
    for cid, s in snap.items():
        if max(x or 0 for x in s[:4]) < 1:
            continue
        w = base7.get(cid) or empty
        c = cards[cid]
        # [9]/[10] = erwarteter Cardmarket-Preis (Non-Foil/Foil) auf Basis ca. 7 Tage
        prices[cid] = [c["n"], c["s"], s[0], s[1], s[2], s[3], w[0], w[2], c["rl"],
                       estimate(s[2], w[2], s[0], w[0], fx)[0], estimate(s[3], w[3], s[1], w[1], fx)[0]]

    sealed_prices(guide, cards, today)

    # Kartensuche: Zusatzdaten je Karte, aufgeteilt nach erstem Zeichen der Scryfall-ID (16 kleine Dateien)
    try:
        save_look(look_ids, look_mj, cards, guide, today)
    except Exception as ex:   # darf das restliche Tool nie stoppen
        print("Kartensuche-Daten übersprungen:", ex)

    hist[today] = snap
    for d in sorted(hist)[:-HISTORY_DAYS]:
        del hist[d]

    save(f"{STORE}/history.json.gz", hist, gz=True)
    save(f"{STORE}/spikelog.json", log)
    save(f"{STORE}/cmlog.json", cmlog)
    save(f"{SITE}/prices.json", prices)
    save(f"{SITE}/dl.json", {"ok": bool(mj), "n": len(dl), "items": dl,
                             "settings": {"min_eur": DL_MIN_EUR, "min_change": DL_MIN_CHANGE, "max_drop": DL_MAX_DROP,
                                          "max_jump": DL_MAX_JUMP, "us_up": DL_US_UP, "us_down": DL_US_DOWN},
                             "weeks": len(wk["d"]), "week_from": wk["d"][0] if wk["d"] else None,
                             "res": dl_res, "logged": len(dllog), "log_from": min((x["d"] for x in dllog), default=None),
                             "markup": BUY_MARKUP, "fee": CM_FEE, "pack": PACK_EUR})
    save(f"{SITE}/data.json", {
        "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes"),
        "today": today, "base1": d1, "base7": d7, "days": len(hist), "fx": fx,
        "settings": {"min_usd": MIN_PRICE_USD, "min_change": MIN_CHANGE, "fee": CM_FEE,
                     "ship_low": SHIP_LOW_EUR, "ship_high": SHIP_HIGH_EUR, "ship_limit": SHIP_LIMIT_EUR, "pack": PACK_EUR, "min_profit": MIN_PROFIT_EUR, "markup": BUY_MARKUP,
                     "rl_min_usd": RL_MIN_PRICE_USD, "rl_min_change": RL_MIN_CHANGE,
                     "rl_min_abs": RL_MIN_ABS_USD, "rl_week_extra": RL_WEEK_EXTRA,
                     "cm_min_eur": CM_MIN_EUR, "cm_min_change": CM_MIN_CHANGE, "cm_rl_min_eur": CM_RL_MIN_EUR,
                     "cm_rl_min_change": CM_RL_MIN_CHANGE, "cm_rl_min_abs": CM_RL_MIN_ABS,
                     "cm_us_confirm": CM_US_CONFIRM, "cm_us_flat": CM_US_FLAT,
                     "hold_days": HOLD_DAYS, "hold_min": HOLD_MIN,
                     "cm_lag": CM_LAG_FACTOR, "cm_follow": CM_FOLLOW, "cm_guide": bool(guide), "staple": STAPLE_RANK},
        "cmlog": cmlog, "cmweek": cm_week,
        "rl_avg": rl_avg, "res": res,
        "log": [e for e in log if e["d"] >= (tday - dt.timedelta(days=LOG_SHOW_DAYS)).isoformat()], "week": week, "cand": cand, "ytl": ytl, "yt_info": yt_info, "tnl": tnl, "tn_info": tn_info,
        "rg": rg, "rg_res": rg_res, "rg_logged": len(rglog), "rg_from": min((x["d"] for x in rglog), default=None),
        "sf": sf, "sf_set": {"fall": SF_FALL, "max_age": SF_MAX_AGE_DAYS, "min_eur": SF_MIN_EUR, "min_n": SF_MIN_N},
        "top": top, "sr": sr, "sr_th": sr_th, "sr_res": sr_res, "sr_logged": len(srlog), "sr_from": min((x["d"] for x in srlog), default=None),
        "sr_set": {"recent": SR_RECENT_DAYS, "min_new": SR_MIN_NEW, "lift": SR_MIN_LIFT, "min_eur": SR_MIN_EUR,
                   "rank": SR_RANK, "per_theme": SR_PER_THEME, "risen": SR_RISEN},
        "rg_set": {"max_age": RG_MAX_AGE_DAYS, "min_eur": RG_MIN_EUR, "max_gap": RG_MAX_GAP, "target": RG_TARGET,
                   "min_profit": RG_MIN_PROFIT, "rank": RG_RANK, "rank_safe": RG_RANK_SAFE},
    })
    print(f"Spikes heute: {len(today_spikes)}, 7 Tage: {len(week)}, Kandidaten: {len(cand)}, "
          f"YouTube: {len(ytl)}")


if __name__ == "__main__":
    main()
