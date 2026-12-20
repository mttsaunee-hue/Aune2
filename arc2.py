"""ARC 2.0 – signalmodul for SizeProp (V7.5).

Strategier (backtestet walk-forward 2024–2026, se dokumentet «ARC 2.0 – backtest og spesifikasjon»):
  1) Supertrend(10, 3) på 4-timers lys. Long bare når BTC er over EMA50 på døgn, short bare når den er under.
     Volumet på lyset som snudde må være minst 1,5 x snittet av de 20 forrige. Stop = Supertrend-båndet.
     Lukk når Supertrend snur tilbake.
  2) RSI-pullback på 4 t: long når RSI(14) krysser opp over 40 i opptrend (kurs og EMA50 over EMA200),
     short når RSI krysser ned under 60 i nedtrend. Samme volumkrav. Stop 2 x ATR(14).
     Lukk når RSI går over 70 (long) / under 30 (short), eller etter 5 døgn.

Boten handler ikke selv: den sender varsel med inngang, stop og størrelse, og varsel når du skal lukke.
Den fører også papirregnskap (arc2_handler.csv), slik at vi kan sammenligne med backtesten.
"""
import csv
import os
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
HANDEL_FIL = os.path.join(BASE, "arc2_handler.csv")
H4 = 4 * 3600 * 1000
D1 = 24 * 3600 * 1000
OSLO = ZoneInfo("Europe/Oslo")
FELT = ["inn_tid", "ut_tid", "instrument", "strategi", "retning", "inngang", "stop", "utgang", "grunn",
        "mengde", "risiko_usd", "pnl_usd", "r", "advarsler", "ai"]

STANDARD = {
    "aktiv": True,
    "risiko_pst": 0.35,
    "maks_apne": 3,
    "instrumenter": [{"navn": "BTC", "coin": "BTC", "giring": 5},
                     {"navn": "SOL", "coin": "SOL", "giring": 2},
                     {"navn": "SUI", "coin": "SUI", "giring": 2}],
    "supertrend_n": 10,
    "supertrend_faktor": 3.0,
    "volum_min_x": 1.5,
    "rsi_inn": 40,
    "rsi_ut": 70,
    "rsi_stop_atr": 2.0,
    "rsi_maks_timer": 120,
    "maks_forsinkelse_min": 60,
    "dagstap_stopp_pst": 0,
}


def oppsett(cfg):
    a = dict(STANDARD)
    a.update(cfg.get("arc2") or {})
    k = cfg.get("konto") or {}
    a["konto_usd"] = float(a.get("konto_usd") or k.get("storrelse_usd", 5000))
    a["maks_margin_pst"] = float(a.get("maks_margin_pst") or k.get("maks_posisjon_pst", 25))
    a["avgift_pst"] = float(k.get("avgift_rundtur_pst", 0.09))
    return a


# ----------------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------------
def _post(payload, forsok=3):
    for n in range(forsok):
        try:
            r = requests.post("https://api.hyperliquid.xyz/info", json=payload, timeout=20)
            r.raise_for_status()
            return r.json()
        except Exception:  # noqa: BLE001
            if n == forsok - 1:
                raise
            time.sleep(2 * (n + 1))


def hent(coin, iv, antall):
    ms = {"15m": 15 * 60 * 1000, "1h": 3600 * 1000, "4h": H4, "1d": D1}[iv]
    naa = int(time.time() * 1000)
    k = _post({"type": "candleSnapshot", "req": {"coin": coin, "interval": iv, "startTime": naa - antall * ms, "endTime": naa}})
    return [{"t": int(x["t"]), "o": float(x["o"]), "h": float(x["h"]), "l": float(x["l"]), "c": float(x["c"]), "v": float(x["v"])} for x in k]


def priser_naa():
    try:
        return {k: float(v) for k, v in _post({"type": "allMids"}).items()}
    except Exception:  # noqa: BLE001
        return {}


# ----------------------------------------------------------------------------
# Indikatorer (identiske med backtest-motoren)
# ----------------------------------------------------------------------------
def ema(v, n):
    k = 2 / (n + 1); e = [v[0]]
    for x in v[1:]:
        e.append(x * k + e[-1] * (1 - k))
    return e


def atr(c, n=14):
    tr = [c[0]["h"] - c[0]["l"]] + [max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]), abs(c[i]["l"] - c[i - 1]["c"])) for i in range(1, len(c))]
    a = [tr[0]]
    for x in tr[1:]:
        a.append((a[-1] * (n - 1) + x) / n)
    return a


def rsi(v, n):
    out = [None] * len(v); g = l = 0
    for i in range(1, len(v)):
        d = v[i] - v[i - 1]
        up, dn = max(d, 0), max(-d, 0)
        if i <= n:
            g += up / n; l += dn / n
        else:
            g = (g * (n - 1) + up) / n; l = (l * (n - 1) + dn) / n
        if i >= n:
            out[i] = 100 if l == 0 else 100 - 100 / (1 + g / l)
    return out


# ----------------------------------------------------------------------------
# Signaler: hendelser per lys-start T (inngang/utgang skjer på åpningen av lyset som starter ved T)
# ----------------------------------------------------------------------------
def btc_trend(d1, T):
    """True = BTC over EMA50 på siste lukkede døgnlys før T, False = under, None = ukjent."""
    ts = [x["t"] for x in d1]
    j = max((i for i, t in enumerate(ts) if t <= T - D1), default=-1)
    if j < 50:
        return None
    e = ema([x["c"] for x in d1[: j + 1]], 50)
    return d1[j]["c"] > e[-1]


def volum_x(c, i):
    if i < 21:
        return None
    snitt = sum(x["v"] for x in c[i - 20:i]) / 20
    return c[i]["v"] / snitt if snitt else None


def hendelser(c, d1, a):
    """c = 4t-lys (siste kan være uferdig), d1 = BTC døgnlys. Gir {T: [hendelse, ...]}."""
    ut = {}
    def legg(T, h): ut.setdefault(T, []).append(h)
    if len(c) < 30:
        return ut
    # 1) Supertrend
    n, f = int(a["supertrend_n"]), float(a["supertrend_faktor"])
    at = atr(c, n)
    opp = True; ub = lb = None
    for i in range(n, len(c) - 1):
        mid = (c[i]["h"] + c[i]["l"]) / 2
        bu, bl = mid + f * at[i], mid - f * at[i]
        ub = bu if ub is None or bu < ub or c[i - 1]["c"] > ub else ub
        lb = bl if lb is None or bl > lb or c[i - 1]["c"] < lb else lb
        ny = opp
        if opp and c[i]["c"] < lb:
            ny = False
        elif not opp and c[i]["c"] > ub:
            ny = True
        T = c[i + 1]["t"]
        if ny != opp:
            legg(T, {"type": "ut", "strategi": "Supertrend", "side": "short" if ny else "long"})
            trend = btc_trend(d1, T); vx = volum_x(c, i)
            if trend is not None and trend == ny and vx is not None and vx >= a["volum_min_x"]:
                legg(T, {"type": "inn", "strategi": "Supertrend", "lng": ny, "stop": lb if ny else ub,
                         "maks_timer": None, "volum_x": vx})
        opp = ny
    # 2) RSI-pullback
    if len(c) >= 210:
        cl = [x["c"] for x in c]; r = rsi(cl, 14); e50, e200 = ema(cl, 50), ema(cl, 200); a14 = atr(c, 14)
        inn, uts = float(a["rsi_inn"]), float(a["rsi_ut"])
        for i in range(201, len(c) - 1):
            T = c[i + 1]["t"]
            if r[i] is None or r[i - 1] is None:
                continue
            vx = volum_x(c, i)
            vol_ok = vx is not None and vx >= a["volum_min_x"]
            if vol_ok and cl[i] > e200[i] and e50[i] > e200[i] and r[i - 1] < inn <= r[i]:
                legg(T, {"type": "inn", "strategi": "RSI-pullback", "lng": True, "stop": cl[i] - a["rsi_stop_atr"] * a14[i],
                         "maks_timer": a["rsi_maks_timer"], "volum_x": vx})
            if vol_ok and cl[i] < e200[i] and e50[i] < e200[i] and r[i - 1] > 100 - inn >= r[i]:
                legg(T, {"type": "inn", "strategi": "RSI-pullback", "lng": False, "stop": cl[i] + a["rsi_stop_atr"] * a14[i],
                         "maks_timer": a["rsi_maks_timer"], "volum_x": vx})
            if r[i] > uts:
                legg(T, {"type": "ut", "strategi": "RSI-pullback", "side": "long"})
            if r[i] < 100 - uts:
                legg(T, {"type": "ut", "strategi": "RSI-pullback", "side": "short"})
    return ut


# ----------------------------------------------------------------------------
# Papirposisjoner og varsler
# ----------------------------------------------------------------------------
def fmt(x):
    if x >= 1000: return f"{x:,.0f}".replace(",", " ")
    if x >= 10: return f"{x:.2f}"
    return f"{x:.4f}"


def tid_oslo(ms):
    return datetime.fromtimestamp(ms / 1000, OSLO).strftime("%d.%m %H:%M")


def storrelse(a, inst, pris, stop):
    risiko = a["konto_usd"] * a["risiko_pst"] / 100
    mengde = risiko / abs(pris - stop)
    maks_eksp = a["konto_usd"] * a["maks_margin_pst"] / 100 * inst["giring"]
    if mengde * pris > maks_eksp:
        mengde = maks_eksp / pris
    return mengde, mengde * abs(pris - stop), mengde * pris


def skriv_handel(rad):
    ny = not os.path.exists(HANDEL_FIL)
    with open(HANDEL_FIL, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FELT)
        if ny:
            w.writeheader()
        w.writerow(rad)


def les_handler():
    if not os.path.exists(HANDEL_FIL):
        return []
    with open(HANDEL_FIL, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def dagens_resultat(a, dato=None):
    dato = dato or datetime.now(OSLO).strftime("%Y-%m-%d")
    rader = [r for r in les_handler() if datetime.fromtimestamp(int(r["ut_tid"]) / 1000, OSLO).strftime("%Y-%m-%d") == dato]
    return rader, sum(float(r["pnl_usd"]) for r in rader)


def lukk(a, p, pris, T, grunn, ntfy, send=True):
    lng = p["lng"]
    brutto = p["mengde"] * ((pris - p["inngang"]) if lng else (p["inngang"] - pris))
    avg = p["mengde"] * p["inngang"] * a["avgift_pst"] / 100
    pnl = brutto - avg; r = pnl / p["risiko_usd"] if p["risiko_usd"] else 0
    skriv_handel({"inn_tid": p["t0"], "ut_tid": T, "instrument": p["navn"], "strategi": p["strategi"],
                  "retning": "long" if lng else "short", "inngang": round(p["inngang"], 6), "stop": round(p["stop"], 6),
                  "utgang": round(pris, 6), "grunn": grunn, "mengde": round(p["mengde"], 6),
                  "risiko_usd": round(p["risiko_usd"], 2), "pnl_usd": round(pnl, 2), "r": round(r, 2),
                  "advarsler": "; ".join(p.get("advarsler") or []),
                  "ai": (p.get("ai") or {}).get("vurdering", "")})
    if not send:
        return
    retn = "LONG" if lng else "SHORT"
    if grunn == "stop":
        tittel = f"🛑 STOP {p['navn']} {retn} · {r:+.1f}R"
        hva = "Stop tatt – ligger stoppen inne, er du ute"
    else:
        ikon = "✅" if pnl >= 0 else "❌"
        tittel = f"{ikon} LUKK {p['navn']} {retn} · {r:+.1f}R"
        hva = {"signal": "Supertrend snudde" if p["strategi"] == "Supertrend" else ("RSI over 70" if lng else "RSI under 30"),
               "tid": "⏰ 5 døgn gått"}[grunn]
    linjer = [hva, f"Pris {fmt(pris)} (entry {fmt(p['inngang'])})", f"Resultat {r:+.2f}R ({usd_kort(pnl, fortegn=True)})"]
    ntfy(tittel, "\n".join(linjer), 5 if grunn != "stop" else 4, [])


def usd_kort(x, fortegn=False):
    s = f"{abs(x):,.0f}".replace(",", " ") if abs(x) >= 100 else f"{abs(x):.2f}"
    return (("+" if x >= 0 else "-") if fortegn else ("-" if x < 0 else "")) + "$" + s


def apne_varsel(a, inst, p, pris_naa, ntfy, dag_pnl):
    lng = p["lng"]
    mengde, risiko, eksp = storrelse(a, inst, pris_naa, p["stop"])
    avst = (p["stop"] - pris_naa) / pris_naa * 100
    g = inst["giring"]
    ut = "RSI-signal / maks 5 d" if p["strategi"] == "RSI-pullback" else "når Supertrend snur"
    linjer = [
        f"Entry {fmt(pris_naa)}",
        f"SL {fmt(p['stop'])} ({avst:+.1f} %)",
        f"TP – varsel kommer ({ut})",
        f"Størrelse {usd_kort(eksp)} ({g}x), margin {usd_kort(eksp / g)}",
        f"Risiko {usd_kort(risiko)}",
    ]
    linjer += ["⚠️ " + x for x in (p.get("advarsler") or [])]
    try:
        import ai_kommentar
        linjer += ai_kommentar.linjer(p.get("ai"))
    except Exception:  # noqa: BLE001
        pass
    tittel = f"{'📈 LONG' if lng else '📉 SHORT'} {inst['navn']} {g}x · {p['strategi']}"
    ntfy(tittel, "\n".join(linjer), 5, [])


def sjekk_stop(a, st, coin, lys, ntfy, send):
    p = st["pos"].get(coin)
    if not p:
        return False
    for x in lys:
        if x["t"] < p["t0"]:
            continue
        if (x["l"] <= p["stop"]) if p["lng"] else (x["h"] >= p["stop"]):
            px = min(p["stop"], x["o"]) if p["lng"] else max(p["stop"], x["o"])
            lukk(a, p, px, x["t"], "stop", ntfy, send); st["pos"].pop(coin, None)
            return True
    return False


def kjor(cfg, state, ntfy, naa_ms=None, data=None, send=True):
    """Én kjøring. data (til test) = {"4h": {coin: lys}, "btc_1d": lys}."""
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return 0
    st = state.setdefault("arc2", {})
    st.setdefault("pos", {}); st.setdefault("siste_T", {})
    naa = naa_ms or int(time.time() * 1000)
    d1 = data["btc_1d"] if data else hent("BTC", "1d", 400)
    idag = datetime.fromtimestamp(naa / 1000, OSLO).strftime("%Y-%m-%d")
    _, dag_pnl = dagens_resultat(a, idag)
    grense = a.get("dagstap_stopp_pst") or 0  # 0 = av
    dagsstopp = bool(grense) and dag_pnl <= -a["konto_usd"] * grense / 100
    if dagsstopp and st.get("dagsstopp_dato") != idag:
        st["dagsstopp_dato"] = idag
        if send:
            ntfy("⛔ ARC 2.0 dagsgrense nådd", f"Papirtap i dag {usd_kort(dag_pnl, fortegn=True)}. Ingen nye innganger før i morgen.", 4, [])
    sendt = 0
    for inst in a["instrumenter"]:
        coin = inst["coin"]
        try:
            c = data["4h"][coin] if data else hent(coin, "4h", 1000)
        except Exception as e:  # noqa: BLE001
            print(f"[ARC 2.0] {inst['navn']}: kunne ikke hente lys: {e}")
            continue
        c = [x for x in c if x["t"] <= naa]
        if len(c) < 30:
            continue
        H = hendelser(c, d1, a)
        apen = {x["t"]: x for x in c}
        sist = st["siste_T"].get(coin)
        if sist is None:  # første kjøring: start fra lyset som går nå, ikke spill av historikk
            sist = c[-1]["t"] - 1
        for T in sorted(t for t in apen if sist < t <= naa):
            lys = apen[T]; HT = H.get(T, [])
            # 0) stop i lysene før T (hvis boten har stått stille en stund)
            if sjekk_stop(a, st, coin, [x for x in c if x["t"] < T], ntfy, send):
                sendt += 1
            # 1) utganger på åpningen
            p = st["pos"].get(coin)
            if p:
                for h in HT:
                    if h["type"] == "ut" and h["strategi"] == p["strategi"] and h["side"] == ("long" if p["lng"] else "short"):
                        lukk(a, p, lys["o"], T, "signal", ntfy, send); st["pos"].pop(coin, None); sendt += 1; p = None
                        break
            if p and p.get("maks_timer") and T >= p["t0"] + p["maks_timer"] * 3600 * 1000:
                lukk(a, p, lys["o"], T, "tid", ntfy, send); st["pos"].pop(coin, None); sendt += 1; p = None
            # 2) innganger
            for h in HT:
                if h["type"] != "inn" or coin in st["pos"] or len(st["pos"]) >= a["maks_apne"] or dagsstopp:
                    continue
                e = lys["o"]
                if (h["lng"] and h["stop"] >= e) or (not h["lng"] and h["stop"] <= e):
                    continue
                if naa - T > a["maks_forsinkelse_min"] * 60 * 1000:
                    print(f"[ARC 2.0] {inst['navn']}: signal fra {tid_oslo(T)} er for gammelt, hoppet over")
                    continue
                mengde, risiko, _ = storrelse(a, inst, e, h["stop"])
                p = {"navn": inst["navn"], "strategi": h["strategi"], "lng": h["lng"], "inngang": e, "stop": h["stop"],
                     "t0": T, "maks_timer": h["maks_timer"], "mengde": mengde, "risiko_usd": risiko}
                st["pos"][coin] = p
                pris_naa = c[-1]["c"] if data is None else e
                try:
                    import sjekk
                    p["advarsler"] = sjekk.advarsler(cfg, coin, pris_naa, h["stop"], c, naa)
                except Exception as ex:  # noqa: BLE001
                    print(f"[ARC 2.0] sjekk feilet: {ex}")
                if send:
                    import ai_kommentar
                    bt = btc_trend(d1, T)
                    p["ai"] = ai_kommentar.kommenter(
                        cfg, "ARC 2.0", inst["navn"], h["lng"], h["strategi"] + " på 4 t", pris_naa, h["stop"], c,
                        "BTC er " + ("over" if bt else "under") + " EMA50 på døgn", p.get("advarsler"),
                        ekstra=f"Volum på signallyset: {h.get('volum_x', 0):.1f} x snittet")
                if send:
                    apne_varsel(a, inst, p, pris_naa, ntfy, dag_pnl)
                sendt += 1
            st["siste_T"][coin] = T
        st["siste_T"].setdefault(coin, sist)
        # 3) stop innenfor lysene siden inngang (også lyset som går nå)
        if sjekk_stop(a, st, coin, c, ntfy, send):
            sendt += 1
    apne = ", ".join("%s %s" % (v["navn"], "long" if v["lng"] else "short") for v in st["pos"].values()) or "ingen"
    print(f"[ARC 2.0] åpne papirposisjoner: {apne}; varsler {sendt}")
    return sendt


# ----------------------------------------------------------------------------
# Rapporter
# ----------------------------------------------------------------------------
def rapport_linjer(cfg, state, dato=None):
    a = oppsett(cfg)
    rader, pnl = dagens_resultat(a, dato)
    linjer = [f"ARC 2.0 (papir, {a['risiko_pst']} % risiko):"]
    if rader:
        linjer.append(f"Lukket i dag: {len(rader)} handler, {pnl:+.2f} USD ({pnl / a['konto_usd'] * 100:+.2f} %)")
        for r in rader:
            linjer.append(f"  {r['instrument']} {r['retning']} ({r['strategi']}): {float(r['r']):+.2f} R, {r['grunn']}")
    else:
        linjer.append("Ingen lukkede handler i dag.")
    pos = (state.get("arc2") or {}).get("pos", {})
    if pos:
        mids = priser_naa()
        for coin, p in pos.items():
            m = mids.get(coin)
            if m:
                u = p["mengde"] * ((m - p["inngang"]) if p["lng"] else (p["inngang"] - m))
                linjer.append(f"Åpen: {p['navn']} {'long' if p['lng'] else 'short'} fra {fmt(p['inngang'])}, nå {fmt(m)} ({u / p['risiko_usd']:+.2f} R)")
            else:
                linjer.append(f"Åpen: {p['navn']} {'long' if p['lng'] else 'short'} fra {fmt(p['inngang'])}")
    else:
        linjer.append("Ingen åpne posisjoner.")
    alle = les_handler()
    if alle:
        tot = sum(float(r["pnl_usd"]) for r in alle)
        vinn = sum(1 for r in alle if float(r["pnl_usd"]) > 0)
        linjer.append(f"Totalt siden start: {len(alle)} handler, {vinn} i pluss, {tot:+.2f} USD ({tot / a['konto_usd'] * 100:+.2f} %)")
        med = [r for r in alle if r.get("advarsler")]
        if med:
            uten = [r for r in alle if not r.get("advarsler")]
            linjer.append(f"Med ⚠️: {len(med)} handler, {sum(float(r['r']) for r in med):+.1f} R · uten: {len(uten)}, {sum(float(r['r']) for r in uten):+.1f} R")
        ai = [r for r in alle if r.get("ai")]
        if ai:
            linjer.append("AI-vurdering: " + " · ".join(
                f"{v} {len([r for r in ai if r['ai'] == v])} ({sum(float(r['r']) for r in ai if r['ai'] == v):+.1f} R)"
                for v in ("grønn", "gul", "rød") if any(r["ai"] == v for r in ai)))
    return linjer, pnl


def status(cfg, state, ntfy):
    linjer, _ = rapport_linjer(cfg, state)
    print("\n".join(linjer))
    ntfy("📊 ARC-status", "\n".join(linjer), 3, [])
    return 0
