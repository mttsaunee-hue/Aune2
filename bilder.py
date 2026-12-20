"""Bilde-trades (V7.6) – papirtest av posisjonsskjermbilder fra Thomas og Gøkki.

Boten laster ned bildene de poster i gruppa og lar Claude lese dem. Er det et skjermbilde av en åpen posisjon
(f.eks. SizeProp-kortet med ETHUSDT LONG 2X, entry og markedspris), føres det som en papirhandel med samme
regler som backtestene: stop 1 x ATR(14) på 4 t, lukk etter 72 timer. Memes og vanlige charts hoppes over.
Ingen handelsvarsler: resultatet kommer i dagsrapporten, per person og med/mot trend.
Tilstanden lagres kryptert sammen med Toget-trend (toget_state.enc). Bildene lagres ikke.
"""
import json
import os
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import arc2

OSLO = ZoneInfo("Europe/Oslo")
STANDARD = {
    "aktiv": True,
    "personer": {"Thomas": 1428499633, "Gøkki": 7510918150},
    "modell": "claude-haiku-5-5",
    "maks_per_kjoring": 12,
    "maks_forsinkelse_min": 30,
    "risiko_pst": 0.25,
    "stop_atr": 1.0,
    "maks_timer": 72,
}
EKSTRA_ALIAS = {"AAPL": "xyz:AAPL", "GOOGL": "xyz:GOOGL", "GOOG": "xyz:GOOGL", "AMZN": "xyz:AMZN", "MU": "xyz:MU",
                "XAU": "xyz:GOLD", "XAUT": "xyz:GOLD", "XAG": "xyz:SILVER", "COIN": "xyz:COIN", "AMD": "xyz:AMD",
                "MSTR": "xyz:MSTR", "NFLX": "xyz:NFLX", "ORCL": "xyz:ORCL", "INTC": "xyz:INTC"}
PROMPT = (
    "Dette er et bilde postet i en trading-chat. Avgjør om det viser en ÅPEN posisjon (et posisjonskort eller en "
    "posisjonsliste fra en børs/prop-firma, typisk med instrument, LONG/SHORT, entry price og market price). "
    "Charts uten posisjonsinfo, lukkede/realiserte trades, utbetalingsbevis og memes er IKKE åpne posisjoner. "
    "Svar KUN med JSON: {\"posisjon\": true|false, \"instrument\": \"f.eks. ETHUSDT eller TSLA\", "
    "\"retning\": \"long\"|\"short\", \"entry\": tall eller null, \"giring\": tall eller null, "
    "\"plattform\": \"f.eks. SizeProp\"}. Er det flere posisjoner, ta den største."
)


def oppsett(cfg):
    a = dict(STANDARD)
    a.update(cfg.get("bilder") or {})
    if not (cfg.get("bilder") or {}).get("modell"):
        a["modell"] = (cfg.get("ai_kommentar") or {}).get("modell") or a["modell"]
    k = cfg.get("konto") or {}
    a["konto_usd"] = float(a.get("konto_usd") or k.get("storrelse_usd", 5000))
    a["avgift_pst"] = float(k.get("avgift_rundtur_pst", 0.09))
    return a


def til_coin(instrument):
    import toget
    s = re.sub(r"[^A-Z0-9&]", "", (instrument or "").upper())
    s = re.sub(r"(USDT|USDC|USD|PERP)$", "", s)
    return toget.ALIAS.get(s) or EKSTRA_ALIAS.get(s)


def les_bilde(a, data_b64, mime="image/jpeg"):
    """Claude leser bildet. Gir dict eller None."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
        r = anthropic.Anthropic().messages.create(
            model=a["modell"], max_tokens=200, timeout=40,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data_b64}},
                {"type": "text", "text": PROMPT}]}])
        svar = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        m = re.search(r"\{.*\}", svar, re.S)
        return json.loads(m.group(0)) if m else None
    except Exception as e:  # noqa: BLE001
        print(f"[Bilder] AI-lesing feilet: {e}")
        return None


def _lukk(a, bok, coin, pris, T, grunn):
    p = bok["pos"].pop(coin)
    brutto = p["mengde"] * ((pris - p["inngang"]) if p["lng"] else (p["inngang"] - pris))
    pnl = brutto - p["mengde"] * p["inngang"] * a["avgift_pst"] / 100
    r = pnl / p["risiko_usd"] if p["risiko_usd"] else 0
    bok.setdefault("handler", []).append({"inn": p["t0"], "ut": T, "coin": coin, "lng": p["lng"], "med_trend": p["med_trend"],
                                          "inngang": p["inngang"], "utgang": pris, "grunn": grunn, "r": round(r, 2),
                                          "etterslep_pst": p.get("etterslep_pst")})
    bok["handler"] = bok["handler"][-500:]


def kjor(cfg, st, meldinger, les=None, naa_ms=None):
    """meldinger: [{"fra", "t", "bilde" (base64), "mime"}]. les = funksjon for bildelesing (til test)."""
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return 0
    les = les or (lambda m: les_bilde(a, m["bilde"], m.get("mime", "image/jpeg")))
    navn_for = {v: k for k, v in a["personer"].items()}
    b = st.setdefault("bilder", {})
    naa = naa_ms or int(time.time() * 1000)
    # 1) stop og tid for alle bøkene
    for person, bok in b.items():
        for coin, p in list(bok.get("pos", {}).items()):
            try:
                c = arc2.hent(coin, "15m", 320)
            except Exception as e:  # noqa: BLE001
                print(f"[Bilder] {coin}: kunne ikke hente lys: {e}")
                continue
            for x in c:
                if x["t"] >= p["t0"] and ((x["l"] <= p["stop"]) if p["lng"] else (x["h"] >= p["stop"])):
                    _lukk(a, bok, coin, min(p["stop"], x["o"]) if p["lng"] else max(p["stop"], x["o"]), x["t"], "stop")
                    break
            if coin in bok["pos"] and naa >= p["t0"] + a["maks_timer"] * 3600 * 1000:
                _lukk(a, bok, coin, c[-1]["c"], naa, "tid")
    # 2) nye bilder
    n = 0
    for m in (meldinger or [])[: a["maks_per_kjoring"]]:
        if naa - m["t"] > a["maks_forsinkelse_min"] * 60 * 1000:
            continue
        person = navn_for.get(m.get("fra"))
        if not person:
            continue
        d = les(m)
        if not d or not d.get("posisjon"):
            continue
        coin = til_coin(d.get("instrument")); lng = str(d.get("retning", "")).lower().startswith("l")
        if not coin:
            print(f"[Bilder] {person}: ukjent instrument «{d.get('instrument')}»")
            continue
        bok = b.setdefault(person, {}); bok.setdefault("pos", {})
        p = bok["pos"].get(coin)
        if p and p["lng"] == lng:
            continue  # samme posisjon vist på nytt
        try:
            import toget
            over, atr4, c4 = toget.trend_og_atr(coin, naa)
        except Exception as e:  # noqa: BLE001
            print(f"[Bilder] {coin}: kursdata feilet: {e}")
            continue
        if over is None:
            continue
        pris = c4[-1]["c"]
        if p:
            _lukk(a, bok, coin, pris, naa, "snudd")
        stop = pris - a["stop_atr"] * atr4 if lng else pris + a["stop_atr"] * atr4
        risiko = a["konto_usd"] * a["risiko_pst"] / 100
        entry = d.get("entry")
        try:
            slep = (pris / float(entry) - 1) * 100 * (1 if lng else -1) if entry else None
        except (TypeError, ValueError, ZeroDivisionError):
            slep = None
        bok["pos"][coin] = {"lng": lng, "inngang": pris, "stop": stop, "t0": naa, "mengde": risiko / abs(pris - stop),
                            "risiko_usd": risiko, "med_trend": over == lng, "hans_entry": entry,
                            "etterslep_pst": round(slep, 2) if slep is not None else None, "plattform": d.get("plattform")}
        n += 1
        print(f"[Bilder] {person}: {coin} {'long' if lng else 'short'} fra skjermbilde ({d.get('plattform')}), entry hans {entry}")
    print(f"[Bilder] nye papirhandler fra bilder: {n}")
    return n


def rapport_linjer(cfg, st, dato=None):
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return []
    b = (st or {}).get("bilder") or {}
    dato = dato or datetime.now(OSLO).strftime("%Y-%m-%d")
    linjer = ["📸 Bilde-trades (papirtest):"]
    for person in a["personer"]:
        bok = b.get(person) or {}
        h = bok.get("handler", []); pos = bok.get("pos", {})
        idag = [x for x in h if datetime.fromtimestamp(x["ut"] / 1000, OSLO).strftime("%Y-%m-%d") == dato]
        tekst = f"{person}: "
        tekst += f"i dag {len(idag)} lukket ({sum(x['r'] for x in idag):+.1f}R)" if idag else "ingen lukket i dag"
        if pos:
            tekst += ", åpne: " + ", ".join(f"{c.replace('xyz:', '')} {'L' if p['lng'] else 'S'}" for c, p in pos.items())
        linjer.append(tekst)
        if h:
            med = [x for x in h if x["med_trend"]]
            slep = [x["etterslep_pst"] for x in h if x.get("etterslep_pst") is not None]
            linjer.append(f"   totalt {len(h)}: {sum(x['r'] for x in h):+.1f}R (med trend {sum(x['r'] for x in med):+.1f}R)"
                          + (f", snitt etterslep {sum(slep) / len(slep):+.2f} %" if slep else ""))
    return linjer
