"""GØKKI (V7.2) – papirtest av tradene Gøkki skriver om i Telegram-gruppa.

Gøkki poster ikke signaler i fast format, så modulen leser vanlig chat og plukker ut meldinger der han sier
at han går inn («Longer mer btc nå», «Kjører en short nå jeg», «Short her»). Spørsmål, «om/viss/venter»
og meldinger om andre hoppes over. Instrument er BTC hvis ikke noe annet er nevnt.

Hver inngang føres som en papirhandel med samme regler som backtesten:
stop 1 x ATR(14) på 4 t, lukk etter 72 timer, eller når han går motsatt vei i samme instrument.
Trenden (EMA50 på døgn) lagres for hver handel, så vi ser om han treffer best med eller mot trenden.
Ingen handelsvarsler som standard (gokki.varsler = false) – resultatet kommer i dagsrapporten.
Tilstanden lagres kryptert sammen med Toget-trend (toget_state.enc).
"""
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import arc2

OSLO = ZoneInfo("Europe/Oslo")
STANDARD = {
    "aktiv": True,
    "avsender_id": 7510918150,
    "varsler": False,
    "risiko_pst": 0.25,
    "stop_atr": 1.0,
    "maks_timer": 72,
    "maks_forsinkelse_min": 30,
}
COIN = {"btc": "BTC", "bitcoin": "BTC", "eth": "ETH", "sol": "SOL", "hype": "HYPE", "sui": "SUI", "xrp": "XRP",
        "doge": "DOGE", "bnb": "BNB", "tesla": "xyz:TSLA", "tsla": "xyz:TSLA", "nvda": "xyz:NVDA",
        "nvidia": "xyz:NVDA", "gull": "xyz:GOLD", "gold": "xyz:GOLD"}
NEI = re.compile(r"\?|\bikke\b|\bviss\b|\bvis\b|\bom\b|\bhvis\b|\bventer\b|\bavventer\b|\bvurderer\b|\bgleder\b|"
                 r"\bklar for\b|\bsnart\b|\bkanskje\b|\bhadde\b|\bville\b|\bburde\b|\btenk\b|\bdu\b|\bdere\b|\bhan\b|"
                 r"\bsjefen\b|\bnærmer\b|\bfølelse\b|\bimo\b|squeeze|gutta|lete etter|muligheta?|\bholder\b|\benda\b|"
                 r"deilig|\bfor \d|liq|\bsom\b", re.I)
JA = re.compile(r"(^|\b)(long!*|short!*|longer|shorter|longa|shorta|longet|shortet|joiner (long|short)|"
                r"prøver (meg på )?(en )?(liten |mini |snipe )?(\w+ )?(long|short)|går (long|short)|er (long|short)|"
                r"tok (en )?(long|short)|åpna (en )?(long|short)|åpnet (en )?(long|short)|"
                r"(long|short) (her|der|nå|alt|på|fra|btc|eth|sol|hype)|fylte på|fyllte på|inne med|entra|entry)\b", re.I)


def oppsett(cfg):
    a = dict(STANDARD)
    a.update(cfg.get("gokki") or {})
    k = cfg.get("konto") or {}
    a["konto_usd"] = float(a.get("konto_usd") or k.get("storrelse_usd", 5000))
    a["avgift_pst"] = float(k.get("avgift_rundtur_pst", 0.09))
    return a


def tolk(tekst):
    """Gir {"coin", "lng"} hvis meldingen ser ut som en inngang, ellers None."""
    t = (tekst or "").strip()
    if not t or len(t) > 160 or not JA.search(t) or NEI.search(t):
        return None
    lo = len(re.findall(r"\blong", t, re.I)); sh = len(re.findall(r"\bshort", t, re.I))
    if bool(lo) == bool(sh):
        return None
    coin = "BTC"
    for k, v in COIN.items():
        if re.search(r"\b" + k + r"\b", t.lower()):
            coin = v
            break
    return {"coin": coin, "lng": bool(lo)}


def _lukk(a, g, coin, pris, T, grunn, ntfy):
    p = g["pos"].pop(coin)
    brutto = p["mengde"] * ((pris - p["inngang"]) if p["lng"] else (p["inngang"] - pris))
    pnl = brutto - p["mengde"] * p["inngang"] * a["avgift_pst"] / 100
    r = pnl / p["risiko_usd"] if p["risiko_usd"] else 0
    g.setdefault("handler", []).append({"inn": p["t0"], "ut": T, "coin": coin, "lng": p["lng"], "med_trend": p["med_trend"],
                                        "inngang": p["inngang"], "utgang": pris, "grunn": grunn, "pnl": round(pnl, 2), "r": round(r, 2)})
    if a.get("varsler") and ntfy:
        ntfy(f"GØKKI · ut {coin} {'LONG' if p['lng'] else 'SHORT'} (papir)", f"{grunn}: {r:+.2f} R", 2, ["memo"])


def kjor(cfg, st, meldinger, ntfy=None, naa_ms=None):
    """st = den felles krypterte tilstanden (samme som Toget-trend). meldinger = nye meldinger fra Gøkki."""
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return 0
    g = st.setdefault("gokki", {}); g.setdefault("pos", {})
    naa = naa_ms or int(time.time() * 1000)
    # 1) stop og tid
    for coin, p in list(g["pos"].items()):
        try:
            c = arc2.hent(coin, "15m", 320)
        except Exception as e:  # noqa: BLE001
            print(f"[GØKKI] {coin}: kunne ikke hente lys: {e}")
            continue
        for x in c:
            if x["t"] < p["t0"]:
                continue
            if (x["l"] <= p["stop"]) if p["lng"] else (x["h"] >= p["stop"]):
                _lukk(a, g, coin, min(p["stop"], x["o"]) if p["lng"] else max(p["stop"], x["o"]), x["t"], "stop", ntfy)
                break
        if coin in g["pos"] and naa >= p["t0"] + a["maks_timer"] * 3600 * 1000:
            _lukk(a, g, coin, c[-1]["c"], naa, "tid", ntfy)
    # 2) nye innganger
    n = 0
    for m in meldinger or []:
        s = tolk(m["tekst"])
        if not s or naa - m["t"] > a["maks_forsinkelse_min"] * 60 * 1000:
            continue
        coin = s["coin"]; p = g["pos"].get(coin)
        if p and p["lng"] == s["lng"]:
            continue  # påfyll i samme retning
        try:
            over, atr4, c4 = __import__("toget").trend_og_atr(coin, naa)
        except Exception as e:  # noqa: BLE001
            print(f"[GØKKI] {coin}: kursdata feilet: {e}")
            continue
        if over is None:
            continue
        pris = c4[-1]["c"]
        if p:  # han har snudd: lukk den gamle
            _lukk(a, g, coin, pris, naa, "snudd", ntfy)
        stop = pris - a["stop_atr"] * atr4 if s["lng"] else pris + a["stop_atr"] * atr4
        risiko = a["konto_usd"] * a["risiko_pst"] / 100
        g["pos"][coin] = {"lng": s["lng"], "inngang": pris, "stop": stop, "t0": naa, "mengde": risiko / abs(pris - stop),
                          "risiko_usd": risiko, "med_trend": over == s["lng"], "tekst": m["tekst"][:80]}
        n += 1
        if a.get("varsler") and ntfy:
            ntfy(f"GØKKI · {coin} {'LONG' if s['lng'] else 'SHORT'} (papir)",
                 f"«{m['tekst'][:80]}»\n{'Med' if over == s['lng'] else 'Mot'} trenden. Ca. {arc2.fmt(pris)}, stop {arc2.fmt(stop)}", 2, ["memo"])
    g["handler"] = g.get("handler", [])[-1000:]
    print(f"[GØKKI] nye papirhandler: {n}; åpne: {', '.join(g['pos']) or 'ingen'}")
    return n


def rapport_linjer(cfg, st, dato=None):
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return []
    g = (st or {}).get("gokki") or {}
    h = g.get("handler", [])
    dato = dato or datetime.now(OSLO).strftime("%Y-%m-%d")
    idag = [x for x in h if datetime.fromtimestamp(x["ut"] / 1000, OSLO).strftime("%Y-%m-%d") == dato]
    linjer = ["GØKKI (papirtest, stop 1 ATR, 72 t):"]
    linjer.append(f"Lukket i dag: {len(idag)}, {sum(x['r'] for x in idag):+.2f} R" if idag else "Ingen lukkede handler i dag.")
    for coin, p in g.get("pos", {}).items():
        linjer.append(f"Åpen: {coin} {'long' if p['lng'] else 'short'} fra {arc2.fmt(p['inngang'])} ({'med' if p['med_trend'] else 'mot'} trend)")
    if h:
        med = [x for x in h if x["med_trend"]]; mot = [x for x in h if not x["med_trend"]]
        linjer.append(f"Totalt: {len(h)} handler, {sum(x['r'] for x in h):+.1f} R "
                      f"(med trend {len(med)}: {sum(x['r'] for x in med):+.1f} R, mot trend {len(mot)}: {sum(x['r'] for x in mot):+.1f} R)")
    return linjer
