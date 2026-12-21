"""
ARC V7.7 – Testkonto (papir, rentes rente)

Regner ut hvordan en egen Hyperliquid-konto ville gått hvis du fulgte ALLE
ARC 2.0- og Toget-trend-varslene med høyere risiko enn i SizeProp-oppsettet.

Ingen ekte ordre. Modulen leser bare de papirhandlene ARC og Toget allerede
fører (arc2_handler.csv og Toget-staten) og regner om resultatet (R) til en
konto der hver trade risikerer en fast andel av saldoen ved inngang.

config.json:
  "testkonto": {
    "aktiv": true,
    "navn": "Testkonto",
    "start_belop": 50000,          # i kroner (valutakurs holdes fast)
    "valuta": "kr",
    "start_dato": "2026-12-21",    # handler åpnet før dette teller ikke
    "arc_risiko_pst": 3.0,
    "toget_risiko_pst": 2.1,
    "bilde_risiko_pst": 2.1,       # bilde-trades (0 = ikke med)
    "bilde_personer": ["Thomas"]   # hvem sine bilde-trades som tas med
  }
"""
import os
from datetime import datetime
from zoneinfo import ZoneInfo

OSLO = ZoneInfo("Europe/Oslo")

STANDARD = {"aktiv": False, "navn": "Testkonto", "start_belop": 50000, "valuta": "kr",
            "start_dato": "2026-12-21", "arc_risiko_pst": 3.0, "toget_risiko_pst": 2.1,
            "bilde_risiko_pst": 2.1, "bilde_personer": ["Thomas"]}


def oppsett(cfg):
    a = dict(STANDARD)
    a.update(cfg.get("testkonto") or {})
    return a


def _ms(dato):
    return int(datetime.strptime(dato, "%Y-%m-%d").replace(tzinfo=OSLO).timestamp() * 1000)


def _kr(x, fortegn=False):
    s = f"{abs(x):,.0f}".replace(",", " ")
    if fortegn:
        return ("+" if x >= 0 else "−") + s
    return ("−" if x < 0 else "") + s


def handler(arc_rader, toget_state, fra_ms, personer=None):
    """Lukkede handler fra begge strategier: (inn_ms, ut_ms, r, strategi, navn)."""
    ut = []
    for x in arc_rader or []:
        try:
            inn, utt, r = int(x["inn_tid"]), int(x["ut_tid"]), float(x["r"])
        except (KeyError, ValueError, TypeError):
            continue
        if inn >= fra_ms:
            ut.append((inn, utt, r, "arc", x.get("instrument", "")))
    for x in (toget_state or {}).get("handler", []):
        try:
            inn, utt, r = int(x["inn"]), int(x["ut"]), float(x["r"])
        except (KeyError, ValueError, TypeError):
            continue
        if inn >= fra_ms:
            ut.append((inn, utt, r, "toget", x.get("navn", "")))
    for person, bok in ((toget_state or {}).get("bilder") or {}).items():
        if personer is not None and person not in personer:
            continue
        for x in bok.get("handler", []):
            try:
                inn, utt, r = int(x["inn"]), int(x["ut"]), float(x["r"])
            except (KeyError, ValueError, TypeError):
                continue
            if inn >= fra_ms:
                ut.append((inn, utt, r, "bilde", f"{x.get('coin', '')} (bilde {person})"))
    return ut


def apne(arc_state, toget_state, fra_ms, personer=None):
    """Åpne posisjoner: (inn_ms, strategi, navn)."""
    ut = []
    for p in ((arc_state or {}).get("arc2") or {}).get("pos", {}).values():
        if int(p.get("t0", 0)) >= fra_ms:
            ut.append((int(p["t0"]), "arc", p.get("navn", "")))
    for p in (toget_state or {}).get("pos", {}).values():
        if int(p.get("t0", 0)) >= fra_ms:
            ut.append((int(p["t0"]), "toget", p.get("navn", "")))
    for person, bok in ((toget_state or {}).get("bilder") or {}).items():
        if personer is not None and person not in personer:
            continue
        for coin, p in bok.get("pos", {}).items():
            if int(p.get("t0", 0)) >= fra_ms:
                ut.append((int(p["t0"]), "bilde", f"{coin} (bilde {person})"))
    return ut


def beregn(a, lukket, aapne, dato=None):
    """Spiller av kontoen i tidsrekkefølge. Risiko settes av saldoen ved inngang."""
    rp = {"arc": a["arc_risiko_pst"] / 100, "toget": a["toget_risiko_pst"] / 100,
          "bilde": a.get("bilde_risiko_pst", 0) / 100}
    hend = []
    for k, (inn, utt, r, s, n) in enumerate(lukket):
        hend.append((inn, 1, k))
        hend.append((utt, 0, k))
    for k, (inn, s, n) in enumerate(aapne):
        hend.append((inn, 2, k))
    hend.sort(key=lambda e: (e[0], -e[1]))
    saldo = float(a["start_belop"])
    topp, fall = saldo, 0.0
    risiko, apen_risiko = {}, []
    dag = {"pnl": 0.0, "arc": 0, "toget": 0, "bilde": 0}
    per = {"arc": 0.0, "toget": 0.0, "bilde": 0.0}
    for t, typ, k in hend:
        if typ == 1:
            risiko[k] = saldo * rp[lukket[k][3]]
        elif typ == 2:
            s, n = aapne[k][1], aapne[k][2]
            apen_risiko.append((s, n, saldo * rp[s]))
        else:
            pnl = lukket[k][2] * risiko.get(k, 0)
            saldo += pnl
            per[lukket[k][3]] += pnl
            topp = max(topp, saldo)
            fall = min(fall, saldo / topp - 1)
            if dato and datetime.fromtimestamp(t / 1000, OSLO).strftime("%Y-%m-%d") == dato:
                dag["pnl"] += pnl
                dag[lukket[k][3]] += 1
    return {"saldo": saldo, "topp": topp, "fall": fall, "dag": dag, "apne": apen_risiko, "per": per,
            "antall": len(lukket), "vinnere": sum(1 for x in lukket if x[2] > 0)}


def rapport_linjer(cfg, arc_state, toget_state, arc_rader=None, dato=None):
    a = oppsett(cfg)
    if not a.get("aktiv"):
        return []
    if arc_rader is None:
        import arc2
        arc_rader = arc2.les_handler()
    fra = _ms(a["start_dato"])
    dato = dato or datetime.now(OSLO).strftime("%Y-%m-%d")
    personer = a.get("bilde_personer")
    lukket = handler(arc_rader, toget_state, fra, personer)
    aapne = apne(arc_state, toget_state, fra, personer)
    if not a.get("bilde_risiko_pst"):
        lukket = [x for x in lukket if x[3] != "bilde"]
        aapne = [x for x in aapne if x[1] != "bilde"]
    res = beregn(a, lukket, aapne, dato)
    v, start = a["valuta"], float(a["start_belop"])
    endring = res["saldo"] / start - 1
    pst = lambda x: str(x).replace(".", ",")  # noqa: E731
    deler = f"ARC {pst(a['arc_risiko_pst'])} % · Toget {pst(a['toget_risiko_pst'])} %"
    if a.get("bilde_risiko_pst"):
        hvem = "/".join(personer) if personer else "alle"
        deler += f" · Bilder {hvem} {pst(a['bilde_risiko_pst'])} %"
    linjer = [f"🧪 {a['navn']} (papir · {deler})",
              f"Saldo {_kr(res['saldo'])} {v} ({endring * 100:+.1f} %) · start {_kr(start)} {v}".replace(".", ",")]
    if res["antall"]:
        linjer.append(f"{res['antall']} lukket, {res['vinnere']} i pluss · største fall {res['fall'] * 100:.1f} %".replace(".", ","))
    if res["antall"]:
        p = res["per"]
        fordeling = f"ARC {_kr(p['arc'], True)} · Toget {_kr(p['toget'], True)}"
        if a.get("bilde_risiko_pst"):
            fordeling += f" · Bilder {_kr(p['bilde'], True)}"
        linjer.append(fordeling + f" {v}")
    d = res["dag"]
    if d["arc"] or d["toget"] or d["bilde"]:
        tall = [f"{d['arc']} ARC", f"{d['toget']} Toget"] + ([f"{d['bilde']} bilde"] if d["bilde"] else [])
        linjer.append(f"I dag {_kr(d['pnl'], True)} {v} ({', '.join(tall)})")
    if res["apne"]:
        tot = sum(x[2] for x in res["apne"])
        etikett = {"arc": "ARC", "toget": "Toget", "bilde": "bilde"}
        navn = ", ".join(n if s == "bilde" else f"{n} ({etikett[s]})" for s, n, _ in res["apne"])
        linjer.append(f"Åpne: {navn} · risiko {_kr(tot)} {v}")
    return linjer
