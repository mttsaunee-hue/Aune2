"""Advarsler uten AI (V7.3). Ingenting blokkeres – varselet får en ⚠️-linje, og advarselen lagres i
papirregnskapet så vi senere kan se om handler med advarsel går dårligere.

Sjekker:
  1) Stop uvanlig tett (under 0,5 ATR) eller ekstremt vid (over 15 %). Vid stop er normalt for Supertrend
     og gir ikke større risiko (størrelsen tilpasses), derfor bare ved ekstreme tilfeller.
  2) Spike: kursen har allerede gått mer enn 3 ATR de siste 8 timene.
  3) Makro: rentemøte (FOMC) eller KPI i USA innen 24 timer (eller for under 4 timer siden).
  4) Kvartalsrapport: dato i config (rapport_datoer) for aksjen innen 24 timer.
  Tekst fra Thomas (Risky, ingen SL, for gøy, rapport) vises som ℹ️-info via thomas_info(), ikke som advarsel.
"""
import re
from datetime import datetime, timedelta, timezone

H = 3600 * 1000

# Offisielle datoer. FOMC: federalreserve.gov (revidert 12.11.2026), beslutning 14:00 ET dag 2
# (26.–27. okt. 2027 er et strategimøte uten rentebeslutning). KPI: bls.gov, 08:30 ET.
FOMC_2027 = ["2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28", "2027-09-15", "2027-11-17"]
KPI_2027 = ["2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13", "2027-05-12", "2027-06-10",
            "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14", "2027-11-10", "2027-12-10"]


def _et_til_utc(dato, tt, mm):
    """Amerikansk østkysttid -> UTC. Sommertid i USA 2027: 14. mars – 7. november."""
    d = datetime.strptime(dato, "%Y-%m-%d")
    sommer = datetime(2027, 3, 14) <= d < datetime(2027, 11, 7)
    return datetime(d.year, d.month, d.day, tt, mm, tzinfo=timezone.utc) + timedelta(hours=4 if sommer else 5)


def makro_hendelser(cfg=None):
    ut = [("Rentemøte (FOMC)", _et_til_utc(d, 14, 0)) for d in FOMC_2027]
    ut += [("KPI (USA)", _et_til_utc(d, 8, 30)) for d in KPI_2027]
    for navn, dato in ((cfg or {}).get("sjekk") or {}).get("ekstra_hendelser", {}).items():
        try:
            ut.append((navn, datetime.fromisoformat(dato).replace(tzinfo=timezone.utc)))
        except ValueError:
            pass
    return ut


def _atr_snitt(lys, n=14):
    if len(lys) < n + 1:
        return None
    tr = [max(lys[j]["h"] - lys[j]["l"], abs(lys[j]["h"] - lys[j - 1]["c"]), abs(lys[j]["l"] - lys[j - 1]["c"]))
          for j in range(len(lys) - n, len(lys))]
    return sum(tr) / n


def advarsler(cfg, coin, pris, stop, c4, naa_ms, sjekk_stop=True):
    """c4 = 4t-lys (siste kan være uferdig). Gir en liste med korte advarsler."""
    s = (cfg.get("sjekk") or {})
    if s.get("aktiv") is False:
        return []
    ut = []
    lukket = [x for x in c4 if x["t"] + 4 * H <= naa_ms]
    atr = _atr_snitt(lukket)
    if atr and pris:
        avst = abs(pris - stop)
        if sjekk_stop:
            if avst < s.get("min_stop_atr", 0.5) * atr:
                ut.append(f"Veldig tett stop ({avst / atr:.1f} ATR) – lett å bli stoppet ut av støy")
            elif avst / pris > s.get("maks_stop_pst", 15) / 100:
                ut.append(f"Veldig vid stop ({avst / pris * 100:.1f} %) – liten posisjon, lang vei til stop")
        if len(lukket) >= 2:
            beveg = abs(pris - lukket[-2]["c"])
            if beveg > s.get("spike_atr", 3.0) * atr:
                ut.append(f"Spike: kursen har gått {beveg / atr:.1f} ATR de siste 8 timene – fare for tilbakeslag")
        if atr / pris > s.get("hoy_vol_pst", 5) / 100:
            ut.append(f"Svært urolig marked (ATR {atr / pris * 100:.1f} % per 4 t)")
    naa = datetime.fromtimestamp(naa_ms / 1000, timezone.utc)
    for navn, t in makro_hendelser(cfg):
        timer = (t - naa).total_seconds() / 3600
        if -4 <= timer <= 24:
            ut.append(f"{navn} {'om %.0f t' % timer if timer >= 1 else 'nå nettopp'} – kan gi store bevegelser")
    if coin.startswith("xyz:"):
        navn = coin.split(":")[1]
        for d in (s.get("rapport_datoer") or {}).get(navn, []):
            try:
                timer = (datetime.fromisoformat(d).replace(tzinfo=timezone.utc) - naa).total_seconds() / 3600
            except ValueError:
                continue
            if -12 <= timer <= 36:
                ut.append(f"Kvartalsrapport for {navn} {d[:10]}")
    return ut


def thomas_info(tekst):
    """Hva Thomas selv skrev i signalet. Vises som info (ℹ️), ikke advarsel: han merker de fleste signaler
    «Risky», og i testen gikk de minst like bra som resten."""
    if not tekst:
        return None
    t = tekst.lower(); merker = []
    if re.search(r"risky|risikabel", t): merker.append("Risky")
    if re.search(r"ingen sl|uten sl|null sl", t): merker.append("ingen SL")
    if re.search(r"for gøy|for moro|gambl", t): merker.append("for gøy/gambling")
    if re.search(r"rapport|earnings", t): merker.append("rapport")
    if re.search(r"% av full|av full ønsket", t): merker.append("delvis posisjon")
    return ("Thomas skrev: " + ", ".join(merker)) if merker else None


def linjer(adv):
    return ["⚠️ " + a for a in adv]
