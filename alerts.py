#!/usr/bin/env python3
"""
ARC – signaler og trading-bot (daytrading, giring og risikostyring, 24/7).

Flyt:
  1. Henter candles fra Hyperliquid/Trade.xyz-perps (samme marked som SizeProp), 24/7 for alle
     instrumenter: 15m signal, 1t nivåer + EMA50, 4t trend.
  2. KODEN finner daytrade-oppsett og regner ut entry, stop, mål, posisjonsstørrelse (med giring),
     margin og dollarrisiko. To nivåer:
       - sterk:       pullback i trendretning, brudd med trend
       - potensiell:  RISKY. Avvisning mot trenden, brudd mot trenden, eller tidlig varsel før
                      bekreftelse. Får halv risiko og egen dagsgrense.
  3. AI-en er portvakt: den får oppsettet og svarer "ta" eller "hopp". Den regner aldri penger.
  4. Du får push via ntfy med ferdige tall. Ingenting handles automatisk.

Bruk:
  python alerts.py                    # vanlig kjøring (GitHub Actions hvert 5. minutt)
  python alerts.py --test             # sjekker data, ntfy og AI
  python alerts.py --torr             # (feilsøking) viser oppsett og grunner, sender ingenting
  python alerts.py --tving            # tvinger analyse + AI + varsel nå, selv uten oppsett
  python alerts.py --tving --instrument TSLA
  python alerts.py --dagsrapport      # sender dagens paper-trade-resultat på ntfy
  python alerts.py --melding "tekst" --tittel "Oppdatering"   # egen melding til ntfy
  python alerts.py --handelstatus     # sjekk Hyperliquid-kontoen (handler ikke)
  python alerts.py --testordre        # kun testnett: åpne og lukk en liten BTC-trade
  python alerts.py --ukesrapport      # sender siste 7 dagers statistikk på ntfy (+ resultater.csv)
  python alerts.py --evaluer          # all historikk i loggen + resultater.csv, ingen ntfy

Kun logget (påvirker ikke signalene ennå): markedstrend 1t (BTC for krypto, Nasdaq-100-perp
xyz:XYZ100 for aksjer, begge logges for alle) og volum på
signal-candlen i forhold til snittet. Brukes til å teste filtre senere.
"""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

HL_URL = "https://api.hyperliquid.xyz/info"
BASE = os.path.dirname(os.path.abspath(__file__))
INTERVALL_MS = {"15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}

STATE_FIL = os.path.join(BASE, "state.json")
LOGG_FIL = os.path.join(BASE, "signaler.csv")
RESULTAT_FIL = os.path.join(BASE, "resultater.csv")

NAVN_NIVAA = {"lav": "Lav", "middels": "Middels", "hoy": "Høy"}
TYPE_NAVN = {"MOT_TREND": "mot trend", "BRUDD_MOT_TREND": "brudd mot trend", "TIDLIG": "tidlig"}
SIKKERHET_RANG = {"lav": 0, "middels": 1, "hoy": 2, "høy": 2}


# ----------------------------------------------------------------------------
# Hjelpefunksjoner
# ----------------------------------------------------------------------------
def les_config():
    with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def fmt(x):
    """Rund til 6 gjeldende siffer."""
    return float(f"{x:.6g}")


def usd(x):
    return "$" + f"{x:,.0f}".replace(",", " ")


def tid_kort(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%d.%m %H:%M")


def dato_oslo():
    return datetime.now(ZoneInfo("Europe/Oslo")).strftime("%Y-%m-%d")


def feiltekst(e, maks=200):
    """Kort, ryddig feilmelding. Skjuler alt som ligner en API-nøkkel."""
    import re

    t = f"{type(e).__name__}: {e}"
    t = re.sub(r"sk-[A-Za-z0-9_\-]{6,}", "***", t)
    t = " ".join(t.split())
    return t[:maks]


def post_json(url, payload, forsok=3, timeout=20):
    siste_feil = None
    for i in range(forsok):
        try:
            r = requests.post(url, json=payload, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception as e:  # noqa: BLE001
            siste_feil = e
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"Kall til {url} feilet: {siste_feil}")


# ----------------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------------
def hent_candles(coin, intervall, antall):
    naa = int(time.time() * 1000)
    start = naa - antall * INTERVALL_MS[intervall]
    data = post_json(
        HL_URL,
        {
            "type": "candleSnapshot",
            "req": {"coin": coin, "interval": intervall, "startTime": start, "endTime": naa},
        },
    )
    if not isinstance(data, list) or not data:
        raise ValueError(f"Ingen candles for {coin} ({intervall}): {str(data)[:150]}")
    candles = [
        {
            "t": int(x["t"]),
            "o": float(x["o"]),
            "h": float(x["h"]),
            "l": float(x["l"]),
            "c": float(x["c"]),
            "v": float(x["v"]),
        }
        for x in data
    ]
    candles.sort(key=lambda x: x["t"])
    return candles


# ----------------------------------------------------------------------------
# Indikatorer
# ----------------------------------------------------------------------------
def ema(verdier, periode):
    """EMA med SMA som startverdi. Liste like lang som input (None før start)."""
    if len(verdier) < periode:
        raise ValueError(f"For få candles for EMA{periode}: {len(verdier)}")
    k = 2 / (periode + 1)
    ut = [None] * (periode - 1)
    e = sum(verdier[:periode]) / periode
    ut.append(e)
    for v in verdier[periode:]:
        e = v * k + e * (1 - k)
        ut.append(e)
    return ut


def atr(candles, periode=14):
    """Wilder ATR."""
    if len(candles) < periode + 1:
        raise ValueError("For få candles for ATR")
    tr = []
    for i in range(1, len(candles)):
        tr.append(
            max(
                candles[i]["h"] - candles[i]["l"],
                abs(candles[i]["h"] - candles[i - 1]["c"]),
                abs(candles[i]["l"] - candles[i - 1]["c"]),
            )
        )
    a = sum(tr[:periode]) / periode
    for x in tr[periode:]:
        a = (a * (periode - 1) + x) / periode
    return a


def pivoter(candles, k):
    """Pivot-topper og -bunner: høyeste/laveste i vindu på k candles hver side."""
    punkter = []
    for i in range(k, len(candles) - k):
        h = candles[i]["h"]
        lo = candles[i]["l"]
        vindu = range(i - k, i + k + 1)
        if all(h >= candles[j]["h"] for j in vindu):
            punkter.append((i, h))
        if all(lo <= candles[j]["l"] for j in vindu):
            punkter.append((i, lo))
    return punkter


def finn_nivaaer(punkter, toleranse, min_touches):
    """Grupper pivot-punkter som ligger nær hverandre til støtte/motstand-nivåer."""
    grupper = []
    for idx, p in sorted(punkter, key=lambda x: x[1]):
        if grupper and abs(p - grupper[-1]["snitt"]) <= toleranse:
            g = grupper[-1]
            g["priser"].append(p)
            g["idx"].append(idx)
            g["snitt"] = sum(g["priser"]) / len(g["priser"])
        else:
            grupper.append({"priser": [p], "idx": [idx], "snitt": p})
    return [
        {"pris": g["snitt"], "touches": len(g["priser"]), "sist_idx": max(g["idx"])}
        for g in grupper
        if len(g["priser"]) >= min_touches
    ]


def trend_fra(candles):
    """Trend fra EMA50: pris over/under og hvilken vei EMA peker (siste 5 candles)."""
    if not candles or len(candles) < 57:
        return {"retning": "ukjent"}
    lukkede = candles[:-1]
    closes = [c["c"] for c in lukkede]
    e = ema(closes, 50)
    now = e[-1]
    stigning = (now - e[-6]) / now * 100
    over = closes[-1] > now
    if over and stigning > 0:
        retning = "opp"
    elif (not over) and stigning < 0:
        retning = "ned"
    else:
        retning = "blandet"
    return {
        "retning": retning,
        "ema50": fmt(now),
        "pris_over_ema50": over,
        "ema50_endring_5_candles_pst": round(stigning, 2),
    }


# ----------------------------------------------------------------------------
# Marked
# ----------------------------------------------------------------------------
def i_amerikansk_boerstid(inst, cfg, naa=None):
    """Er vi innenfor ordinær amerikansk børstid (vinduet i config)? Kun for aksjer, ellers None."""
    if inst.get("type") != "aksje":
        return None
    t = cfg["tid"]
    ny = (naa or datetime.now(timezone.utc)).astimezone(ZoneInfo(t["aksje_tidssone"]))
    if ny.weekday() >= 5:
        return False
    fh, fm = (int(x) for x in t["aksje_fra"].split(":"))
    th, tm = (int(x) for x in t["aksje_til"].split(":"))
    minutt = ny.hour * 60 + ny.minute
    return fh * 60 + fm <= minutt <= th * 60 + tm


def marked_apent(inst, cfg, naa=None):
    """
    Aksjene handles som perps på kryptobørs og er åpne 24/7, så som standard er alt åpent.
    Sett tid.begrens_aksjer_til_boerstid=true i config for å kun analysere aksjer i børstid.
    """
    if not cfg.get("tid", {}).get("begrens_aksjer_til_boerstid", False):
        return True
    ute = i_amerikansk_boerstid(inst, cfg, naa)
    return True if ute is None else ute


# ----------------------------------------------------------------------------
# Analyse av ett instrument
# ----------------------------------------------------------------------------
def analyser(inst, c15, c1h, c4h, cfg):
    a = cfg["analyse"]
    lukk15 = c15[:-1]  # siste candle er ikke ferdig
    lukk1h = c1h[:-1]
    pris = c15[-1]["c"]

    e1h = ema([c["c"] for c in lukk1h], 50)
    ema1h = e1h[-1]
    slope1h = (ema1h - e1h[-6]) / ema1h * 100
    atr1h = atr(lukk1h, 14)
    atr15 = atr(lukk15, 14)

    punkter = pivoter(lukk1h, a["pivot_k_1t"])
    if c4h and len(c4h) > 2 * a["pivot_k_4t"] + 3:
        lukk4h = c4h[:-1]
        punkter += [(i + 100_000, p) for i, p in pivoter(lukk4h, a["pivot_k_4t"])]
    nivaaer = finn_nivaaer(punkter, a["klynge_toleranse_atr"] * atr1h, a["min_touches"])

    over = sorted([n for n in nivaaer if n["pris"] > pris], key=lambda x: x["pris"])[:3]
    under = sorted([n for n in nivaaer if n["pris"] <= pris], key=lambda x: -x["pris"])[:3]

    return {
        "navn": inst["navn"],
        "pris": pris,
        "ema1h": ema1h,
        "ema1h_stigning_pst": slope1h,
        "atr1h": atr1h,
        "atr15": atr15,
        "trend4t": trend_fra(c4h),
        "trend1t": trend_fra(c1h),
        "trend15m": trend_fra(c15),
        "volum_x": (
            lukk15[-1]["v"] / (sum(c["v"] for c in lukk15[-21:-1]) / 20)
            if len(lukk15) >= 21 and sum(c["v"] for c in lukk15[-21:-1]) > 0
            else None
        ),
        "ema15m": ema([c["c"] for c in lukk15], 50)[-1] if len(lukk15) >= 50 else None,
        "nivaaer": nivaaer,
        "nivaa_over": [{"pris": fmt(n["pris"]), "touches": n["touches"]} for n in over],
        "nivaa_under": [{"pris": fmt(n["pris"]), "touches": n["touches"]} for n in under],
        "closed15": lukk15,
        "closed1h": lukk1h,
    }


# ----------------------------------------------------------------------------
# Handel: stop, mål, størrelse med giring
# ----------------------------------------------------------------------------
def bygg_handel(res, inst, retning, typ, sone, cfg, streng=True, risiko_faktor=1.0, min_rr=None):
    """
    Regner ut entry/stop/mål og posisjonsstørrelse.
    streng=True: returnerer (None, grunner) hvis reglene brytes.
    streng=False: returnerer alltid en handel, med brutte regler som advarsler (brukes av --tving).
    risiko_faktor: andel av vanlig risiko (potensielle signaler bruker f.eks. 0.5).
    min_rr: overstyrer analyse.min_rr (potensielle signaler kan ha et lavere krav).
    """
    a = cfg["analyse"]
    mr = a["min_rr"] if min_rr is None else min_rr
    k = cfg["konto"]
    pris = res["pris"]
    atr1h = res["atr1h"]
    sign = 1 if retning == "long" else -1
    siste = res["closed15"][-1]
    problemer = []

    buffer = a["stop_buffer_atr"] * atr1h
    if typ.startswith("BRUDD") or typ == "TIDLIG":
        stop = sone - sign * buffer
    elif retning == "long":
        stop = min(sone, siste["l"]) - buffer
    else:
        stop = max(sone, siste["h"]) + buffer

    risiko = (pris - stop) * sign  # prisavstand til stop
    if risiko <= 0:
        if streng:
            return None, ["stop havner på feil side av prisen"]
        stop = pris - sign * atr1h
        risiko = atr1h
        problemer.append("stop lå på feil side – bruker 1 ATR(1t)")

    if risiko < a["min_stop_atr"] * atr1h:
        problemer.append(f"stop for tett ({risiko / atr1h:.2f} ATR(1t), støy)")
    if risiko > a["maks_stop_atr"] * atr1h:
        problemer.append(f"stop for bred ({risiko / atr1h:.2f} ATR(1t))")

    # Mål: nærmeste nivå foran. Blokkerer nivået for tidlig, er det ikke plass til R:R.
    foran = sorted(
        [n["pris"] for n in res["nivaaer"] if (n["pris"] - pris) * sign > 0.1 * atr1h],
        key=lambda p: abs(p - pris),
    )
    nærmeste = foran[0] if foran else None
    tak = a["maks_mal_atr"] * atr1h
    if nærmeste is not None and abs(nærmeste - pris) < mr * risiko:
        problemer.append(
            f"nivå {fmt(nærmeste)} blokkerer: kun {abs(nærmeste - pris) / risiko:.1f}R til neste nivå"
        )
    mal_avstand = min(abs(nærmeste - pris), tak) if nærmeste is not None else tak
    mal = pris + sign * mal_avstand
    gevinst_pris = abs(mal - pris)
    brutto_rr = gevinst_pris / risiko

    # Størrelse
    stop_pst = risiko / pris
    giring = inst["giring"]
    risiko_budsjett = k["storrelse_usd"] * k["risiko_per_trade_pst"] / 100 * risiko_faktor
    ekspo_risiko = risiko_budsjett / stop_pst
    maks_basis = k["storrelse_usd"] * k["maks_posisjon_pst"] / 100
    maks_ekspo = maks_basis * (giring if k["maks_posisjon_er"] == "margin" else 1)
    ekspo = min(ekspo_risiko, maks_ekspo)
    margin = ekspo / giring
    tap_usd = ekspo * stop_pst
    gevinst_usd = ekspo * gevinst_pris / pris
    avgift = ekspo * k["avgift_rundtur_pst"] / 100
    netto_rr = (gevinst_usd - avgift) / (tap_usd + avgift) if (tap_usd + avgift) > 0 else 0

    if brutto_rr < mr:
        problemer.append(f"R:R {brutto_rr:.1f} under {mr}")
    if netto_rr < mr * 0.9:
        problemer.append(f"R:R etter avgifter {netto_rr:.1f} er for lavt")
    if ekspo < k["min_posisjon_usd"]:
        problemer.append(f"posisjonen blir for liten ({usd(ekspo)})")

    handel = {
        "retning": retning,
        "entry": pris,
        "stop": stop,
        "mal": mal,
        "stop_pst": stop_pst * 100,
        "rr_brutto": brutto_rr,
        "rr_netto": netto_rr,
        "giring": giring,
        "ekspo_usd": ekspo,
        "margin_usd": margin,
        "risiko_usd": tap_usd,
        "risiko_pst_konto": tap_usd / k["storrelse_usd"] * 100,
        "dagstap_andel_pst": tap_usd / (k["storrelse_usd"] * k["maks_dagstap_pst"] / 100) * 100,
        "gevinst_usd": gevinst_usd,
        "avgift_usd": avgift,
        "begrenset_av_tak": ekspo_risiko > maks_ekspo,
        "risiko_faktor": risiko_faktor,
        "advarsler": problemer,
    }
    if streng and problemer:
        return None, problemer
    return handel, problemer


# ----------------------------------------------------------------------------
# Oppsett (daytrade)
# ----------------------------------------------------------------------------
def trendfilter_ok(res, retning, cfg):
    """
    Filter for sterke oppsett: signalet må også stemme med 1t og 15m (EMA50).
      krav_1t:  "med" (1t-trend må peke samme vei), "ikke_mot" (bare ikke motsatt), "av"
      krav_15m: "bekreftelse" (siste lukkede 15m-candle på riktig side av EMA50 15m),
                "med" (15m-trenden peker samme vei), "av"
    Ukjent trend (for få candles) blokkerer ikke. Returnerer (ok, begrunnelse).
    """
    f = cfg.get("trendfilter") or {}
    if not f.get("aktiv", False):
        return True, ""
    med = "opp" if retning == "long" else "ned"
    mot = "ned" if retning == "long" else "opp"
    grunner = []
    t1 = (res.get("trend1t") or {}).get("retning", "ukjent")
    krav1 = f.get("krav_1t", "med")
    if t1 != "ukjent":
        if krav1 == "med" and t1 != med:
            grunner.append(f"1t-trend er {t1}")
        elif krav1 == "ikke_mot" and t1 == mot:
            grunner.append(f"1t-trend er {t1}")
    krav15 = f.get("krav_15m", "bekreftelse")
    t15 = (res.get("trend15m") or {}).get("retning", "ukjent")
    if krav15 == "med" and t15 != "ukjent" and t15 != med:
        grunner.append(f"15m-trend er {t15}")
    elif krav15 == "bekreftelse" and res.get("ema15m") is not None and res.get("closed15"):
        siste_close = res["closed15"][-1]["c"]
        if (retning == "long" and siste_close <= res["ema15m"]) or (retning == "short" and siste_close >= res["ema15m"]):
            grunner.append("siste 15m-candle lukket på feil side av EMA50 (15m)")
    return (not grunner), "; ".join(grunner)


def volum_ok(res, cfg, niva="sterk"):
    """
    Volumfilter: volumet på siste lukkede 15m-candle må være minst min_x ganger snittet
    av de 20 foregående. Ukjent volum (for få candles) blokkerer ikke. Returnerer (ok, grunn).
    """
    v = cfg.get("volumfilter") or {}
    if not v.get("aktiv", False):
        return True, ""
    x = res.get("volum_x")
    if x is None:
        return True, ""
    grense = v.get("min_x_potensiell" if niva == "potensiell" else "min_x", 1.0)
    if x < grense:
        return False, f"volum {x:.2f}x snittet, krever minst {grense:.1f}x"
    return True, ""


def finn_oppsett(res, inst, cfg):
    """Returnerer (oppsett, avviste). Oppsett: pullback i trendretning eller brudd med trend."""
    a = cfg["analyse"]
    avvist = []
    pris, atr1h = res["pris"], res["atr1h"]

    atr_pst = atr1h / pris * 100
    if not (a["atr_pst_min"] <= atr_pst <= a["atr_pst_maks"]):
        return [], [f"volatilitet utenfor grensene (ATR 1t = {atr_pst:.2f} % av pris)"]

    trend = res["trend4t"]["retning"]
    c = res["closed15"]
    siste, forrige = c[-1], c[-2]
    tol = a["sone_toleranse_atr"] * atr1h
    kand = [("EMA50 1t", res["ema1h"])] + [(f'nivå {fmt(n["pris"])}', n["pris"]) for n in res["nivaaer"]]
    funnet = []

    # Pullback i trendretning: wick inn i sone og lukking tilbake i trendretning
    if trend == "opp":
        k = [
            (t, z)
            for t, z in kand
            if siste["l"] <= z + tol and siste["l"] >= z - 0.5 * atr1h and siste["c"] > z and siste["c"] > siste["o"]
        ]
        if k:
            t, z = min(k, key=lambda x: abs(x[1] - siste["l"]))
            funnet.append(("PULLBACK", "long", z, f"pullback til {t}"))
        else:
            avvist.append("ingen long-pullback (4t-trend opp, men ingen bekreftet sone-touch)")
    elif trend == "ned":
        k = [
            (t, z)
            for t, z in kand
            if siste["h"] >= z - tol and siste["h"] <= z + 0.5 * atr1h and siste["c"] < z and siste["c"] < siste["o"]
        ]
        if k:
            t, z = min(k, key=lambda x: abs(x[1] - siste["h"]))
            funnet.append(("PULLBACK", "short", z, f"pullback til {t}"))
        else:
            avvist.append("ingen short-pullback (4t-trend ned, men ingen bekreftet sone-touch)")
    else:
        avvist.append(f"4t-trend er {trend}: ingen pullback-oppsett")

    # Brudd: lukker forbi nivå med margin, ikke mot 4t-trenden
    m = a["brudd_margin_atr"] * atr1h
    beste = {}
    for n in res["nivaaer"]:
        z = n["pris"]
        if forrige["c"] <= z and siste["c"] > z + m and trend != "ned":
            if "long" not in beste or n["touches"] > beste["long"][1]:
                beste["long"] = (z, n["touches"])
        if forrige["c"] >= z and siste["c"] < z - m and trend != "opp":
            if "short" not in beste or n["touches"] > beste["short"][1]:
                beste["short"] = (z, n["touches"])
    for retning, (z, touches) in beste.items():
        ord_ = "opp over" if retning == "long" else "ned under"
        funnet.append(("BRUDD", retning, z, f"brudd {ord_} {fmt(z)} ({touches} touch)"))

    oppsett = []
    for typ, retning, z, beskrivelse in funnet:
        if abs(pris - z) > a["maks_avstand_atr"] * atr1h:
            avvist.append(f"{typ} {retning}: pris har løpt for langt fra sonen")
            continue
        tf_ok, tf_grunn = trendfilter_ok(res, retning, cfg)
        if not tf_ok:
            avvist.append(f"{typ} {retning}: stoppet av trendfilteret ({tf_grunn})")
            continue
        v_ok, v_grunn = volum_ok(res, cfg, "sterk")
        if not v_ok:
            avvist.append(f"{typ} {retning}: stoppet av volumfilteret ({v_grunn})")
            continue
        handel, problemer = bygg_handel(res, inst, retning, typ, z, cfg, streng=True)
        if handel is None:
            avvist.append(f"{typ} {retning} ({beskrivelse}): " + "; ".join(problemer))
            continue
        oppsett.append(
            {
                "typ": typ,
                "retning": retning,
                "sone": z,
                "beskrivelse": beskrivelse,
                "handel": handel,
                "niva": "sterk",
                "risiko_notat": "",
            }
        )
    return oppsett, avvist


def avvisning(retning, z, siste, tol, atr1h):
    """Wick inn i sonen og lukking tilbake bort fra den, med candle i retningen."""
    if retning == "long":
        return siste["l"] <= z + tol and siste["l"] >= z - 0.5 * atr1h and siste["c"] > z and siste["c"] > siste["o"]
    return siste["h"] >= z - tol and siste["h"] <= z + 0.5 * atr1h and siste["c"] < z and siste["c"] < siste["o"]


def finn_potensielle(res, inst, cfg):
    """
    POTENSIELLE (risky) oppsett. Løsere enn de sterke, derfor halv risiko og egen dagsgrense:
      MOT_TREND        avvisning ved sterkt nivå (mange touch) mot 4t-trenden
                       (ved blandet trend: begge veier, vanlig touch-krav)
      BRUDD_MOT_TREND  brudd av sterkt nivå mot 4t-trenden
      TIDLIG           pris nærmer seg sone i trendretning, ingen bekreftelse ennå
    Returnerer (oppsett, avviste).
    """
    p = cfg.get("potensielle") or {}
    if not p.get("aktiv"):
        return [], []
    a = cfg["analyse"]
    pris, atr1h = res["pris"], res["atr1h"]
    atr_pst = atr1h / pris * 100
    if not (a["atr_pst_min"] <= atr_pst <= a["atr_pst_maks"]):
        return [], []  # begrunnelsen står allerede i avviste fra finn_oppsett

    trend = res["trend4t"]["retning"]
    retningsloes = trend not in ("opp", "ned")
    c = res["closed15"]
    siste, forrige = c[-1], c[-2]
    tol = a["sone_toleranse_atr"] * atr1h
    m = a["brudd_margin_atr"] * atr1h
    min_mot = p["min_touches_mot_trend"]
    krav_touch = a["min_touches"] if retningsloes else min_mot
    funnet = {}  # (typ, retning) -> (touches, z, beskrivelse, notat)

    def foreslaa(typ, retning, z, touches, beskrivelse, notat):
        nokk = (typ, retning)
        if nokk not in funnet or touches > funnet[nokk][0]:
            funnet[nokk] = (touches, z, beskrivelse, notat)

    if p.get("mot_trend", True):
        for n in res["nivaaer"]:
            z, t = n["pris"], n["touches"]
            if t < krav_touch:
                continue
            for retning in ("long", "short"):
                mot = (trend == "opp" and retning == "short") or (trend == "ned" and retning == "long")
                if not (mot or retningsloes):
                    continue
                if avvisning(retning, z, siste, tol, atr1h):
                    side = "støtte" if retning == "long" else "motstand"
                    if retningsloes:
                        besk = f"avvisning ved {side} {fmt(z)} ({t} touch), 4t-trend {trend}"
                        notat = f"4t-trenden er {trend}, så ingen tydelig retning"
                    else:
                        besk = f"avvisning ved {side} {fmt(z)} ({t} touch), MOT 4t-trend {trend}"
                        notat = f"går mot 4t-trenden ({trend})"
                    foreslaa("MOT_TREND", retning, z, t, besk, notat)
            # brudd mot trenden (kun når trenden er tydelig; ellers dekkes bruddet av vanlige oppsett)
            if not retningsloes and t >= min_mot:
                if trend == "ned" and forrige["c"] <= z and siste["c"] > z + m:
                    foreslaa(
                        "BRUDD_MOT_TREND", "long", z, t,
                        f"brudd opp over {fmt(z)} ({t} touch), MOT 4t-trend ned",
                        "brudd mot 4t-trenden, kan være falskt brudd",
                    )
                if trend == "opp" and forrige["c"] >= z and siste["c"] < z - m:
                    foreslaa(
                        "BRUDD_MOT_TREND", "short", z, t,
                        f"brudd ned under {fmt(z)} ({t} touch), MOT 4t-trend opp",
                        "brudd mot 4t-trenden, kan være falskt brudd",
                    )

    if p.get("tidlig", True) and trend in ("opp", "ned"):
        retning = "long" if trend == "opp" else "short"
        maks_avst = p["tidlig_avstand_atr"] * atr1h
        kand = [("EMA50 1t", res["ema1h"], 0)] + [
            (f'nivå {fmt(n["pris"])} ({n["touches"]} touch)', n["pris"], n["touches"]) for n in res["nivaaer"]
        ]
        naer = []
        for t, z, touches in kand:
            avst = (pris - z) if retning == "long" else (z - pris)
            if avst < 0 or avst > maks_avst:
                continue
            if (retning == "long" and siste["c"] <= z) or (retning == "short" and siste["c"] >= z):
                continue
            if avvisning(retning, z, siste, tol, atr1h):
                continue  # da er det en vanlig pullback, ikke tidlig
            naer.append((avst, t, z, touches))
        if naer:
            avst, t, z, touches = min(naer)
            foreslaa(
                "TIDLIG", retning, z, touches,
                f"TIDLIG: pris nærmer seg {t} ({avst / atr1h:.2f} ATR unna), ikke bekreftet",
                "ingen bekreftelse ennå, prisen kan snu før den når sonen eller gå rett gjennom",
            )

    oppsett, avvist = [], []
    for (typ, retning), (touches, z, besk, notat) in funnet.items():
        if abs(pris - z) > a["maks_avstand_atr"] * atr1h:
            avvist.append(f"potensiell {typ} {retning}: pris har løpt for langt fra sonen")
            continue
        v_ok, v_grunn = volum_ok(res, cfg, "potensiell")
        if not v_ok:
            avvist.append(f"potensiell {typ} {retning}: stoppet av volumfilteret ({v_grunn})")
            continue
        handel, problemer = bygg_handel(
            res, inst, retning, typ, z, cfg, streng=True,
            risiko_faktor=p["risiko_faktor"], min_rr=p["min_rr"],
        )
        if handel is None:
            avvist.append(f"potensiell {typ} {retning} ({besk}): " + "; ".join(problemer))
            continue
        oppsett.append(
            {
                "typ": typ,
                "retning": retning,
                "sone": z,
                "beskrivelse": besk,
                "handel": handel,
                "niva": "potensiell",
                "risiko_notat": notat,
            }
        )
    return oppsett, avvist


def manuelt_oppsett(res, inst, cfg):
    """Brukes av --tving når det ikke finnes noe ekte oppsett."""
    trend = res["trend4t"]["retning"]
    if trend == "opp":
        retning = "long"
    elif trend == "ned":
        retning = "short"
    else:
        retning = "long" if res["pris"] >= res["ema1h"] else "short"
    handel, _ = bygg_handel(res, inst, retning, "MANUELL", res["ema1h"], cfg, streng=False)
    return {
        "typ": "MANUELL",
        "retning": retning,
        "sone": res["ema1h"],
        "beskrivelse": "manuell analyse (ingen utløsende oppsett akkurat nå)",
        "handel": handel,
        "niva": "sterk",
        "risiko_notat": "",
    }


# ----------------------------------------------------------------------------
# State / cooldown
# ----------------------------------------------------------------------------
def les_state():
    try:
        with open(STATE_FIL, encoding="utf-8") as f:
            s = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        s = {}
    s.setdefault("sendt", {})
    s.setdefault("dag", {})
    return s


def lagre_state(state):
    naa = time.time()
    state["sendt"] = {k: v for k, v in state["sendt"].items() if naa - v < 3 * 86400}
    # nøklene er "ÅÅÅÅ-MM-DD" (sterke) og "ÅÅÅÅ-MM-DD|pot" (potensielle): behold de 3 siste datoene
    siste_dager = sorted({k.split("|")[0] for k in state["dag"]})[-3:]
    state["dag"] = {k: v for k, v in state["dag"].items() if k.split("|")[0] in siste_dager}
    with open(STATE_FIL, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


def nokkel(res, op):
    botte = round(op["sone"] / res["pris"] * 200)  # 0,5 %-bøtter
    return f'{res["navn"]}|{op["retning"]}|{op["typ"]}|{botte}'


# ----------------------------------------------------------------------------
# AI som portvakt
# ----------------------------------------------------------------------------
SYSTEM_PROMPT = """Du er en nøktern daytrade-assistent og portvakt. Koden har allerede funnet et \
oppsett og regnet ut entry, stop, mål og størrelse etter faste regler. Din jobb er KUN å avgjøre om \
oppsettet bør tas nå. Du skal ikke endre tall og ikke regne penger.

Du får: oppsettet, 4t-trend, EMA50 på 1t, ATR(1t), nærmeste støtte/motstand over og under, \
tidspunkt, og de siste candles ([tid, open, high, low, close, volum]).

Svar KUN med ett JSON-objekt, uten annen tekst:
{"beslutning":"ta|hopp","sikkerhet":"lav|middels|hoy","risiko":"lav|middels|hoy","begrunnelse":"én kort setning på norsk, under 15 ord",\
"advarsel":"kort tekst eller tom streng"}

"sikkerhet" er hvor sikker du er på at beslutningen din er riktig. "risiko" er din egen vurdering av hvor \
risky selve oppsettet er (hvor sannsynlig det er å feile, bli stoppet ut av støy eller snu), uavhengig av \
størrelsen: lav = rent oppsett med trenden og sterkt nivå, høy = mot trenden, ubekreftet, uryddige candles eller \
nivået er svakt. Svar alltid med begge.

Si "hopp" når: signalet går mot 4t-trenden, nivået er svakt (få touch), prisen allerede har løpt \
vekk fra sonen, siste candles er kaotiske eller store utmattelseskandler, målet møter et nytt nivå like \
foran, volumet bekrefter ikke, eller du er i tvil. "hopp" er det vanligste og riktige svaret mesteparten av \
tiden. Holdetid er normalt timer, maks ett døgn. Bruk bare tallene du har fått. Ikke finn opp nyheter.

Du får også trend_1t og trend_15m (EMA50). Peker en av dem mot oppsettets retning, er det en grunn til å \
hoppe over, særlig for sterke oppsett, og risikoen er høyere.

Instrumentene handles som perpetual futures på kryptobørs, døgnet rundt, også aksjene. Tidspunkt utenfor \
ordinær amerikansk børstid er derfor normalt og er ikke i seg selv en grunn til å hoppe over. Du får \
feltet "innenfor_ordinaer_amerikansk_boerstid" kun for aksjer: utenfor børstid kan det være tynnere \
likviditet og større hopp, ta det med i vurderingen av candles og volum.

Oppsettet har et felt "niva":
- "sterk": vanlig oppsett (pullback eller brudd i trendretning).
- "potensiell": bevisst RISKY. Det kan gå mot 4t-trenden (avvisning/brudd mot trend) eller være "TIDLIG" \
(pris nærmer seg en sone uten bekreftelse). Koden har allerede halvert risikoen. Her er du ekstra kritisk: \
svar "ta" bare når du kan peke på en konkret grunn i candles eller volum (tydelig avvisningsvik, \
utmattelse, volum som snur, nivå med mange touch). Nevn alltid i "advarsel" hva som gjør det risky. \
Er du i tvil, "hopp"."""


def spor_ai(res, inst, op, cfg):
    import anthropic  # importeres her slik at --torr virker uten nøkkel

    ai = cfg["ai"]
    h = op["handel"]
    n15, n1h = ai["candles_15m_til_ai"], ai["candles_1t_til_ai"]

    def rad(c):
        return [tid_kort(c["t"]), fmt(c["o"]), fmt(c["h"]), fmt(c["l"]), fmt(c["c"]), fmt(c["v"])]

    naa = datetime.now(timezone.utc)
    pakke = {
        "instrument": res["navn"],
        "giring": inst["giring"],
        "tidspunkt_utc": naa.strftime("%a %d.%m %H:%M"),
        **(
            {"innenfor_ordinaer_amerikansk_boerstid": i_amerikansk_boerstid(inst, cfg, naa)}
            if inst.get("type") == "aksje"
            else {}
        ),
        "trend_1t": res.get("trend1t"),
        "trend_15m": res.get("trend15m"),
        "oppsett": {
            "niva": op.get("niva", "sterk"),
            "risiko_notat": op.get("risiko_notat", ""),
            "type": op["typ"],
            "retning": op["retning"],
            "beskrivelse": op["beskrivelse"],
            "entry": fmt(h["entry"]),
            "stop": fmt(h["stop"]),
            "mal": fmt(h["mal"]),
            "rr_brutto": round(h["rr_brutto"], 2),
            "rr_netto_etter_avgift": round(h["rr_netto"], 2),
            "stop_avstand_pst": round(h["stop_pst"], 2),
            "kodens_advarsler": h["advarsler"],
        },
        "trend_4t": res["trend4t"],
        "ema50_1t": fmt(res["ema1h"]),
        "ema50_1t_endring_5_candles_pst": round(res["ema1h_stigning_pst"], 2),
        "atr_1t": fmt(res["atr1h"]),
        "pris_naa": fmt(res["pris"]),
        "nivaa_over_pris": res["nivaa_over"],
        "nivaa_under_pris": res["nivaa_under"],
        "candles_15m": [rad(c) for c in res["closed15"][-n15:]],
        "candles_1t": [rad(c) for c in res["closed1h"][-n1h:]],
    }
    klient = anthropic.Anthropic()  # leser ANTHROPIC_API_KEY fra miljøet
    svar = klient.messages.create(
        model=ai["modell"],
        max_tokens=1500,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": json.dumps(pakke, ensure_ascii=False)}],
    )
    tekst = "".join(b.text for b in svar.content if getattr(b, "type", "") == "text").strip()
    start, slutt = tekst.find("{"), tekst.rfind("}")
    if start == -1 or slutt == -1:
        blokker = ",".join(getattr(b, "type", "?") for b in svar.content) or "ingen"
        raise ValueError(
            f"AI svarte ikke med JSON (stop_reason={getattr(svar, 'stop_reason', '?')}, blokker={blokker}): {tekst[:150]}"
        )
    j = json.loads(tekst[start : slutt + 1], strict=False)
    beslutning = str(j.get("beslutning", "hopp")).lower()
    if beslutning not in ("ta", "hopp"):
        beslutning = "hopp"
    sikkerhet = str(j.get("sikkerhet", "lav")).lower()
    risiko = str(j.get("risiko", "")).lower()
    if risiko == "høy":
        risiko = "hoy"
    if risiko not in ("lav", "middels", "hoy"):
        risiko = ""
    return {
        "status": "svar",
        "beslutning": beslutning,
        "sikkerhet": sikkerhet,
        "risiko": risiko,
        "begrunnelse": str(j.get("begrunnelse", "")).strip(),
        "advarsel": str(j.get("advarsel", "")).strip(),
    }


def risikonivaa(res, op, ai_status):
    """
    Risikofaktor Lav / Middels / Høy, regnet av koden (poeng, høyere = mer risky):
      +1 TIDLIG (ikke bekreftet), +2 MOT_TREND eller BRUDD_MOT_TREND (mot 4t-trenden)
      +1 R:R etter avgifter under 2,5
      +1 høy volatilitet (ATR 1t over 1,5 % av pris)
      +1 1t-trend peker ikke samme vei som signalet, +1 siste 15m-candle på feil side av EMA50 (15m)
      +1 AI-sikkerhet lav, -1 AI-sikkerhet høy
    0 eller lavere = Lav, 1 = Middels, 2 eller mer = Høy.
    """
    poeng = {"TIDLIG": 1, "MOT_TREND": 2, "BRUDD_MOT_TREND": 2}.get(op["typ"], 0)
    if op["handel"]["rr_netto"] < 2.5:
        poeng += 1
    if res["atr1h"] / res["pris"] * 100 > 1.5:
        poeng += 1
    retn = op["handel"].get("retning")
    if retn in ("long", "short"):
        med = "opp" if retn == "long" else "ned"
        t1 = (res.get("trend1t") or {}).get("retning", "ukjent")
        if t1 != "ukjent" and t1 != med:
            poeng += 1
        if res.get("ema15m") is not None and res.get("closed15"):
            c15 = res["closed15"][-1]["c"]
            if (retn == "long" and c15 <= res["ema15m"]) or (retn == "short" and c15 >= res["ema15m"]):
                poeng += 1
    if ai_status.get("status") == "svar":
        rang = SIKKERHET_RANG.get(ai_status["sikkerhet"], 0)
        poeng += 1 if rang == 0 else (-1 if rang == 2 else 0)
    return "Lav" if poeng <= 0 else ("Middels" if poeng == 1 else "Høy")


def er_god_mulighet(op, ai_status, cfg):
    """
    GOD MULIGHET = det aller beste: sterkt oppsett (aldri potensielt), AI sier ta med høy sikkerhet
    (kan senkes i config), kodens risikofaktor er Lav og AI-en ikke vurderer risikoen som Høy.
    """
    g = cfg.get("god_mulighet") or {}
    if not g.get("aktiv", True):
        return False
    if op.get("niva", "sterk") != "sterk" or ai_status.get("status") != "svar":
        return False
    if ai_status["beslutning"] != "ta":
        return False
    if SIKKERHET_RANG.get(ai_status["sikkerhet"], 0) < SIKKERHET_RANG[g.get("min_sikkerhet", "hoy")]:
        return False
    return op.get("risikofaktor") == "Lav" and ai_status.get("risiko") != "hoy"


def ai_sier_ta(ai_status, cfg, niva="sterk"):
    """Ingen AI / AI-feil gir 'ta' (du skal ikke gå glipp av signaler fordi AI-en er nede)."""
    if ai_status["status"] != "svar":
        return True
    if niva == "potensiell":
        krav = SIKKERHET_RANG[(cfg.get("potensielle") or {}).get("min_sikkerhet", "lav")]
    else:
        krav = SIKKERHET_RANG[cfg["ai"]["min_sikkerhet"]]
    return ai_status["beslutning"] == "ta" and SIKKERHET_RANG.get(ai_status["sikkerhet"], 0) >= krav


# ----------------------------------------------------------------------------
# Varsel
# ----------------------------------------------------------------------------
PROSJEKT = "ARC"
VERSJON = "7.6"


def ntfy_send(tittel, melding, prioritet=3, tags=None):
    if not tittel.startswith(PROSJEKT):
        tittel = f"{PROSJEKT} · {tittel}"
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        raise RuntimeError("NTFY_TOPIC er ikke satt")
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    r = requests.post(
        server + "/",
        json={"topic": topic, "title": tittel, "message": melding, "priority": prioritet, "tags": tags or []},
        timeout=15,
    )
    r.raise_for_status()


def bygg_varsel(res, inst, op, ai_status, tving, ta, cfg=None):
    """Kort og ryddig varsel: retning, entry, SL, TP, R:R, størrelse og risiko. AI-tekst er valgfri."""
    h = op["handel"]
    pot = op.get("niva", "sterk") == "potensiell"
    god = bool(op.get("god_mulighet"))
    pre = ("[TEST] " if tving else "") + ("GOD MULIGHET – " if god else "") + ("POTENSIELL " if pot else "")
    tittel = f'{pre}{h["retning"].upper()} {res["navn"]} {inst["giring"]}x'
    if pot:
        tittel += " (" + TYPE_NAVN.get(op["typ"], op["typ"].lower()) + ")"
    if not ta and not tving:
        tittel += " – ikke anbefalt"
    linjer = [
        f'Entry {fmt(h["entry"])}',
        f'SL {fmt(h["stop"])} (-{h["stop_pst"]:.2f} %)',
        f'TP {fmt(h["mal"])}',
        f'R:R {h["rr_netto"]:.1f}',
        f'Størrelse {usd(h["ekspo_usd"])} ({inst["giring"]}x), margin {usd(h["margin_usd"])}',
        f'Risiko {usd(h["risiko_usd"])}'
        + (f' ({h.get("risiko_faktor", 1.0) * 100:.0f} % av vanlig)' if pot else ""),
        f'Risikofaktor: {op.get("risikofaktor", "?")} (kode)'
        + (f' | {NAVN_NIVAA[ai_status["risiko"]]} (AI)' if ai_status.get("risiko") else ""),
        f'Grunnlag: {op["beskrivelse"]}',
        f'Trend: 4t {res["trend4t"]["retning"]}, 1t {(res.get("trend1t") or {}).get("retning", "?")}, '
        f'15m {(res.get("trend15m") or {}).get("retning", "?")}'
        + (f' | Volum {res["volum_x"]:.1f}x' if res.get("volum_x") is not None else ""),
    ]
    if (cfg or {}).get("varsel", {}).get("vis_ai_begrunnelse", True):
        if ai_status.get("status") == "svar":
            if ai_status["beslutning"] == "ta":
                forste = "AI: " + {
                    "hoy": "Gir veldig god mening",
                    "høy": "Gir veldig god mening",
                    "middels": "Gir mening",
                }.get(ai_status["sikkerhet"], "Litt tvilsom, men kan gi mening")
            else:
                forste = "AI: Ikke en god trade"
            tekst = ai_status["begrunnelse"].strip()
            linjer.append(forste + (f" – {tekst}" if tekst else ""))
        elif ai_status.get("status") == "feil":
            linjer.append("AI: utilgjengelig, vurder selv" + (f" ({ai_status['feil'][:90]})" if ai_status.get("feil") else ""))
    prioritet = 3 if (pot or not ta) else 4
    if not ta:
        prioritet = 2
    if god:
        prioritet = 5
    tags = ["chart_with_upwards_trend" if h["retning"] == "long" else "chart_with_downwards_trend"]
    if god:
        tags = ["star"] + tags
    if pot:
        prioritet = min(prioritet, 3)  # risky signaler får aldri høyeste prioritet
        tags = ["warning"] + tags
    return tittel, "\n".join(linjer), prioritet, tags


LOGG_KOLONNER = [
    "tid_utc", "epoch", "instrument", "coin", "retning", "type", "entry", "stop", "mal",
    "rr_netto", "ekspo_usd", "margin_usd", "risiko_usd", "avgift_usd", "ai_beslutning",
    "ai_sikkerhet", "ai_begrunnelse", "sendt", "niva", "risikofaktor", "ai_risiko", "god_mulighet", "sone", "trend_4t", "trend_1t", "trend_15m", "btc_trend_1t", "volum_x", "nasdaq_trend_1t",
]


def sikre_loggformat():
    """Eldre signaler.csv oppgraderes med nye kolonner: gamle rader får niva = sterk og tom risikofaktor."""
    if not os.path.exists(LOGG_FIL):
        return
    with open(LOGG_FIL, newline="", encoding="utf-8") as f:
        rader = list(csv.reader(f))
    if not rader:
        return
    mangler = [k for k in LOGG_KOLONNER if k not in rader[0]]
    if not mangler:
        return
    rader[0] = rader[0] + mangler
    rader[1:] = [r + ["sterk" if k == "niva" else "" for k in mangler] for r in rader[1:]]
    with open(LOGG_FIL, "w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerows(rader)


def logg(res, inst, op, ai_status, sendt):
    sikre_loggformat()
    ny = not os.path.exists(LOGG_FIL)
    h = op["handel"]
    with open(LOGG_FIL, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if ny:
            w.writerow(LOGG_KOLONNER)
        w.writerow(
            [
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
                int(time.time()),
                res["navn"],
                inst["coin"],
                h["retning"],
                op["typ"],
                fmt(h["entry"]),
                fmt(h["stop"]),
                fmt(h["mal"]),
                f'{h["rr_netto"]:.2f}',
                f'{h["ekspo_usd"]:.0f}',
                f'{h["margin_usd"]:.0f}',
                f'{h["risiko_usd"]:.2f}',
                f'{h["avgift_usd"]:.2f}',
                ai_status.get("beslutning", ai_status["status"]),
                ai_status.get("sikkerhet", ""),
                str(ai_status.get("begrunnelse", "") or ai_status.get("feil", "")).replace("\n", " "),
                sendt,
                op.get("niva", "sterk"),
                op.get("risikofaktor", ""),
                ai_status.get("risiko", ""),
                bool(op.get("god_mulighet")),
                fmt(op["sone"]),
                res["trend4t"]["retning"],
                (res.get("trend1t") or {}).get("retning", ""),
                (res.get("trend15m") or {}).get("retning", ""),
                res.get("btc_trend") or "",
                "" if res.get("volum_x") is None else f'{res["volum_x"]:.2f}',
                res.get("nasdaq_trend") or "",
            ]
        )


# ----------------------------------------------------------------------------
# Hovedløp
# ----------------------------------------------------------------------------
def hent_og_analyser(inst, cfg):
    a = cfg["analyse"]
    c15 = hent_candles(inst["coin"], "15m", a["candles_15m"])
    c1h = hent_candles(inst["coin"], "1h", a["candles_1t"])
    try:
        c4h = hent_candles(inst["coin"], "4h", a["candles_4t"])
    except Exception as e:  # noqa: BLE001
        print(f'[{inst["navn"]}] Fikk ikke 4t-candles, kjører uten 4t-trend: {e}')
        c4h = None
    return analyser(inst, c15, c1h, c4h, cfg)


def i_stille_timer(cfg, naa=None):
    """True hvis klokka (Oslo) er innenfor stille timer, f.eks. 23:00–07:00 (kan gå over midnatt)."""
    st = cfg.get("stille_timer") or {}
    if not st.get("aktiv"):
        return False
    naa = naa or datetime.now(ZoneInfo("Europe/Oslo"))
    fh, fm = (int(x) for x in st.get("fra", "23:00").split(":"))
    th, tm = (int(x) for x in st.get("til", "07:00").split(":"))
    m, fra, til = naa.hour * 60 + naa.minute, fh * 60 + fm, th * 60 + tm
    if fra == til:
        return False
    return fra <= m < til if fra < til else (m >= fra or m < til)


def kjor(cfg, torr=False, tving=False, kun=None):
    state = les_state()
    cooldown = cfg["analyse"]["cooldown_minutter"] * 60
    maks_dag = cfg["analyse"]["maks_signaler_per_dag"]
    modus = cfg["varsel"]["modus"]
    ai_aktiv = cfg["ai"]["aktiv"] and not torr
    idag = dato_oslo()
    pot_maks = (cfg.get("potensielle") or {}).get("maks_per_dag", 4)
    feil, forsokt, antall_sendt = [], 0, 0
    markeds_trend = {}  # hentes én gang per kjøring, kun til logging

    def hent_markeds_trend(coin):
        if coin not in markeds_trend:
            try:
                markeds_trend[coin] = trend_fra(hent_candles(coin, "1h", cfg["analyse"]["candles_1t"]))["retning"]
            except Exception as e:  # noqa: BLE001
                print(f"Fikk ikke trend for {coin} (kun logging): {feiltekst(e)}")
                markeds_trend[coin] = "ukjent"
        return markeds_trend[coin]

    instrumenter = cfg["instrumenter"]
    if kun:
        instrumenter = [i for i in instrumenter if i["navn"].upper() == kun.upper()]
        if not instrumenter:
            valg = ", ".join(i["navn"] for i in cfg["instrumenter"])
            print(f"Fant ikke instrumentet «{kun}». Tilgjengelige: {valg}")
            return 1

    # ARC 2.0 (egen strategi) og Toget-trend: egne moduler med egne varsler
    if not torr and not tving and not kun:
        try:
            import arc2
            arc2.kjor(cfg, state, ntfy_send)
        except Exception as e:  # noqa: BLE001
            print(f"[ARC 2.0] FEIL: {feiltekst(e)}")
            feil.append("ARC 2.0")
        # Telegram leses én gang og fordeles: Thomas -> Toget-trend, Gøkki -> GØKKI (papirtest)
        try:
            import gokki
            import toget
            tog_cfg, gok_cfg = toget.oppsett(cfg), gokki.oppsett(cfg)
            import bilder
            bil_cfg = bilder.oppsett(cfg)
            if tog_cfg.get("aktiv") or gok_cfg.get("aktiv") or bil_cfg.get("aktiv"):
                tst = toget.les_state()
                bilde_ids = set(bil_cfg["personer"].values()) if bil_cfg.get("aktiv") else set()
                try:
                    alle = toget.hent_meldinger(tog_cfg, tst, {tog_cfg["avsender_id"], gok_cfg["avsender_id"]} | bilde_ids,
                                                bilder_fra=bilde_ids, maks_bilder=bil_cfg["maks_per_kjoring"])
                except Exception as e:  # noqa: BLE001
                    print(f"[Telegram] kunne ikke lese gruppa: {feiltekst(e)}")
                    alle = []
                toget.kjor(cfg, ntfy_send, arc_state=state, st=tst,
                           meldinger=[m for m in alle if m["fra"] == tog_cfg["avsender_id"]])
                try:
                    gokki.kjor(cfg, tst, [m for m in alle if m["fra"] == gok_cfg["avsender_id"]], ntfy_send)
                except Exception as e:  # noqa: BLE001
                    print(f"[GØKKI] FEIL: {feiltekst(e)}")
                try:
                    bilder.kjor(cfg, tst, [m for m in alle if m.get("bilde")])
                except Exception as e:  # noqa: BLE001
                    print(f"[Bilder] FEIL: {feiltekst(e)}")
                toget.lagre_state(tst)
        except Exception as e:  # noqa: BLE001
            print(f"[Toget/GØKKI] FEIL: {feiltekst(e)}")

    gammel_aktiv = (cfg.get("gammel_arc") or {}).get("aktiv", False)
    if not gammel_aktiv and not tving and not torr:
        instrumenter = []  # gamle S/R-signaler er slått av (tapte i backtesten)

    if not tving and not torr and i_stille_timer(cfg):
        st = cfg["stille_timer"]
        print(f'Stille timer ({st.get("fra")}–{st.get("til")} norsk tid): ingen analyse eller varsler nå.')
        instrumenter = []

    for inst in instrumenter:
        navn = inst["navn"]
        if not tving and not marked_apent(inst, cfg):
            print(f"{navn}: aksjemarkedet utenfor vinduet, hoppet over")
            continue
        forsokt += 1
        try:
            res = hent_og_analyser(inst, cfg)
        except Exception as e:  # noqa: BLE001
            print(f"[{navn}] FEIL ved henting/analyse: {e}")
            feil.append(navn)
            continue

        oppsett, avvist = finn_oppsett(res, inst, cfg)
        pot, pot_avvist = finn_potensielle(res, inst, cfg)
        oppsett = oppsett + pot
        avvist = avvist + pot_avvist
        print(
            f'{navn}: pris {fmt(res["pris"])}, trend 4t {res["trend4t"]["retning"]} / '
            f'1t {res["trend1t"]["retning"]} / 15m {res["trend15m"]["retning"]}, '
            f'EMA50 1t {fmt(res["ema1h"])}, ATR 1t {res["atr1h"] / res["pris"] * 100:.2f} %, '
            f"oppsett {len(oppsett) - len(pot)} (+{len(pot)} potensielle)"
        )
        if torr or tving:
            for t in avvist:
                print("   · ", t)
        if tving and not oppsett:
            oppsett = [manuelt_oppsett(res, inst, cfg)]

        kandidater = []
        for op in oppsett:
            k = nokkel(res, op)
            sist = state["sendt"].get(k)
            if tving or sist is None or time.time() - sist >= cooldown:
                kandidater.append((k, op))
        if not kandidater:
            continue
        # sterke oppsett går foran potensielle; innenfor samme nivå vinner best R:R etter avgifter
        k, op = max(
            kandidater,
            key=lambda x: (x[1].get("niva", "sterk") == "sterk", x[1]["handel"]["rr_netto"]),
        )
        h = op["handel"]
        niva = op.get("niva", "sterk")
        dagnokkel = idag if niva == "sterk" else idag + "|pot"
        dagsgrense = maks_dag if niva == "sterk" else pot_maks
        antall_idag = state["dag"].get(dagnokkel, 0)

        if torr:
            print(
                f'   -> [{niva}] {h["retning"].upper()} {op["beskrivelse"]}: entry {fmt(h["entry"])}, stop {fmt(h["stop"])}, '
                f'mål {fmt(h["mal"])}, R:R {h["rr_netto"]:.1f}, posisjon {usd(h["ekspo_usd"])} '
                f'({inst["giring"]}x, margin {usd(h["margin_usd"])}), risiko {usd(h["risiko_usd"])}'
            )
            continue

        if not tving and antall_idag >= dagsgrense:
            print(f"   {navn}: dagens grense på {dagsgrense} {niva}e signaler er nådd, hoppet over")
            continue

        res["btc_trend"] = hent_markeds_trend("BTC")
        res["nasdaq_trend"] = hent_markeds_trend(cfg.get("marked", {}).get("nasdaq_coin", "xyz:XYZ100"))
        ai_status = {"status": "ikke_brukt"}
        if ai_aktiv:
            try:
                ai_status = spor_ai(res, inst, op, cfg)
                print(f'   AI: {ai_status["beslutning"]} ({ai_status["sikkerhet"]}): {ai_status["begrunnelse"]}')
            except Exception as e:  # noqa: BLE001
                melding = feiltekst(e)
                print(f"[{navn}] AI-feil (sender oppsettet uten AI-vurdering): {melding}")
                ai_status = {"status": "feil", "feil": melding}

        ta = ai_sier_ta(ai_status, cfg, niva)
        op["risikofaktor"] = risikonivaa(res, op, ai_status)
        op["god_mulighet"] = (not tving) and er_god_mulighet(op, ai_status, cfg)
        send = tving or ta or modus == "alle"
        suksess = True
        if send:
            tittel, melding, prio, tags = bygg_varsel(res, inst, op, ai_status, tving, ta, cfg)
            try:
                ntfy_send(tittel, melding, prio, tags)
                antall_sendt += 1
                if ta and not tving:
                    state["dag"][dagnokkel] = antall_idag + 1
            except Exception as e:  # noqa: BLE001
                print(f"[{navn}] FEIL ved ntfy: {e}")
                feil.append(navn)
                suksess = False
        # automatisk handel: bare GOD MULIGHET, bare når handel er slått på i config
        if (
            send and suksess and op.get("god_mulighet") and not tving
            and (cfg.get("handel") or {}).get("aktiv")
        ):
            try:
                import handel as handelsmodul
                handelsmodul.utfor(cfg, inst, h, ntfy_send)
            except Exception as e:  # noqa: BLE001  (handel skal aldri stoppe varslingen)
                print(f"[{navn}] Handel kunne ikke startes: {feiltekst(e)}")
        if not tving:
            if suksess:
                # alle oppsett for dette instrumentet settes i cooldown, ikke bare det beste,
                # ellers ville et alternativt oppsett utløst nytt AI-kall og varsel fem minutter senere
                for kk, _ in kandidater:
                    state["sendt"][kk] = time.time()
            logg(res, inst, op, ai_status, send and suksess)

    dr = cfg.get("dagsrapport") or {}
    if dr.get("aktiv") and not torr and not tving and not kun:
        naa_oslo = datetime.now(ZoneInfo("Europe/Oslo"))
        hh, mm = (int(x) for x in dr.get("tid", "23:30").split(":"))
        if naa_oslo.hour * 60 + naa_oslo.minute >= hh * 60 + mm and state.get("rapport_dato") != idag:
            try:
                dagsrapport(cfg, idag)
                state["rapport_dato"] = idag
            except Exception as e:  # noqa: BLE001
                print(f"Dagsrapport feilet (prøver igjen neste kjøring): {feiltekst(e)}")
        if (
            gammel_aktiv
            and dr.get("ukesrapport_sondag", True)
            and naa_oslo.weekday() == 6
            and naa_oslo.hour * 60 + naa_oslo.minute >= hh * 60 + mm
            and state.get("ukesrapport_dato") != idag
        ):
            try:
                ukesrapport(cfg)
                state["ukesrapport_dato"] = idag
            except Exception as e:  # noqa: BLE001
                print(f"Ukesrapport feilet (prøver igjen neste kjøring): {feiltekst(e)}")

    lagre_state(state)
    print(f"{PROSJEKT} V{VERSJON} ferdig. Varsler sendt: {antall_sendt}. Feil: {len(feil)} {feil if feil else ''}")
    return 1 if (forsokt > 0 and len(feil) >= forsokt) else 0


# ----------------------------------------------------------------------------
# Evaluering av tidligere signaler
# ----------------------------------------------------------------------------
def les_logg():
    if not os.path.exists(LOGG_FIL):
        return []
    with open(LOGG_FIL, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _med(trend, retning):
    """'ja' hvis trenden peker samme vei som signalet, 'nei' hvis ikke, '' hvis ukjent/ikke logget."""
    if not trend or trend == "ukjent":
        return ""
    return "ja" if trend == ("opp" if retning == "long" else "ned") else "nei"


def _volum_gruppe(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return ""
    return "hoyt" if x >= 1.5 else "normalt"


def simuler(cfg, rader, alle_rader=None):
    """Paper trade: hva ville hvert logget signal gitt? Returnerer liste med resultater."""
    alle_rader = alle_rader or rader
    maks_timer = cfg["analyse"].get("evaluer_maks_timer", 24)
    naa_ms = int(time.time() * 1000)
    cache = {}
    ut = []
    for r in rader:
        try:
            epoch_ms = int(r["epoch"]) * 1000
            coin = r["coin"]
            retning = r["retning"]
            entry, stop, mal = float(r["entry"]), float(r["stop"]), float(r["mal"])
            risiko_usd, avgift_usd = float(r["risiko_usd"]), float(r["avgift_usd"])
        except (KeyError, ValueError):
            continue
        if coin not in cache:
            tidligste = min(int(x["epoch"]) for x in alle_rader if x["coin"] == coin) * 1000
            antall = min(4900, int((naa_ms - tidligste) / INTERVALL_MS["15m"]) + 8)
            try:
                cache[coin] = hent_candles(coin, "15m", antall)
            except Exception as e:  # noqa: BLE001
                print(f"Kunne ikke hente candles for {coin}: {e}")
                cache[coin] = None
        candles = cache[coin]
        if not candles:
            continue

        sign = 1 if retning == "long" else -1
        start = (epoch_ms // INTERVALL_MS["15m"] + 1) * INTERVALL_MS["15m"]
        slutt = start + maks_timer * 3_600_000
        resultat, siste_close = None, None
        for c in candles:
            if c["t"] < start:
                continue
            if c["t"] >= slutt or c["t"] + INTERVALL_MS["15m"] > naa_ms:
                break
            siste_close = c["c"]
            traff_stop = c["l"] <= stop if sign == 1 else c["h"] >= stop
            traff_mal = c["h"] >= mal if sign == 1 else c["l"] <= mal
            if traff_stop:  # begge i samme candle regnes konservativt som stop
                resultat = "stop"
                break
            if traff_mal:
                resultat = "mal"
                break
        if resultat is None:
            resultat = "utlopt" if naa_ms >= slutt else "pagar"

        risiko_pris = abs(entry - stop)
        if resultat == "mal":
            rr = abs(mal - entry) / risiko_pris
        elif resultat == "stop":
            rr = -1.0
        elif resultat == "utlopt":
            rr = sign * ((siste_close if siste_close is not None else entry) - entry) / risiko_pris
        else:
            rr = None
        r_netto = None if rr is None else rr - (avgift_usd / risiko_usd if risiko_usd else 0)
        ut.append(
            {
                "tid_utc": r["tid_utc"],
                "instrument": r["instrument"],
                "retning": retning,
                "type": r["type"],
                "niva": r.get("niva") or "sterk",
                "risikofaktor": r.get("risikofaktor") or "",
                "god": "ja" if r.get("god_mulighet") == "True" else "",
                "trend_1t": r.get("trend_1t") or "",
                "med_1t": (
                    ""
                    if not r.get("trend_1t") or r.get("trend_1t") == "ukjent"
                    else ("ja" if r["trend_1t"] == ("opp" if r["retning"] == "long" else "ned") else "nei")
                ),
                "med_15m": _med(r.get("trend_15m"), retning),
                "med_btc": _med(r.get("btc_trend_1t"), retning),
                "med_nasdaq": _med(r.get("nasdaq_trend_1t"), retning),
                "med_marked": _med(
                    r.get("nasdaq_trend_1t") if r.get("coin", "").startswith("xyz:") else r.get("btc_trend_1t"),
                    retning,
                ),
                "volum": _volum_gruppe(r.get("volum_x")),
                "ai_beslutning": r["ai_beslutning"],
                "resultat": resultat,
                "r_netto": "" if r_netto is None else f"{r_netto:.2f}",
                "usd": "" if r_netto is None else f"{r_netto * risiko_usd:.2f}",
                "sendt": r.get("sendt") == "True",
                "epoch": int(r["epoch"]),
            }
        )
    return ut


def bygg_dagsrapport(ut, dato_tekst):
    """Lager (tittel, tekst, prioritet, tags) av simulerte resultater for én dag. Kun sendte signaler teller."""
    sendte = [x for x in ut if x["sendt"]]
    hoppet = [x for x in ut if not x["sendt"] and x["usd"] != ""]
    ferdige = [x for x in sendte if x["usd"] != ""]
    pagar = [x for x in sendte if x["usd"] == ""]
    if not sendte:
        return f"Dagsresultat {dato_tekst}: ingen signaler", "Ingen signaler ble sendt i dag.", 2, ["zzz"]
    sum_usd = sum(float(x["usd"]) for x in ferdige)
    mal = sum(1 for x in ferdige if x["resultat"] == "mal")
    stop = sum(1 for x in ferdige if x["resultat"] == "stop")
    utlopt = sum(1 for x in ferdige if x["resultat"] == "utlopt")
    forte = f"Hvis du tok alle {len(sendte)} signalene:"
    deler = [f"Mål {mal}, stop {stop}" + (f", utløpt {utlopt}" if utlopt else "") + (f", pågår {len(pagar)}" if pagar else "")]
    if ferdige:
        snitt = sum(float(x["r_netto"]) for x in ferdige) / len(ferdige)
        deler.append(f"Treff {mal / len(ferdige) * 100:.0f} %, snitt {snitt:+.2f} R (etter avgifter)")
    def del_sum(rader_, navn):
        f_ = [x for x in rader_ if x["usd"] != ""]
        if not rader_:
            return None
        if not f_:
            return f"{navn}: {len(rader_)} pågår"
        m_ = sum(1 for x in f_ if x["resultat"] == "mal")
        return f"{navn}: {sum(float(x['usd']) for x in f_):+.0f} USD ({m_} av {len(f_)} nådde mål)"

    sterke = [x for x in sendte if x["niva"] == "sterk"]
    pot = [x for x in sendte if x["niva"] != "sterk"]
    god = [x for x in sendte if x["god"]]
    oppdeling = [t for t in (del_sum(sterke, "Sterke"), del_sum(pot, "Potensielle"), del_sum(god, "GOD MULIGHET")) if t]
    linjer = [forte, f"Netto: {sum_usd:+.0f} USD"] + oppdeling + [""] + deler + [""]
    ikon = {"mal": "+", "stop": "-", "utlopt": "~"}
    for x in sorted(sendte, key=lambda x: x["epoch"]):
        tid = datetime.fromtimestamp(x["epoch"], ZoneInfo("Europe/Oslo")).strftime("%H:%M")
        merke = "★ " if x["god"] else ("(pot) " if x["niva"] != "sterk" else "")
        if x["usd"] == "":
            linjer.append(f'{tid} {merke}{x["instrument"]} {x["retning"]}: pågår')
        else:
            linjer.append(f'{tid} {merke}{x["instrument"]} {x["retning"]}: {float(x["usd"]):+.0f} USD ({ikon[x["resultat"]]})')
    if hoppet:
        h_sum = sum(float(x["usd"]) for x in hoppet)
        linjer += ["", f"AI hoppet over {len(hoppet)}: ville gitt {h_sum:+.0f} USD"]
    if pagar:
        linjer.append("Pågående trades er ikke regnet med.")
    tittel = f"Dagsresultat {dato_tekst}: {sum_usd:+.0f} USD"
    tags = ["chart_with_upwards_trend"] if sum_usd >= 0 else ["chart_with_downwards_trend"]
    return tittel, "\n".join(linjer), 3, tags


def dagsrapport(cfg, dato=None, send=True):
    """Simulerer alle signaler fra gitt dato (Oslo-tid, standard i dag) og sender resultatet på ntfy."""
    dato = dato or dato_oslo()
    alle = les_logg()
    oslo = ZoneInfo("Europe/Oslo")
    dagens = []
    for r in alle:
        try:
            if datetime.fromtimestamp(int(r["epoch"]), oslo).strftime("%Y-%m-%d") == dato:
                dagens.append(r)
        except (KeyError, ValueError):
            continue
    ut = simuler(cfg, dagens, alle) if dagens else []
    d = datetime.strptime(dato, "%Y-%m-%d")
    tittel, tekst, prio, tags = bygg_dagsrapport(ut, d.strftime("%d.%m"))
    # ARC 2.0 og Toget-trend
    try:
        import arc2
        import toget
        arc_linjer, arc_pnl = arc2.rapport_linjer(cfg, les_state(), dato)
        tog_linjer = toget.rapport_linjer(cfg, dato)
        try:
            import gokki
            tst = toget.les_state()
            gl = gokki.rapport_linjer(cfg, tst, dato)
            if gl:
                tog_linjer = tog_linjer + [""] + gl
            import bilder
            bl = bilder.rapport_linjer(cfg, tst, dato)
            if bl:
                tog_linjer = tog_linjer + [""] + bl
        except Exception as e:  # noqa: BLE001
            print(f"GØKKI-rapport feilet: {feiltekst(e)}")
        nye = arc_linjer + ([""] + tog_linjer if tog_linjer else [])
        if (cfg.get("gammel_arc") or {}).get("aktiv", False):
            tekst = tekst + "\n\n" + "\n".join(nye)
        else:
            tittel = f"Dagsrapport {d.strftime('%d.%m')}: ARC 2.0 {arc_pnl:+.2f} USD (papir)"
            tekst = "\n".join(nye)
            prio, tags = 3, (["chart_with_upwards_trend"] if arc_pnl >= 0 else ["chart_with_downwards_trend"])
    except Exception as e:  # noqa: BLE001
        print(f"ARC 2.0-rapport feilet: {feiltekst(e)}")
    print(tittel)
    print(tekst)
    if send:
        ntfy_send(tittel, tekst, prio, tags)
    return 0


def statistikk_linjer(ut, kort=False):
    """Statistikk per gruppe. kort=True gir færre grupper (til ntfy)."""
    linjer = []

    def sammendrag(navn, rader_):
        ferdige = [x for x in rader_ if x["r_netto"] != ""]
        if not ferdige:
            if not kort:
                linjer.append(f"{navn:<14} ingen ferdige signaler ennå")
            return
        vinn = sum(1 for x in ferdige if x["resultat"] == "mal")
        snitt = sum(float(x["r_netto"]) for x in ferdige) / len(ferdige)
        sum_usd = sum(float(x["usd"]) for x in ferdige)
        if kort:
            linjer.append(f"{navn}: {sum_usd:+.0f} USD, treff {vinn / len(ferdige) * 100:.0f} % (n={len(ferdige)})")
        else:
            linjer.append(
                f"{navn:<14} n={len(ferdige):<3} treff {vinn / len(ferdige) * 100:3.0f} %  "
                f"snitt {snitt:+.2f} R  sum {sum_usd:+.0f} USD"
            )

    def par(felt, ja_tekst, nei_tekst):
        for verdi, tekst in (("ja", ja_tekst), ("nei", nei_tekst)):
            deler = [x for x in ut if x.get(felt) == verdi]
            if deler:
                sammendrag(tekst, deler)

    sammendrag("Alle", ut)
    for gruppe in sorted({x["niva"] for x in ut}):
        sammendrag(f"Nivå {gruppe}", [x for x in ut if x["niva"] == gruppe])
    if any(x["god"] for x in ut):
        sammendrag("GOD MULIGHET", [x for x in ut if x["god"]])
    for retning in ("long", "short"):
        deler = [x for x in ut if x["retning"] == retning]
        if deler:
            sammendrag(f"Retning {retning}", deler)
    if kort:
        linjer.append("")
    par("med_1t", "1t-trend med", "1t-trend mot")
    par("med_15m", "15m-trend med", "15m-trend mot")
    par("med_marked", "Markedstrend med", "Markedstrend mot")
    if not kort:
        par("med_btc", "BTC-trend med", "BTC-trend mot")
        par("med_nasdaq", "Nasdaq-trend med", "Nasdaq-trend mot")
    for verdi, tekst in (("hoyt", "Høyt volum"), ("normalt", "Normalt volum")):
        deler = [x for x in ut if x.get("volum") == verdi]
        if deler:
            sammendrag(tekst, deler)
    if not kort:
        for gruppe in ("Lav", "Middels", "Høy"):
            deler = [x for x in ut if x["risikofaktor"] == gruppe]
            if deler:
                sammendrag(f"Risiko {gruppe}", deler)
        for gruppe in sorted({x["ai_beslutning"] for x in ut}):
            sammendrag(f"AI={gruppe}", [x for x in ut if x["ai_beslutning"] == gruppe])
        for navn in sorted({x["instrument"] for x in ut}):
            sammendrag(navn, [x for x in ut if x["instrument"] == navn])
    return linjer


def skriv_resultater(ut):
    with open(RESULTAT_FIL, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["tid_utc", "instrument", "retning", "type", "niva", "risikofaktor", "god", "trend_1t",
                        "med_1t", "med_15m", "med_marked", "med_btc", "med_nasdaq", "volum", "ai_beslutning", "resultat", "r_netto", "usd"],
            extrasaction="ignore",
        )
        w.writeheader()
        w.writerows(ut)


def ukesrapport(cfg, send=True):
    """Statistikk for sendte signaler siste 7 dager, på ntfy. Skriver også resultater.csv."""
    alle = les_logg()
    grense = time.time() - 7 * 86400
    uke = []
    for r in alle:
        try:
            if int(r["epoch"]) >= grense:
                uke.append(r)
        except (KeyError, ValueError):
            continue
    ut = simuler(cfg, uke, alle) if uke else []
    skriv_resultater(ut)
    sendte = [x for x in ut if x["sendt"]]
    ferdige = [x for x in sendte if x["usd"] != ""]
    sum_usd = sum(float(x["usd"]) for x in ferdige)
    if not ferdige:
        tittel, tekst = "Ukesrapport: ingen avsluttede signaler", "Ingen sendte signaler er avsluttet siste 7 dager."
    else:
        tittel = f"Ukesrapport (7 dager): {sum_usd:+.0f} USD"
        tekst = "\n".join(
            ["Hvis du tok alle sendte signaler:"]
            + statistikk_linjer(sendte, kort=True)
            + ["", "Trend- og volumlinjene er kun logget, de stopper ingen signaler ennå."]
        )
        hoppet = [x for x in ut if not x["sendt"] and x["usd"] != ""]
        if hoppet:
            tekst += f'\nAI hoppet over {len(hoppet)}: ville gitt {sum(float(x["usd"]) for x in hoppet):+.0f} USD'
    print(tittel)
    print(tekst)
    if send:
        ntfy_send(tittel, tekst, 3, ["bar_chart"])
    return 0


def send_melding(tekst, tittel="Melding"):
    """Sender en egen fritekstmelding til ntfy (oppdateringer, beskjeder osv.)."""
    tekst = (tekst or "").strip()
    if not tekst:
        print("Ingen tekst å sende. Fyll ut feltet «melding».")
        return 1
    ntfy_send((tittel or "Melding").strip()[:100], tekst[:3500], 3, ["speech_balloon"])
    print(f"Melding sendt: {tekst[:80]}")
    return 0


def evaluer(cfg):
    rader = les_logg()
    if not rader:
        print("Ingen signaler logget ennå.")
        return 0
    maks_timer = cfg["analyse"].get("evaluer_maks_timer", 24)
    ut = simuler(cfg, rader)

    skriv_resultater(ut)

    print("== EVALUERING (maks holdetid " + str(maks_timer) + " t, avgifter trukket fra) ==")
    for linje in statistikk_linjer(ut):
        print(linje)
    pagar = sum(1 for x in ut if x["resultat"] == "pagar")
    if pagar:
        print(f"({pagar} signaler pågår fortsatt og er ikke med i tallene)")
    return 0


# ----------------------------------------------------------------------------
# Test
# ----------------------------------------------------------------------------
def test(cfg):
    print(f"== TEST ({PROSJEKT} V{VERSJON}) ==")
    ok_alle = True
    for inst in cfg["instrumenter"]:
        try:
            res = hent_og_analyser(inst, cfg)
            print(
                f'OK   {inst["navn"]:<6} ({inst["coin"]}, {inst["giring"]}x): pris {fmt(res["pris"])}, '
                f'EMA50 1t {fmt(res["ema1h"])}, nivåer {len(res["nivaaer"])}, 4t-trend {res["trend4t"]["retning"]}'
            )
        except Exception as e:  # noqa: BLE001
            ok_alle = False
            print(f'FEIL {inst["navn"]:<6} ({inst["coin"]}): {e}')
    if not ok_alle:
        print("\nTilgjengelige symboler (for å rette navn i config.json):")
        for dex in ("", "xyz"):
            try:
                meta = post_json(HL_URL, {"type": "meta", "dex": dex} if dex else {"type": "meta"})
                navn = [u["name"] for u in meta.get("universe", [])]
                print(f'  dex "{dex or "standard"}": {", ".join(navn)}')
            except Exception as e:  # noqa: BLE001
                print(f'  dex "{dex}": kunne ikke hentes ({e})')
    try:
        ntfy_send("Testvarsel", f"{PROSJEKT} V{VERSJON} kjører. Hvis du ser dette, fungerer ntfy-oppsettet.", 3, ["white_check_mark"])
        print("OK   ntfy: testvarsel sendt")
    except Exception as e:  # noqa: BLE001
        ok_alle = False
        print(f"FEIL ntfy: {e}")
    if cfg["ai"]["aktiv"]:
        try:
            import anthropic

            r = anthropic.Anthropic().messages.create(
                model=cfg["ai"]["modell"],
                max_tokens=20,
                messages=[{"role": "user", "content": "Svar med ordet OK."}],
            )
            print(f"OK   AI enkelt kall ({cfg['ai']['modell']}): svarte «{r.content[0].text.strip()[:20]}»")
        except Exception as e:  # noqa: BLE001
            ok_alle = False
            print(f"FEIL AI enkelt kall (nøkkel, saldo eller modellnavn): {feiltekst(e, 600)}")
        # fullt kall med ekte data, nøyaktig som ved et signal
        try:
            inst = cfg["instrumenter"][0]
            res = hent_og_analyser(inst, cfg)
            op = manuelt_oppsett(res, inst, cfg)
            svar = spor_ai(res, inst, op, cfg)
            print(
                f"OK   AI fullt kall ({inst['navn']}): {svar['beslutning']}, sikkerhet {svar['sikkerhet']}, "
                f"risiko {svar['risiko'] or '-'}: {svar['begrunnelse']}"
            )
        except Exception as e:  # noqa: BLE001
            ok_alle = False
            print(f"FEIL AI fullt kall (prompt eller svar): {feiltekst(e, 600)}")
            import traceback

            traceback.print_exc()
    return 0 if ok_alle else 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--test", action="store_true", help="sjekk oppsettet og send testvarsel")
    p.add_argument("--torr", action="store_true", help="vis oppsett uten å sende varsel eller bruke AI")
    p.add_argument("--tving", action="store_true", help="tving analyse + AI + varsel nå, selv uten oppsett")
    p.add_argument("--instrument", default="", help="begrens --tving/--torr til ett instrument, f.eks. TSLA")
    p.add_argument("--evaluer", action="store_true", help="mål utfallet av tidligere signaler")
    p.add_argument("--melding", default=None, help="send en egen melding til ntfy")
    p.add_argument("--tittel", default="", help="tittel til --melding")
    p.add_argument("--handelstatus", action="store_true", help="sjekk Hyperliquid-konto uten å handle")
    p.add_argument("--testordre", action="store_true", help="kun testnett: åpne og lukk en liten BTC-trade")
    p.add_argument("--ukesrapport", action="store_true", help="send siste 7 dagers statistikk på ntfy")
    p.add_argument("--dagsrapport", action="store_true", help="send dagens paper-trade-resultat på ntfy nå")
    p.add_argument("--arcstatus", action="store_true", help="send status for ARC 2.0 og Toget-trend på ntfy")
    args = p.parse_args()
    cfg = les_config()
    if args.test:
        sys.exit(test(cfg))
    if args.evaluer:
        sys.exit(evaluer(cfg))
    if args.handelstatus:
        import handel as handelsmodul
        sys.exit(handelsmodul.status(cfg))
    if args.testordre:
        import handel as handelsmodul
        sys.exit(handelsmodul.testordre(cfg, ntfy_send))
    if args.melding is not None:
        sys.exit(send_melding(args.melding, args.tittel or "Melding"))
    if args.ukesrapport:
        sys.exit(ukesrapport(cfg))
    if args.dagsrapport:
        sys.exit(dagsrapport(cfg))
    if args.arcstatus:
        import arc2
        import toget
        linjer, _ = arc2.rapport_linjer(cfg, les_state())
        tl = toget.rapport_linjer(cfg)
        try:
            import gokki
            tst = toget.les_state()
            gl = gokki.rapport_linjer(cfg, tst)
            tl = tl + ([""] + gl if gl else [])
            import bilder
            bl = bilder.rapport_linjer(cfg, tst)
            tl = tl + ([""] + bl if bl else [])
        except Exception as e:  # noqa: BLE001
            print(f"GØKKI-status feilet: {feiltekst(e)}")
        tekst = "\n".join(linjer + ([""] + tl if tl else []))
        print(tekst)
        ntfy_send("Status", tekst, 3, ["bar_chart"])
        sys.exit(0)
    sys.exit(kjor(cfg, torr=args.torr, tving=args.tving, kun=args.instrument or None))


if __name__ == "__main__":
    main()
