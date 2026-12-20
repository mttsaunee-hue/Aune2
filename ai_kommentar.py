"""AI-kommentar (V7.4) – kun kommentar, aldri filter.

Når ARC 2.0 eller Toget-trend sender et inngangsvarsel, får Claude kursdataene og skriver en kort vurdering:
grønn (ser ryddig ut), gul (noe å passe på) eller rød (ville vært forsiktig). Varselet sendes uansett.
Vurderingen lagres i papirregnskapet, så rapportene kan vise om grønne handler faktisk går bedre enn røde.
Krever ANTHROPIC_API_KEY. Feiler kallet, sendes varselet uten kommentar.
"""
import json
import os
import re

SYSTEM = (
    "Du er en nøktern og ærlig tradingassistent for en norsk trader. Et regelbasert system har allerede gitt et "
    "inngangssignal, og traderen bestemmer selv om han tar det. Din jobb er bare å kommentere: se på kursdataene "
    "og si kort om oppsettet ser ryddig ut eller om det er noe å passe på (for eksempel at kursen allerede har gått "
    "langt, at den står rett under et tydelig motstandsnivå, at stoppen ligger der mange stopper ligger, at markedet "
    "er urolig, eller at det kommer viktige nyheter). Ikke gjett på fremtiden med sikkerhet, og ikke gi råd om "
    "størrelse. Svar KUN med JSON: {\"vurdering\": \"grønn\" | \"gul\" | \"rød\", \"kommentar\": \"én kort setning på norsk, maks 15 ord\", \"risiko\": \"den viktigste risikoen i maks 8 ord\"}"
)


def oppsett(cfg):
    a = {"aktiv": True, "modell": (cfg.get("ai") or {}).get("modell", "claude-haiku-5-5"), "maks_tokens": 300}
    a.update(cfg.get("ai_kommentar") or {})
    return a


def _lys_tekst(c4, antall=30):
    rader = []
    for x in c4[-antall:]:
        rader.append(f"{x['o']:.6g},{x['h']:.6g},{x['l']:.6g},{x['c']:.6g},{x['v']:.4g}")
    return "\n".join(rader)


def kommenter(cfg, modul, instrument, lng, strategi, pris, stop, c4, trend_tekst, advarsler=None, ekstra=None):
    """Gir {"vurdering", "kommentar", "risiko"} eller None."""
    a = oppsett(cfg)
    if not a.get("aktiv") or not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    try:
        import anthropic
        tekst = (
            f"Modul: {modul}\nSignal: {instrument} {'LONG' if lng else 'SHORT'} ({strategi})\n"
            f"Pris nå: {pris:.6g}\nStop: {stop:.6g} ({abs(pris - stop) / pris * 100:.2f} % unna)\n"
            f"Trend: {trend_tekst}\n"
            f"Regelbaserte advarsler: {'; '.join(advarsler) if advarsler else 'ingen'}\n"
            + (f"{ekstra}\n" if ekstra else "")
            + f"Siste 30 lys på 4 timer (open,high,low,close,volum), eldst først:\n{_lys_tekst(c4)}"
        )
        r = anthropic.Anthropic().messages.create(
            model=a["modell"], max_tokens=int(a["maks_tokens"]), system=SYSTEM,
            messages=[{"role": "user", "content": tekst}], timeout=40,
        )
        svar = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        m = re.search(r"\{.*\}", svar, re.S)
        d = json.loads(m.group(0)) if m else {}
        v = str(d.get("vurdering", "")).lower().replace("gronn", "grønn").replace("rod", "rød")
        if v not in ("grønn", "gul", "rød"):
            return None
        return {"vurdering": v, "kommentar": str(d.get("kommentar", ""))[:300], "risiko": str(d.get("risiko", ""))[:80]}
    except Exception as e:  # noqa: BLE001
        print(f"[AI-kommentar] feilet: {e}")
        return None


def linjer(k):
    """Én kort linje i varselet, f.eks. «🤖🟡 Står rett under forrige topp.»"""
    if not k:
        return []
    ikon = {"grønn": "🟢", "gul": "🟡", "rød": "🔴"}[k["vurdering"]]
    return [f"🤖{ikon} {k['kommentar']}"]
