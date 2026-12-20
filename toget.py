"""Toget-trend (V7.4) – leser signalene i Telegram-gruppa og tar bare dem som går med trenden.

Regler (fra analysen av 593 signaler, des. 2025–des. 2026):
  1) Signal i fast format fra avsenderen i config (f.eks. «BTC LONG 🔼 …» / «TESLA SHORT …»).
  2) Trendsjekk: long bare når instrumentet er over EMA50 på døgn, short bare når det er under.
  3) Inngang med en gang. Stop = 1 x ATR(14) på 4-timers lys. Ingen fast mål.
  4) Lukk etter 72 timer, eller når stoppen tas.
Limit-signaler og signaler mot trenden hoppes over.

Tilstand og handelslogg lagres kryptert (toget_state.enc), fordi repoet er offentlig og innholdet
i gruppa ikke skal publiseres. Nøkkelen lages av TG_API_HASH, som bare ligger i GitHub Secrets.
"""
import base64
import hashlib
import json
import os
import re
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import arc2

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_FIL = os.path.join(BASE, "toget_state.enc")
OSLO = ZoneInfo("Europe/Oslo")
H4 = 4 * 3600 * 1000

ALIAS = {
    "BTC": "BTC", "BITCOIN": "BTC", "ETH": "ETH", "SOL": "SOL", "SUI": "SUI", "DOGE": "DOGE", "HYPE": "HYPE",
    "BNB": "BNB", "XRP": "XRP",
    "TESLA": "xyz:TSLA", "TSLA": "xyz:TSLA", "SPACEX": "xyz:SPCX", "SPCX": "xyz:SPCX", "NVIDIA": "xyz:NVDA",
    "NVDA": "xyz:NVDA", "HOOD": "xyz:HOOD", "ROBINHOOD": "xyz:HOOD", "PALANTIR": "xyz:PLTR", "PLTR": "xyz:PLTR",
    "META": "xyz:META", "S&P500": "xyz:SP500", "SP500": "xyz:SP500", "S&P": "xyz:SP500", "APPLE": "xyz:AAPL",
    "GOOGLE": "xyz:GOOGL", "AMD": "xyz:AMD", "MICRON": "xyz:MU", "AMAZON": "xyz:AMZN", "IREN": "xyz:IREN",
    "GULL": "xyz:GOLD", "GOLD": "xyz:GOLD", "SILVER": "xyz:SILVER", "NETFLIX": "xyz:NFLX", "RKLB": "xyz:RKLB",
    "MICROSOFT": "xyz:MSFT", "MSFT": "xyz:MSFT", "COINBASE": "xyz:COIN", "NQ": "xyz:XYZ100", "NASDAQ": "xyz:XYZ100",
}
OVERSKRIFT = re.compile(r"^\s*#?([A-Z&0-9 \.]{2,16}?)\s+(LIMIT\s+)?(LONG|SHORT)(\s+LIMIT)?\b")

STANDARD = {
    "aktiv": False,
    "gruppe_navn": "The Norsemen",
    "avsender_id": 1428499633,
    "risiko_pst": 0.25,
    "maks_apne": 3,
    "stop_atr": 1.0,
    "maks_timer": 72,
    "maks_forsinkelse_min": 30,
    "giring": {"BTC": 5, "xyz:SPCX": 5},
    "standard_giring": 2,
    "kun_krypto": False,
}


def oppsett(cfg):
    a = dict(STANDARD)
    a.update(cfg.get("toget") or {})
    k = cfg.get("konto") or {}
    a["konto_usd"] = float(a.get("konto_usd") or k.get("storrelse_usd", 5000))
    a["maks_margin_pst"] = float(a.get("maks_margin_pst") or k.get("maks_posisjon_pst", 25))
    a["avgift_pst"] = float(k.get("avgift_rundtur_pst", 0.09))
    return a


# ----------------------------------------------------------------------------
# Kryptert tilstand
# ----------------------------------------------------------------------------
def _fernet():
    from cryptography.fernet import Fernet
    hemmelig = os.environ.get("TG_API_HASH", "")
    if not hemmelig:
        raise RuntimeError("TG_API_HASH mangler")
    nokkel = base64.urlsafe_b64encode(hashlib.sha256(("arc-toget|" + hemmelig).encode()).digest())
    return Fernet(nokkel)


def les_state():
    if not os.path.exists(STATE_FIL):
        return {}
    try:
        with open(STATE_FIL, "rb") as f:
            return json.loads(_fernet().decrypt(f.read()).decode())
    except Exception as e:  # noqa: BLE001
        print(f"[Toget] kunne ikke lese tilstand ({e}); starter på nytt")
        return {}


def lagre_state(s):
    with open(STATE_FIL, "wb") as f:
        f.write(_fernet().encrypt(json.dumps(s, ensure_ascii=False).encode()))


# ----------------------------------------------------------------------------
# Tolking av signaler
# ----------------------------------------------------------------------------
def tolk(tekst):
    """Gir {"navn", "coin", "lng", "limit"} eller None."""
    if not tekst or "Liquidated" in tekst:
        return None
    g = OVERSKRIFT.match(tekst.split("\n")[0])
    if not g:
        return None
    navn = re.sub(r"\s+\d+X$", "", g.group(1).strip())
    if navn not in ALIAS:
        return None
    limit = bool(g.group(2) or g.group(4) or re.search(r"\blimit\b", tekst, re.I))
    return {"navn": navn, "coin": ALIAS[navn], "lng": g.group(3) == "LONG", "limit": limit}


def hent_meldinger(a, st, avsendere=None, bilder_fra=None, maks_bilder=12):
    """Nye meldinger fra avsenderne siden sist (standard: Thomas). Krever TG_API_ID, TG_API_HASH og TG_SESSION."""
    avsendere = set(avsendere or [a["avsender_id"]])
    from telethon.sessions import StringSession
    from telethon.sync import TelegramClient
    api_id = int(os.environ["TG_API_ID"]); api_hash = os.environ["TG_API_HASH"]; sesjon = os.environ["TG_SESSION"]
    ut = []
    with TelegramClient(StringSession(sesjon), api_id, api_hash) as klient:
        gid = st.get("gruppe_id")
        if not gid:
            for d in klient.iter_dialogs():
                if d.name and d.name.strip().lower().startswith(a["gruppe_navn"].lower()):
                    gid = d.id
                    break
            if not gid:
                raise RuntimeError(f"Fant ikke gruppa «{a['gruppe_navn']}» blant dialogene")
            st["gruppe_id"] = gid
        siste = st.get("siste_id")
        if siste is None:  # første kjøring: bare merk hvor vi er
            m = klient.get_messages(gid, limit=1)
            st["siste_id"] = m[0].id if m else 0
            return []
        for m in klient.iter_messages(gid, min_id=siste, reverse=True, limit=500):
            st["siste_id"] = max(st["siste_id"], m.id)
            if m.sender_id not in avsendere or m.fwd_from:
                continue
            rad = {"id": m.id, "fra": m.sender_id, "t": int(m.date.timestamp() * 1000), "tekst": m.message or ""}
            if bilder_fra and m.sender_id in bilder_fra and getattr(m, "photo", None) and maks_bilder > 0:
                try:
                    data = klient.download_media(m, file=bytes)
                    if data and len(data) < 4_500_000:
                        rad["bilde"] = base64.b64encode(data).decode()
                        rad["mime"] = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
                        maks_bilder -= 1
                except Exception as e:  # noqa: BLE001
                    print(f"[Telegram] kunne ikke laste ned bilde: {e}")
            ut.append(rad)
    return ut


# ----------------------------------------------------------------------------
# Kursdata
# ----------------------------------------------------------------------------
def trend_og_atr(coin, naa):
    d1 = [x for x in arc2.hent(coin, "1d", 400) if x["t"] + 86400000 <= naa]
    c4 = arc2.hent(coin, "4h", 60)
    lukket = [x for x in c4 if x["t"] + H4 <= naa]
    if len(d1) < 60 or len(lukket) < 16:
        return None, None, c4
    e = arc2.ema([x["c"] for x in d1], 50)[-1]
    over = d1[-1]["c"] > e
    tr = [max(lukket[j]["h"] - lukket[j]["l"], abs(lukket[j]["h"] - lukket[j - 1]["c"]), abs(lukket[j]["l"] - lukket[j - 1]["c"]))
          for j in range(len(lukket) - 14, len(lukket))]
    return over, sum(tr) / 14, c4


def giring(a, coin):
    return a["giring"].get(coin, a["standard_giring"])


# ----------------------------------------------------------------------------
# Kjøring
# ----------------------------------------------------------------------------
def lukk(a, st, coin, pris, T, grunn, ntfy, send=True):
    p = st["pos"].pop(coin)
    lng = p["lng"]
    brutto = p["mengde"] * ((pris - p["inngang"]) if lng else (p["inngang"] - pris))
    pnl = brutto - p["mengde"] * p["inngang"] * a["avgift_pst"] / 100
    r = pnl / p["risiko_usd"] if p["risiko_usd"] else 0
    st.setdefault("handler", []).append({"inn": p["t0"], "ut": T, "navn": p["navn"], "lng": lng, "inngang": p["inngang"],
                                         "utgang": pris, "grunn": grunn, "pnl": round(pnl, 2), "r": round(r, 2),
                                         "advarsler": p.get("advarsler") or [], "ai": (p.get("ai") or {}).get("vurdering", "")})
    if not send:
        return
    retn = "LONG" if lng else "SHORT"
    if grunn == "stop":
        tittel, hva = f"🛑 STOP {p['navn']} {retn} · {r:+.1f}R · Toget", "Stop tatt – ligger stoppen inne, er du ute"
    else:
        tittel, hva = f"{'✅' if pnl >= 0 else '❌'} LUKK {p['navn']} {retn} · {r:+.1f}R · Toget", "⏰ 72 t gått – lukk nå"
    linjer = [hva, f"Pris {arc2.fmt(pris)} (entry {arc2.fmt(p['inngang'])})", f"Resultat {r:+.2f}R ({arc2.usd_kort(pnl, fortegn=True)})"]
    ntfy(tittel, "\n".join(linjer), 5 if grunn != "stop" else 4, [])


def kjor(cfg, ntfy, arc_state=None, naa_ms=None, meldinger=None, send=True, st=None):
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return 0
    eget = st is None
    st = les_state() if eget else st
    st.setdefault("pos", {})
    naa = naa_ms or int(time.time() * 1000)
    sendt = 0
    # 1) utganger: tid og stop
    for coin, p in list(st["pos"].items()):
        try:
            c4 = arc2.hent(coin, "15m", 320)
        except Exception as e:  # noqa: BLE001
            print(f"[Toget] {p['navn']}: kunne ikke hente lys: {e}")
            continue
        for x in c4:
            if x["t"] < p["t0"]:
                continue
            if (x["l"] <= p["stop"]) if p["lng"] else (x["h"] >= p["stop"]):
                px = min(p["stop"], x["o"]) if p["lng"] else max(p["stop"], x["o"])
                lukk(a, st, coin, px, max(x["t"], p["t0"]), "stop", ntfy, send); sendt += 1
                break
        if coin in st["pos"] and naa >= p["t0"] + a["maks_timer"] * 3600 * 1000:
            lukk(a, st, coin, c4[-1]["c"], naa, "tid", ntfy, send); sendt += 1
    # 2) nye signaler
    try:
        nye = meldinger if meldinger is not None else hent_meldinger(a, st)
    except Exception as e:  # noqa: BLE001
        print(f"[Toget] kunne ikke lese Telegram: {e}")
        nye = []
    arc_pos = ((arc_state or {}).get("arc2") or {}).get("pos", {})
    for m in nye:
        s = tolk(m["tekst"])
        if not s:
            continue
        retn = "LONG" if s["lng"] else "SHORT"
        if a.get("kun_krypto") and s["coin"].startswith("xyz:"):
            print(f"[Toget] {s['navn']} {retn}: aksje/råvare og kun_krypto er på, hoppet over"); continue
        if s["limit"]:
            print(f"[Toget] {s['navn']} {retn}: limit-signal, hoppet over"); continue
        if naa - m["t"] > a["maks_forsinkelse_min"] * 60 * 1000:
            print(f"[Toget] {s['navn']} {retn}: for gammelt, hoppet over"); continue
        if s["coin"] in st["pos"] or len(st["pos"]) >= a["maks_apne"]:
            print(f"[Toget] {s['navn']} {retn}: allerede åpen / maks antall, hoppet over"); continue
        try:
            over, atr4, c4 = trend_og_atr(s["coin"], naa)
        except Exception as e:  # noqa: BLE001
            print(f"[Toget] {s['navn']}: kursdata feilet: {e}"); continue
        if over is None:
            print(f"[Toget] {s['navn']}: for lite kursdata"); continue
        if over != s["lng"]:
            print(f"[Toget] {s['navn']} {retn}: mot trenden, hoppet over"); continue
        pris = c4[-1]["c"]
        stop = pris - a["stop_atr"] * atr4 if s["lng"] else pris + a["stop_atr"] * atr4
        risiko = a["konto_usd"] * a["risiko_pst"] / 100
        mengde = risiko / abs(pris - stop)
        g = giring(a, s["coin"])
        maks_eksp = a["konto_usd"] * a["maks_margin_pst"] / 100 * g
        if mengde * pris > maks_eksp:
            mengde = maks_eksp / pris
        risiko = mengde * abs(pris - stop); eksp = mengde * pris
        try:
            import sjekk
            adv = sjekk.advarsler(cfg, s["coin"], pris, stop, c4, naa, sjekk_stop=False)
            info = sjekk.thomas_info(m["tekst"])
        except Exception as ex:  # noqa: BLE001
            print(f"[Toget] sjekk feilet: {ex}"); adv, info = [], None
        st["pos"][s["coin"]] = {"navn": s["navn"], "lng": s["lng"], "inngang": pris, "stop": stop, "t0": naa,
                                "mengde": mengde, "risiko_usd": risiko, "advarsler": adv, "info": info}
        k = None
        if send:
            try:
                import ai_kommentar
                k = ai_kommentar.kommenter(cfg, "Toget-trend", s["navn"], s["lng"], "signal fra Thomas, filtrert med trend, stop 1 ATR, lukkes etter 72 t",
                                           pris, stop, c4, "instrumentet er " + ("over" if over else "under") + " EMA50 på døgn", adv,
                                           ekstra="Thomas sin melding: " + m["tekst"][:300])
            except Exception as ex:  # noqa: BLE001
                print(f"[Toget] AI-kommentar feilet: {ex}")
            st["pos"][s["coin"]]["ai"] = k
        lt = datetime.fromtimestamp((naa + a["maks_timer"] * 3600 * 1000) / 1000, OSLO)
        lukk_tid = ["man", "tir", "ons", "tor", "fre", "lør", "søn"][lt.weekday()] + lt.strftime(" %H:%M")
        linjer = [
            f"Entry {arc2.fmt(pris)}",
            f"SL {arc2.fmt(stop)} ({(stop - pris) / pris * 100:+.1f} %, 1 ATR)",
            f"TP – lukk {lukk_tid} (varsel kommer)",
            f"Størrelse {arc2.usd_kort(eksp)} ({g}x), margin {arc2.usd_kort(eksp / g)}",
            f"Risiko {arc2.usd_kort(risiko)}",
            "Trend: " + ("over" if over else "under") + " EMA50 døgn ✔️",
        ]
        if info:
            linjer.append("ℹ️ " + info.replace("Thomas skrev: ", "Thomas: "))
        linjer += ["⚠️ " + x for x in adv]
        try:
            import ai_kommentar
            linjer += ai_kommentar.linjer(k)
        except Exception:  # noqa: BLE001
            pass
        if s["coin"] in arc_pos:
            linjer.append("Merk: ARC 2.0 har allerede en posisjon i dette instrumentet.")
        if send:
            ntfy(f"🚂 {'📈 LONG' if s['lng'] else '📉 SHORT'} {s['navn']} {g}x · Toget", "\n".join(linjer), 5, [])
        sendt += 1
    st["handler"] = st.get("handler", [])[-500:]
    if eget:
        lagre_state(st)
    apne = ", ".join("%s %s" % (v["navn"], "long" if v["lng"] else "short") for v in st["pos"].values()) or "ingen"
    print(f"[Toget] åpne papirposisjoner: {apne}; varsler {sendt}")
    return sendt


def rapport_linjer(cfg, dato=None):
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return []
    try:
        st = les_state()
    except Exception:  # noqa: BLE001
        return []
    dato = dato or datetime.now(OSLO).strftime("%Y-%m-%d")
    h = st.get("handler", [])
    idag = [x for x in h if datetime.fromtimestamp(x["ut"] / 1000, OSLO).strftime("%Y-%m-%d") == dato]
    linjer = [f"Toget-trend (papir, {a['risiko_pst']} % risiko):"]
    if idag:
        s = sum(x["pnl"] for x in idag)
        linjer.append(f"Lukket i dag: {len(idag)} handler, {s:+.2f} USD")
        for x in idag:
            linjer.append(f"  {x['navn']} {'long' if x['lng'] else 'short'}: {x['r']:+.2f} R ({x['grunn']})")
    else:
        linjer.append("Ingen lukkede handler i dag.")
    for p in st.get("pos", {}).values():
        linjer.append(f"Åpen: {p['navn']} {'long' if p['lng'] else 'short'} fra {arc2.fmt(p['inngang'])}, lukkes {arc2.tid_oslo(p['t0'] + a['maks_timer'] * 3600 * 1000)}")
    if h:
        linjer.append(f"Totalt: {len(h)} handler, {sum(1 for x in h if x['pnl'] > 0)} i pluss, {sum(x['pnl'] for x in h):+.2f} USD")
        med = [x for x in h if x.get("advarsler")]
        if med:
            uten = [x for x in h if not x.get("advarsler")]
            linjer.append(f"Med ⚠️: {len(med)} handler, {sum(x['r'] for x in med):+.1f} R · uten: {len(uten)}, {sum(x['r'] for x in uten):+.1f} R")
        ai = [x for x in h if x.get("ai")]
        if ai:
            linjer.append("AI-vurdering: " + " · ".join(
                f"{v} {len([x for x in ai if x['ai'] == v])} ({sum(x['r'] for x in ai if x['ai'] == v):+.1f} R)"
                for v in ("grønn", "gul", "rød") if any(x["ai"] == v for x in ai)))
    return linjer
