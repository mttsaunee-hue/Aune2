"""
ARC – automatisk handel på Hyperliquid for signaler merket GOD MULIGHET.

Sikkerhet først:
  - Er av som standard (config "handel.aktiv": false) og starter på testnett.
  - Bruker en API-wallet (agent) som kan handle, men IKKE kan ta ut penger.
  - Hver trade får stop-loss og take-profit som ligger på børsen (reduce-only).
  - Harde sperrer: maks åpne posisjoner, maks dagstap, maks posisjonsstørrelse,
    ingen ny trade i et instrument som allerede har posisjon, og ingen trade hvis
    prisen har flyttet seg for langt fra signalets entry.

Hemmeligheter (GitHub Secrets, aldri i filer):
  HL_PRIVATE_KEY      privat nøkkel til API-walleten (agent)
  HL_ACCOUNT_ADDRESS  adressen til hovedkontoen (den med pengene)
"""

import csv
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

HANDEL_LOGG = "handler.csv"
HANDEL_KOLONNER = [
    "tid_utc", "nett", "instrument", "coin", "retning", "storrelse", "entry_signal", "entry_fylt",
    "stop", "mal", "risiko_usd", "ekspo_usd", "status", "detaljer",
]

MAINNET = "https://api.hyperliquid.xyz"
TESTNET = "https://api.hyperliquid-testnet.xyz"


class HandelStoppet(Exception):
    """En sikkerhetssperre stoppet traden (ikke en feil)."""


def _cfg(cfg):
    h = dict(cfg.get("handel") or {})
    h.setdefault("aktiv", False)
    h.setdefault("nett", "testnett")
    h.setdefault("risiko_pst", 0.5)
    h.setdefault("maks_posisjon_usd", 2000)
    h.setdefault("maks_apne_posisjoner", 2)
    h.setdefault("maks_dagstap_usd", 50)
    h.setdefault("maks_avvik_fra_entry_pst_av_stop", 30)
    h.setdefault("slippage_pst", 1.0)
    h.setdefault("tillat_aksjer", True)
    return h


def _base_url(h):
    return MAINNET if h["nett"] == "ekte" else TESTNET


def _avrund_pris(px, sz_dec):
    """Hyperliquid: maks 5 signifikante siffer og maks (6 - szDecimals) desimaler for perps."""
    return round(float(f"{px:.5g}"), max(0, 6 - sz_dec))


def koble_til(cfg):
    """Returnerer (exchange, info, adresse, h). Kaster RuntimeError hvis hemmeligheter mangler."""
    from eth_account import Account
    from hyperliquid.exchange import Exchange
    from hyperliquid.info import Info

    h = _cfg(cfg)
    nokkel = os.environ.get("HL_PRIVATE_KEY", "").strip()
    adresse = os.environ.get("HL_ACCOUNT_ADDRESS", "").strip()
    if not nokkel or not adresse:
        raise RuntimeError("HL_PRIVATE_KEY eller HL_ACCOUNT_ADDRESS mangler i GitHub Secrets")
    wallet = Account.from_key(nokkel)
    url = _base_url(h)
    dexer = ["", "xyz"] if h["tillat_aksjer"] else [""]
    try:
        info = Info(url, skip_ws=True, perp_dexs=dexer)
    except Exception:  # noqa: BLE001  (f.eks. testnett uten xyz-aksjene)
        dexer = [""]
        info = Info(url, skip_ws=True, perp_dexs=dexer)
    exchange = Exchange(wallet, url, account_address=adresse, perp_dexs=dexer)
    h["_dexer"] = dexer
    h["_agent"] = wallet.address
    return exchange, info, adresse, h


def kontostatus(info, adresse, h):
    """Kontoverdi, åpne posisjoner (coin -> størrelse) og realisert resultat i dag (Oslo-tid)."""
    verdi, posisjoner = 0.0, {}
    for dex in h["_dexer"]:
        st = info.user_state(adresse, dex)
        verdi += float(st.get("marginSummary", {}).get("accountValue", 0) or 0)
        for p in st.get("assetPositions", []):
            szi = float(p["position"]["szi"])
            if szi != 0:
                posisjoner[p["position"]["coin"]] = szi
    midnatt = datetime.now(ZoneInfo("Europe/Oslo")).replace(hour=0, minute=0, second=0, microsecond=0)
    fills = info.user_fills_by_time(adresse, int(midnatt.timestamp() * 1000)) or []
    dagens = sum(float(f.get("closedPnl", 0)) - float(f.get("fee", 0)) for f in fills)
    return verdi, posisjoner, dagens


def logg_handel(rad):
    ny = not os.path.exists(HANDEL_LOGG)
    with open(HANDEL_LOGG, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if ny:
            w.writerow(HANDEL_KOLONNER)
        w.writerow([rad.get(k, "") for k in HANDEL_KOLONNER])


def _sjekk_svar(svar, hva):
    """Hyperliquid svarer {'status':'ok','response':{'data':{'statuses':[...]}}}; feil kan ligge i statuses."""
    if not isinstance(svar, dict) or svar.get("status") != "ok":
        raise RuntimeError(f"{hva} avvist: {svar}")
    data = (svar.get("response") or {}).get("data") or {}
    for s in data.get("statuses", []):
        if isinstance(s, dict) and "error" in s:
            raise RuntimeError(f"{hva} avvist: {s['error']}")
    return data.get("statuses", [])


def planlegg(handel_sig, inst, mid, verdi, posisjoner, dagens, h, sz_dec):
    """Regner ut størrelse og sjekker alle sperrer. Ren funksjon (lett å teste). Kaster HandelStoppet."""
    coin = inst["coin"]
    retning = handel_sig["retning"]
    entry, stop, mal = handel_sig["entry"], handel_sig["stop"], handel_sig["mal"]
    if coin in posisjoner:
        raise HandelStoppet(f"har allerede posisjon i {inst['navn']}")
    if len(posisjoner) >= h["maks_apne_posisjoner"]:
        raise HandelStoppet(f"maks {h['maks_apne_posisjoner']} åpne posisjoner er nådd")
    if dagens <= -abs(h["maks_dagstap_usd"]):
        raise HandelStoppet(f"dagstap {dagens:.0f} USD har nådd grensen på {h['maks_dagstap_usd']} USD")
    if verdi <= 0:
        raise HandelStoppet("kontoverdien er 0")
    stopp_avstand = abs(entry - stop)
    if stopp_avstand <= 0:
        raise HandelStoppet("ugyldig stop")
    # prisen må fortsatt være på riktig side og ikke ha løpt fra entry
    if (retning == "long" and not (stop < mid < mal)) or (retning == "short" and not (mal < mid < stop)):
        raise HandelStoppet(f"prisen ({mid}) er utenfor stop/mål")
    if abs(mid - entry) > stopp_avstand * h["maks_avvik_fra_entry_pst_av_stop"] / 100:
        raise HandelStoppet(f"prisen har flyttet seg for langt fra entry ({entry} -> {mid})")
    # størrelse ut fra risiko mot faktisk pris
    risiko_usd = verdi * h["risiko_pst"] / 100
    avstand_naa = abs(mid - stop)
    sz = risiko_usd / avstand_naa
    maks_ekspo = min(h["maks_posisjon_usd"], verdi * inst.get("giring", 1))
    if sz * mid > maks_ekspo:
        sz = maks_ekspo / mid
    sz = round(sz, sz_dec)
    if sz <= 0 or sz * mid < 11:
        raise HandelStoppet(f"posisjonen blir for liten ({sz * mid:.2f} USD, minimum ca. 10 USD)")
    return {
        "sz": sz,
        "risiko_usd": sz * avstand_naa,
        "ekspo_usd": sz * mid,
        "stop": _avrund_pris(stop, sz_dec),
        "mal": _avrund_pris(mal, sz_dec),
    }


def utfor(cfg, inst, handel_sig, ntfy_send=None):
    """Åpner traden med stop-loss og take-profit. Returnerer kort statustekst. Kaster aldri videre."""
    h = _cfg(cfg)
    rad = {
        "tid_utc": datetime.utcnow().strftime("%Y-%m-%d %H:%M"),
        "nett": h["nett"],
        "instrument": inst["navn"],
        "coin": inst["coin"],
        "retning": handel_sig["retning"],
        "entry_signal": handel_sig["entry"],
    }
    try:
        if inst["coin"].startswith("xyz:") and not h["tillat_aksjer"]:
            raise HandelStoppet("aksjer er slått av for handel")
        exchange, info, adresse, h = koble_til(cfg)
        coin = inst["coin"]
        if coin not in info.name_to_coin:
            raise HandelStoppet(f"{coin} finnes ikke på {h['nett']}")
        sz_dec = info.asset_to_sz_decimals[info.coin_to_asset[coin]]
        dex = coin.split(":")[0] if ":" in coin else ""
        mid = float(info.all_mids(dex)[coin])
        verdi, posisjoner, dagens = kontostatus(info, adresse, h)
        plan = planlegg(handel_sig, inst, mid, verdi, posisjoner, dagens, h, sz_dec)
        rad.update(storrelse=plan["sz"], stop=plan["stop"], mal=plan["mal"],
                   risiko_usd=f'{plan["risiko_usd"]:.2f}', ekspo_usd=f'{plan["ekspo_usd"]:.2f}')

        er_kjop = handel_sig["retning"] == "long"
        exchange.update_leverage(int(inst.get("giring", 1)), coin, is_cross=False)
        statuser = _sjekk_svar(
            exchange.market_open(coin, er_kjop, plan["sz"], None, h["slippage_pst"] / 100), "Åpningsordre"
        )
        fylt = next((s["filled"] for s in statuser if isinstance(s, dict) and "filled" in s), None)
        if not fylt:
            raise RuntimeError(f"Åpningsordren ble ikke fylt: {statuser}")
        sz_fylt = float(fylt["totalSz"])
        rad["entry_fylt"] = fylt["avgPx"]

        def trigger(px, tpsl):
            grense = exchange._slippage_price(coin, not er_kjop, 0.05, px)  # noqa: SLF001
            return {
                "coin": coin, "is_buy": not er_kjop, "sz": sz_fylt, "limit_px": grense,
                "order_type": {"trigger": {"triggerPx": px, "isMarket": True, "tpsl": tpsl}},
                "reduce_only": True,
            }

        try:
            _sjekk_svar(exchange.bulk_orders([trigger(plan["stop"], "sl"), trigger(plan["mal"], "tp")]), "SL/TP")
        except Exception as e:  # noqa: BLE001
            # uten stop-loss skal posisjonen ikke stå åpen
            exchange.market_close(coin)
            raise RuntimeError(f"SL/TP feilet, posisjonen ble lukket igjen: {e}") from e

        rad["status"] = "apnet"
        tekst = (
            f'{"TESTNETT: " if h["nett"] != "ekte" else ""}Åpnet {handel_sig["retning"].upper()} {inst["navn"]} '
            f'{sz_fylt} @ {fylt["avgPx"]}\nSL {plan["stop"]}  TP {plan["mal"]}\n'
            f'Risiko ca. {plan["risiko_usd"]:.0f} USD, størrelse {plan["ekspo_usd"]:.0f} USD'
        )
        if ntfy_send:
            ntfy_send(f'Trade åpnet: {inst["navn"]}', tekst, 4, ["robot"])
        print("   HANDEL:", tekst.replace("\n", " | "))
        return tekst
    except HandelStoppet as e:
        rad["status"], rad["detaljer"] = "stoppet", str(e)
        print(f"   HANDEL stoppet av sperre: {e}")
        return f"stoppet: {e}"
    except Exception as e:  # noqa: BLE001
        rad["status"], rad["detaljer"] = "feil", f"{type(e).__name__}: {e}"[:300]
        print(f"   HANDEL FEIL: {rad['detaljer']}")
        if ntfy_send:
            try:
                ntfy_send(f'Trade FEILET: {inst["navn"]}', rad["detaljer"][:300], 4, ["warning"])
            except Exception:  # noqa: BLE001
                pass
        return f"feil: {rad['detaljer']}"
    finally:
        logg_handel(rad)


def status(cfg):
    """For modus «handelstatus»: sjekker tilkobling, konto og posisjoner uten å handle."""
    h = _cfg(cfg)
    print(f'Handel aktiv i config: {h["aktiv"]}  |  nett: {h["nett"]}  |  kun GOD MULIGHET')
    try:
        exchange, info, adresse, h = koble_til(cfg)
    except Exception as e:  # noqa: BLE001
        print(f"FEIL: {type(e).__name__}: {e}")
        return 1
    print(f"Hovedkonto: {adresse[:6]}…{adresse[-4:]}   API-wallet: {h['_agent'][:6]}…{h['_agent'][-4:]}")
    print(f"Markeder lastet: {'krypto + aksjer (xyz)' if 'xyz' in h['_dexer'] else 'bare krypto'}")
    verdi, posisjoner, dagens = kontostatus(info, adresse, h)
    print(f"Kontoverdi: {verdi:.2f} USD   Realisert i dag: {dagens:+.2f} USD")
    print(f"Åpne posisjoner: {posisjoner or 'ingen'}")
    instrumenter = [i for i in cfg["instrumenter"] if h["tillat_aksjer"] or not i["coin"].startswith("xyz:")]
    mangler = [i["navn"] for i in instrumenter if i["coin"] not in info.name_to_coin]
    if mangler:
        print(f"Finnes ikke på {h['nett']} (blir hoppet over): {', '.join(mangler)}")
    print(f'Sperrer: maks {h["maks_apne_posisjoner"]} åpne, dagstap {h["maks_dagstap_usd"]} USD, '
          f'risiko {h["risiko_pst"]} % per trade, maks {h["maks_posisjon_usd"]} USD per posisjon')
    return 0


def testordre(cfg, ntfy_send=None):
    """Kun testnett: åpner en minste BTC-long med SL/TP, venter litt og lukker. Verifiserer hele kjeden."""
    h = _cfg(cfg)
    if h["nett"] == "ekte":
        print("Testordre er bare tillatt på testnett.")
        return 1
    try:
        exchange, info, adresse, h = koble_til(cfg)
        mid = float(info.all_mids()["BTC"])
        sz_dec = info.asset_to_sz_decimals[info.coin_to_asset["BTC"]]
        sz = round(max(12 / mid, 10 ** -sz_dec), sz_dec)
        exchange.update_leverage(2, "BTC", is_cross=False)
        statuser = _sjekk_svar(exchange.market_open("BTC", True, sz, None, 0.01), "Testordre")
        fylt = next((s["filled"] for s in statuser if isinstance(s, dict) and "filled" in s), None)
        if not fylt:
            raise RuntimeError(f"ikke fylt: {statuser}")
        sl, tp = _avrund_pris(mid * 0.97, sz_dec), _avrund_pris(mid * 1.03, sz_dec)
        trig = lambda px, k: {  # noqa: E731
            "coin": "BTC", "is_buy": False, "sz": float(fylt["totalSz"]),
            "limit_px": exchange._slippage_price("BTC", False, 0.05, px),  # noqa: SLF001
            "order_type": {"trigger": {"triggerPx": px, "isMarket": True, "tpsl": k}}, "reduce_only": True,
        }
        _sjekk_svar(exchange.bulk_orders([trig(sl, "sl"), trig(tp, "tp")]), "SL/TP")
        print(f"OK  åpnet {fylt['totalSz']} BTC @ {fylt['avgPx']} med SL {sl} og TP {tp}")
        time.sleep(3)
        for o in info.open_orders(adresse):
            if o["coin"] == "BTC":
                exchange.cancel("BTC", o["oid"])
        _sjekk_svar(exchange.market_close("BTC"), "Lukking")
        print("OK  lukket posisjonen og fjernet SL/TP. Hele kjeden virker.")
        if ntfy_send:
            ntfy_send("Testordre OK (testnett)", "Åpnet og lukket en liten BTC-posisjon med SL/TP.", 3, ["robot"])
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"FEIL: {type(e).__name__}: {e}")
        return 1
