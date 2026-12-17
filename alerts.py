#!/usr/bin/env python3
"""
Trading-varsler: støtte/motstand + EMA50 -> AI-vurdering -> push via ntfy.

Datakilde: Hyperliquid (åpent API, ingen nøkkel). Aksjer ligger på dex "xyz"
(Trade.xyz) med navn som "xyz:TSLA". Krypto har vanlige navn ("BTC", "SOL").

Bruk:
  python alerts.py          # vanlig kjøring (brukes av GitHub Actions)
  python alerts.py --test   # sjekker alle instrumenter + sender testvarsel
  python alerts.py --torr   # kjører analysen, men sender ingenting og kaller ikke AI
"""
import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests

HL_URL = "https://api.hyperliquid.xyz/info"
BASE = os.path.dirname(os.path.abspath(__file__))
INTERVALL_MS = {"1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
INTERVALL_NAVN = {"1h": "1t", "4h": "4t", "1d": "daglig"}

STATE_FIL = os.path.join(BASE, "state.json")
LOGG_FIL = os.path.join(BASE, "signals.csv")


# ----------------------------------------------------------------------------
# Hjelpefunksjoner
# ----------------------------------------------------------------------------
def les_config():
    with open(os.path.join(BASE, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def fmt(x):
    """Rund til 6 gjeldende siffer (kort og lesbart for både varsel og AI)."""
    return float(f"{x:.6g}")


def tid_iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%d.%m %H:%M")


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
    """EMA med SMA som startverdi. Returnerer liste like lang som input (None før start)."""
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
        l = candles[i]["l"]
        vindu = range(i - k, i + k + 1)
        if all(h >= candles[j]["h"] for j in vindu):
            punkter.append((i, h))
        if all(l <= candles[j]["l"] for j in vindu):
            punkter.append((i, l))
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


def dagstrend(daglige):
    """Enkel trend fra daglig EMA50: pris over/under og hvilken vei EMA peker."""
    if not daglige or len(daglige) < 57:
        return {"retning": "ukjent (for lite daglig historikk)"}
    lukkede = daglige[:-1]
    closes = [c["c"] for c in lukkede]
    e = ema(closes, 50)
    now = e[-1]
    for_5 = e[-6]
    stigning = (now - for_5) / now * 100
    over = closes[-1] > now
    if over and stigning > 0:
        retning = "opp"
    elif (not over) and stigning < 0:
        retning = "ned"
    else:
        retning = "blandet"
    return {
        "retning": retning,
        "pris_over_ema50_daglig": over,
        "ema50_daglig": fmt(now),
        "ema50_daglig_endring_5d_pst": round(stigning, 2),
    }


# ----------------------------------------------------------------------------
# Analyse av ett instrument
# ----------------------------------------------------------------------------
def analyser(navn, c4, c1d, cfg):
    a_cfg = cfg["analyse"]
    lukkede = c4[:-1]  # siste candle er ikke ferdig
    pris = c4[-1]["c"]
    closes = [c["c"] for c in lukkede]

    e = ema(closes, 50)
    ema_now, ema_prev = e[-1], e[-2]
    a = atr(lukkede, 14)

    punkter = pivoter(lukkede, a_cfg["pivot_k"])
    nivaaer = finn_nivaaer(punkter, a_cfg["klynge_toleranse_atr"] * a, a_cfg["min_touches"])

    hendelser = []

    # 1) Nær et nivå (kun det nærmeste)
    naer = [n for n in nivaaer if abs(n["pris"] - pris) <= a_cfg["naer_nivaa_atr"] * a]
    if naer:
        n = min(naer, key=lambda x: abs(x["pris"] - pris))
        rolle = "stotte" if n["pris"] < pris else "motstand"
        h = {"type": "NAER_NIVAA", "rolle": rolle, "nivaa": fmt(n["pris"]), "touches": n["touches"]}
        if abs(n["pris"] - ema_now) <= a_cfg["konfluens_atr"] * a:
            h["konfluens_med_ema50"] = True
        hendelser.append(h)

    # 2) Brudd: forrige lukkede candle på én side, siste lukkede på andre side
    for n in nivaaer:
        if closes[-2] < n["pris"] <= closes[-1]:
            hendelser.append({"type": "BRUDD_OPP", "nivaa": fmt(n["pris"]), "touches": n["touches"]})
        elif closes[-2] > n["pris"] >= closes[-1]:
            hendelser.append({"type": "BRUDD_NED", "nivaa": fmt(n["pris"]), "touches": n["touches"]})

    # 3) Kryss av EMA50 (på siste lukkede candle)
    if (closes[-2] - ema_prev) * (closes[-1] - ema_now) < 0:
        retning = "OPP" if closes[-1] > ema_now else "NED"
        hendelser.append({"type": f"EMA50_KRYSS_{retning}", "ema50": fmt(ema_now)})

    # Nivåer over/under pris til AI-en (3 nærmeste hver vei)
    over = sorted([n for n in nivaaer if n["pris"] > pris], key=lambda x: x["pris"])[:3]
    under = sorted([n for n in nivaaer if n["pris"] <= pris], key=lambda x: -x["pris"])[:3]

    return {
        "navn": navn,
        "pris": pris,
        "ema50": ema_now,
        "ema50_stigning_pst": (ema_now - e[-6]) / ema_now * 100,
        "atr": a,
        "hendelser": hendelser,
        "nivaa_over": [{"pris": fmt(n["pris"]), "touches": n["touches"]} for n in over],
        "nivaa_under": [{"pris": fmt(n["pris"]), "touches": n["touches"]} for n in under],
        "siste_lukket_t": lukkede[-1]["t"],
        "trend": dagstrend(c1d),
        "candles": lukkede,
    }


# ----------------------------------------------------------------------------
# Dedup / cooldown
# ----------------------------------------------------------------------------
def les_state():
    try:
        with open(STATE_FIL, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {"sendt": {}}


def lagre_state(state):
    naa = time.time()
    state["sendt"] = {k: v for k, v in state["sendt"].items() if naa - v < 3 * 86400}
    with open(STATE_FIL, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1, ensure_ascii=False)


def nokkel(res, h):
    """Stabil nøkkel for en hendelse. Nivåer bøtte-inndeles i 0,5 % så små justeringer ikke gir nytt varsel."""
    pris = res["pris"]
    nivaa = h.get("nivaa", h.get("ema50", 0))
    botte = round(nivaa / pris * 200)
    if h["type"].startswith(("BRUDD", "EMA50_KRYSS")):
        return f'{res["navn"]}|{h["type"]}|{botte}|{res["siste_lukket_t"]}'
    return f'{res["navn"]}|{h["type"]}|{botte}'


def filtrer_nye(res, state, cooldown_timer):
    naa = time.time()
    nye = []
    for h in res["hendelser"]:
        k = nokkel(res, h)
        siste = state["sendt"].get(k)
        if siste is None or naa - siste >= cooldown_timer * 3600:
            nye.append((k, h))
    return nye


# ----------------------------------------------------------------------------
# AI-vurdering
# ----------------------------------------------------------------------------
SYSTEM_PROMPT = """Du er en nøktern teknisk analytiker. Du får tall for ett handlet instrument: \
pris, EMA50 på 4t, ATR, nærmeste støtte/motstand-nivåer, daglig trend, hendelser som nettopp \
utløste varselet, og de siste candles ([tid, open, high, low, close, volum]).

Svar KUN med ett JSON-objekt, uten annen tekst:
{"retning":"long|short|ingen","entry":tall|null,"stop":tall|null,"target":tall|null,\
"sikkerhet":"lav|middels|høy","begrunnelse":"maks 2 korte setninger på norsk"}

Regler:
- "ingen" er riktig og vanligste svar når bildet er uklart, pris står midt mellom nivåer, \
signalet går mot dagstrenden uten tydelig bekreftelse, eller risk/reward ikke er minst {min_rr}.
- Stop skal ligge bak et nivå eller en nylig topp/bunn, ikke vilkårlig.
- Target skal ligge ved neste nivå i trade-retningen.
- Bruk bare tallene du har fått. Ikke finn opp nivåer, nyheter eller data."""


def spor_ai(res, cfg):
    import anthropic  # importeres her slik at --torr virker uten nøkkel

    ai = cfg["ai"]
    n = ai["antall_candles_til_ai"]
    candles = [
        [tid_iso(c["t"]), fmt(c["o"]), fmt(c["h"]), fmt(c["l"]), fmt(c["c"]), fmt(c["v"])]
        for c in res["candles"][-n:]
    ]
    pakke = {
        "instrument": res["navn"],
        "tidsramme": INTERVALL_NAVN[cfg["tidsramme"]],
        "pris_naa": fmt(res["pris"]),
        "ema50": fmt(res["ema50"]),
        "ema50_endring_5_candles_pst": round(res["ema50_stigning_pst"], 2),
        "atr14": fmt(res["atr"]),
        "dagstrend": res["trend"],
        "hendelser": res["hendelser"],
        "nivaa_over_pris": res["nivaa_over"],
        "nivaa_under_pris": res["nivaa_under"],
        "candles": candles,
    }
    klient = anthropic.Anthropic()  # leser ANTHROPIC_API_KEY fra miljøet
    svar = klient.messages.create(
        model=ai["modell"],
        max_tokens=600,
        system=SYSTEM_PROMPT.replace("{min_rr}", str(ai["min_rr"])),
        messages=[{"role": "user", "content": json.dumps(pakke, ensure_ascii=False)}],
    )
    tekst = "".join(b.text for b in svar.content if getattr(b, "type", "") == "text").strip()
    if tekst.startswith("```"):
        tekst = tekst.strip("`")
        if tekst.lower().startswith("json"):
            tekst = tekst[4:]
    start, slutt = tekst.find("{"), tekst.rfind("}")
    if start == -1 or slutt == -1:
        raise ValueError(f"AI svarte ikke med JSON: {tekst[:150]}")
    return json.loads(tekst[start : slutt + 1])


def valider(forslag, pris, a, ai_cfg):
    """Regelfilter i koden. Returnerer (ok, detaljer/grunn)."""
    retning = str(forslag.get("retning", "ingen")).lower()
    if retning not in ("long", "short"):
        return False, "ingen trade"
    try:
        entry, stop, target = (float(forslag[k]) for k in ("entry", "stop", "target"))
    except (KeyError, TypeError, ValueError):
        return False, "forkastet: mangler entry/stop/target"

    if retning == "long" and not (stop < entry < target):
        return False, "forkastet: ugyldig rekkefølge for long"
    if retning == "short" and not (target < entry < stop):
        return False, "forkastet: ugyldig rekkefølge for short"

    risiko = abs(entry - stop)
    gevinst = abs(target - entry)
    if risiko <= 0:
        return False, "forkastet: null risiko"
    if abs(entry - pris) > 1.5 * a:
        return False, "forkastet: entry for langt fra pris"
    stop_atr = risiko / a
    if not (ai_cfg["stop_atr_min"] <= stop_atr <= ai_cfg["stop_atr_maks"]):
        return False, f"forkastet: stop {stop_atr:.1f} ATR utenfor grensene"
    rr = gevinst / risiko
    if rr < ai_cfg["min_rr"]:
        return False, f"forkastet: R:R {rr:.1f} under {ai_cfg['min_rr']}"
    return True, {"retning": retning, "entry": entry, "stop": stop, "target": target, "rr": rr}


# ----------------------------------------------------------------------------
# Varsel
# ----------------------------------------------------------------------------
HENDELSE_TEKST = {
    "BRUDD_OPP": "Brudd opp over {nivaa}",
    "BRUDD_NED": "Brudd ned under {nivaa}",
    "EMA50_KRYSS_OPP": "Pris krysset OVER EMA50 ({ema50})",
    "EMA50_KRYSS_NED": "Pris krysset UNDER EMA50 ({ema50})",
}


def hendelse_tekst(h):
    if h["type"] == "NAER_NIVAA":
        txt = f'Nær {"støtte" if h["rolle"] == "stotte" else "motstand"} {h["nivaa"]} ({h["touches"]} touch)'
        if h.get("konfluens_med_ema50"):
            txt += " – ligger ved EMA50"
        return txt
    return HENDELSE_TEKST[h["type"]].format(**h)


def ntfy_send(tittel, melding, prioritet=3, tags=None):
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


def bygg_varsel(res, hendelser, ai_status, cfg):
    nivaa_txt = " | ".join(hendelse_tekst(h) for h in hendelser)
    linjer = [
        f'Pris {fmt(res["pris"])} | EMA50 {fmt(res["ema50"])} | ATR {fmt(res["atr"])}',
        f'Dagtrend: {res["trend"]["retning"]}',
    ]
    for h in hendelser:
        linjer.append("• " + hendelse_tekst(h))
    prioritet, tags = 3, ["bell"]
    if ai_status is None:
        linjer.append("AI: ikke brukt")
    elif ai_status["ok"]:
        d = ai_status["detaljer"]
        f = ai_status["forslag"]
        linjer.append(
            f'AI: {d["retning"].upper()} entry {fmt(d["entry"])} / stop {fmt(d["stop"])} / '
            f'mål {fmt(d["target"])} (R:R {d["rr"]:.1f}, {f.get("sikkerhet", "?")})'
        )
        linjer.append(str(f.get("begrunnelse", "")))
        prioritet = 4
        tags = ["chart_with_upwards_trend" if d["retning"] == "long" else "chart_with_downwards_trend"]
    else:
        linjer.append(f'AI: {ai_status["detaljer"]}')
        begr = ai_status.get("forslag", {}).get("begrunnelse")
        if begr:
            linjer.append(str(begr))
    tittel = f'{res["navn"]}: {hendelse_tekst(hendelser[0])}'
    return tittel, "\n".join(linjer), prioritet, tags


def logg(res, hendelser, ai_status, notifisert):
    ny = not os.path.exists(LOGG_FIL)
    with open(LOGG_FIL, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if ny:
            w.writerow(
                ["tid_utc", "instrument", "pris", "ema50", "hendelser", "ai_retning", "entry", "stop",
                 "target", "rr", "sikkerhet", "gyldig", "begrunnelse", "notifisert"]
            )
        forslag = (ai_status or {}).get("forslag", {}) or {}
        d = (ai_status or {}).get("detaljer")
        gyldig = bool(ai_status and ai_status["ok"])
        w.writerow(
            [
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
                res["navn"],
                fmt(res["pris"]),
                fmt(res["ema50"]),
                "; ".join(h["type"] for h in hendelser),
                forslag.get("retning", ""),
                forslag.get("entry", ""),
                forslag.get("stop", ""),
                forslag.get("target", ""),
                f'{d["rr"]:.2f}' if gyldig else "",
                forslag.get("sikkerhet", ""),
                gyldig,
                str(forslag.get("begrunnelse", "")).replace("\n", " "),
                notifisert,
            ]
        )


# ----------------------------------------------------------------------------
# Hovedløp
# ----------------------------------------------------------------------------
def hent_og_analyser(inst, cfg):
    a_cfg = cfg["analyse"]
    c4 = hent_candles(inst["coin"], cfg["tidsramme"], a_cfg["antall_candles"])
    try:
        c1d = hent_candles(inst["coin"], cfg["trend_tidsramme"], 150)
    except Exception as e:  # noqa: BLE001
        print(f'[{inst["navn"]}] Fikk ikke daglige candles, kjører uten dagtrend: {e}')
        c1d = None
    return analyser(inst["navn"], c4, c1d, cfg)


def kjor(cfg, torr=False):
    state = les_state()
    cooldown = cfg["analyse"]["cooldown_timer"]
    modus = cfg["varsel"]["modus"]
    ai_aktiv = cfg["ai"]["aktiv"] and not torr
    feil = []
    antall_sendt = 0

    for inst in cfg["instrumenter"]:
        navn = inst["navn"]
        try:
            res = hent_og_analyser(inst, cfg)
        except Exception as e:  # noqa: BLE001
            print(f"[{navn}] FEIL ved henting/analyse: {e}")
            feil.append(navn)
            continue

        nye = filtrer_nye(res, state, cooldown)
        status = (
            f'{navn}: pris {fmt(res["pris"])}, EMA50 {fmt(res["ema50"])}, '
            f'hendelser {len(res["hendelser"])}, nye {len(nye)}'
        )
        print(status)
        if not nye:
            continue

        hendelser = [h for _, h in nye]
        if torr:
            for h in hendelser:
                print("   ->", hendelse_tekst(h))
            continue

        ai_status = None
        if ai_aktiv:
            try:
                forslag = spor_ai(res, cfg)
                ok, detaljer = valider(forslag, res["pris"], res["atr"], cfg["ai"])
                ai_status = {"ok": ok, "detaljer": detaljer, "forslag": forslag}
            except Exception as e:  # noqa: BLE001
                print(f"[{navn}] AI-feil (sender varsel uten AI): {e}")
                ai_status = None

        send = modus == "alle" or (ai_status is not None and ai_status["ok"])
        if send:
            tittel, melding, prio, tags = bygg_varsel(res, hendelser, ai_status, cfg)
            try:
                ntfy_send(tittel, melding, prio, tags)
                antall_sendt += 1
                for k, _ in nye:
                    state["sendt"][k] = time.time()
            except Exception as e:  # noqa: BLE001
                print(f"[{navn}] FEIL ved ntfy: {e}")
                feil.append(navn)
        else:
            # ikke et gyldig signal i "kun_signal"-modus: marker som sett så vi ikke spør AI om igjen hele tiden
            for k, _ in nye:
                state["sendt"][k] = time.time()
        logg(res, hendelser, ai_status, send)

    lagre_state(state)
    print(f"Ferdig. Varsler sendt: {antall_sendt}. Feil: {len(feil)} {feil if feil else ''}")
    return 1 if len(feil) == len(cfg["instrumenter"]) else 0


def test(cfg):
    print("== TEST ==")
    ok_alle = True
    for inst in cfg["instrumenter"]:
        try:
            res = hent_og_analyser(inst, cfg)
            print(
                f'OK   {inst["navn"]:<6} ({inst["coin"]}): pris {fmt(res["pris"])}, '
                f'EMA50 {fmt(res["ema50"])}, nivåer over/under: {len(res["nivaa_over"])}/{len(res["nivaa_under"])}, '
                f'dagtrend {res["trend"]["retning"]}'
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
        ntfy_send("Testvarsel", "Hvis du ser dette fungerer ntfy-oppsettet.", 3, ["white_check_mark"])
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
            print(f"OK   AI ({cfg['ai']['modell']}): svarte «{r.content[0].text.strip()[:20]}»")
        except Exception as e:  # noqa: BLE001
            ok_alle = False
            print(f"FEIL AI: {e}")
    return 0 if ok_alle else 1


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--test", action="store_true", help="sjekk oppsettet og send testvarsel")
    p.add_argument("--torr", action="store_true", help="analyser uten å sende varsel eller bruke AI")
    args = p.parse_args()
    cfg = les_config()
    if args.test:
        sys.exit(test(cfg))
    sys.exit(kjor(cfg, torr=args.torr))


if __name__ == "__main__":
    main()
