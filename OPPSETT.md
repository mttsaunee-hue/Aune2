# ARC V7.7 – ARC 2.0, Toget-trend og GØKKI

V7.7: **papirtest på høyere risiko**, på to måter:
- 🧪 **Testkonto** (`testkonto.py`, på som standard): regner ut hvordan 50 000 kr ville gått om du fulgte ALLE ARC- og Toget-trades og bilde-tradene til Thomas med 3 % / 2,1 % / 2,1 % risiko, rentes rente. Viser også hvor mye hver del har bidratt med (`bilde_risiko_pst` 0 tar bildene ut). Bruker de samme papirhandlene som før, med ekte Hyperliquid-priser. Står i status og dagsrapport.
- 🟦 **Hyperliquid testnett** (`hl_papir.py`, av til du har satt det opp): boten legger inn ekte ordre med stop-loss på testnett (falske penger) når ARC eller Toget åpner, og lukker når de lukker. Aksjer (xyz) finnes trolig ikke på testnett og hoppes over der. Testnett har egne priser og tynnere ordrebok, så Testkonto er fasiten for resultat – testnett viser at ordrene virker.

Oppsett testnett: 1) app.hyperliquid-testnet.xyz → koble til samme lommebok → hent test-USDC i faucet. 2) More → API → lag API-wallet, godkjenn, kopier privat nøkkel. 3) GitHub Secrets: `HL_TEST_PRIVATE_KEY` (nøkkelen) og `HL_TEST_ACCOUNT_ADDRESS` (adressen til hovedlommeboka). 4) Kjør workflowen med modus **hltest** – du skal få «Testordre OK (testnett)». 5) Sett `hl_papir.aktiv` til `true` i config.json.


V7.6: **Bilde-trades** (`bilder.py`). Boten laster ned bildene Thomas og Gøkki poster, og AI leser posisjonsskjermbildene (f.eks. SizeProp-kortet). Åpne posisjoner føres som papirhandler (stop 1 ATR, 72 t). Ingen handelsvarsler – resultatet står under 📸 i dagsrapporten, med hvor langt etter dem vi kom inn (etterslep).

V7.5: kortere varsler med emojier (📈/📉 inngang, ✅/❌ lukk, 🛑 stop, 🚂 Toget, 🤖 AI på én linje).

V7.4: **AI-kommentar** (`ai_kommentar.py`). Inngangsvarslene fra ARC 2.0 og Toget-trend får en kort vurdering fra Claude: 🟢 grønn, 🟡 gul eller 🔴 rød, med kommentar og største risiko. Kun kommentar – signalet sendes uansett. Vurderingen lagres, og rapportene viser resultatet per farge. Bruker `ANTHROPIC_API_KEY` (finnes fra før). Slås av med `ai_kommentar.aktiv = false`. Workflowen henter nå alltid nyeste versjon av repoet og løser konflikter i tilstandsfilene selv.

V7.3: **advarsler uten AI** (`sjekk.py`). Varselet får ⚠️-linjer ved veldig tett eller ekstremt vid stop, spike (over 3 ATR på 8 t), svært urolig marked, rentemøte/KPI i USA innen 24 t og kvartalsrapport (datoer legges i `sjekk.rapport_datoer`). Toget-varsler viser også ℹ️ hva Thomas skrev (Risky, ingen SL osv.). Ingenting blokkeres; advarslene lagres så vi kan se om de treffer.

V7.2: ny modul **GØKKI** som papirtester tradene Gøkki skriver om i gruppa (stop 1 ATR, 72 t). Ingen handelsvarsler, resultatet kommer i dagsrapporten med fordeling med/mot trend. Telegram leses én gang per kjøring for både Thomas og Gøkki, med de samme tre TG-hemmelighetene.

V7.1: dagssperren på 1,5 % er fjernet (`arc2.dagstap_stopp_pst = 0`), og Toget-trend har fått innstillingen `kun_krypto` (standard av, altså kommer aksjevarsler også).

V7.0 bytter ut de gamle S/R-signalene med to nye moduler. De gamle er slått av (`gammel_arc.aktiv = false`), fordi de tapte penger i backtesten.

## 1. ARC 2.0 (vår egen strategi)
- BTC, SOL og SUI på 4-timers lys.
- **Supertrend(10, 3):** long bare når BTC er over EMA50 på døgn, short bare under. Volumet må være minst 1,5 x snittet. Stop = Supertrend-båndet. Lukkes når Supertrend snur.
- **RSI-pullback:** kjøp når RSI krysser opp over 40 i opptrend, selg når den krysser ned under 60 i nedtrend. Stop 2 ATR. Lukkes ved RSI over 70 / under 30, eller etter 5 døgn.
- Risiko 0,35 % av kontoen per handel, maks 3 åpne.
- Kontrollert mot backtesten: alle 136 handler fra okt. 2024 til i dag ble like, både inngang og utgang.

## 2. Toget-trend
- Leser signalene i Telegram-gruppa og tar bare dem som går med trenden (over/under EMA50 på døgn).
- Stop 1 x ATR(14) på 4 t, ingen fast mål, lukkes etter 72 timer. Risiko 0,25 % per handel, maks 3 åpne.
- Tilstanden lagres kryptert i `toget_state.enc`, så innholdet fra gruppa ikke havner åpent i repoet.

## Varslene
- **Inngang:** instrument, retning, ca. inngangspris, stop, størrelse, giring, margin og risiko i USD. Legg inn stoppen med en gang.
- **LUKK:** når strategien sier lukk, eller når tiden er ute. Lukk med markedsordre.
- **Stop:** når stoppen er tatt. Har du stop inne på børsen, er du allerede ute.
- **Dagsrapport kl. 23:** papirresultat for begge moduler og åpne posisjoner.
- Boten handler ikke selv. Den fører papirregnskap (`arc2_handler.csv`) så vi kan sammenligne med backtesten.

## Oppsett
1. Last opp `alerts.py`, `arc2.py`, `toget.py`, `config.json` og `requirements.txt` til roten av repoet, og `alerts.yml` til `.github/workflows/`.
2. **ARC 2.0 virker med en gang**, uten nye hemmeligheter.
3. **For Toget-trend:**
   1. Gå til https://my.telegram.org → «API development tools», lag en app og noter `api_id` og `api_hash`.
   2. På PC-en: `pip install telethon`, så `python lag_telegram_sesjon.py`. Logg inn med telefonnummer og kode.
   3. Legg inn tre nye hemmeligheter i GitHub (Settings → Secrets and variables → Actions): `TG_API_ID`, `TG_API_HASH` og `TG_SESSION` (den lange teksten skriptet skriver ut).
   4. `TG_SESSION` gir full tilgang til Telegram-kontoen din. Den skal bare ligge i GitHub Secrets, aldri i chat eller filer.
4. Kjør **Run workflow → arcstatus** for å få status på ntfy.

## Innstillinger (`config.json`)
- `arc2.risiko_pst`, `toget.risiko_pst`: risiko per handel i % av kontoen.
- `arc2.aktiv`, `toget.aktiv`: slå modulene av og på.
- `konto.storrelse_usd`: kontostørrelsen varslene regner størrelse ut fra.
- `gammel_arc.aktiv`: `true` slår på de gamle V6-signalene igjen.

---

# Trading-varsler v2.1 (daytrading, 24/7, med potensielle signaler)

## Slik fungerer det nå

- **Signal:** 15-minutters candles. **Nivåer og EMA50:** 1t. **Trendfilter:** 4t.
- Scriptet kjører hvert 5. minutt og leter etter to nivåer av oppsett:
  - **Sterke** (vanlige): **Pullback** i trendretning (pris tester EMA50 1t eller et nivå og lukker tilbake i trendretningen), og **Brudd** av et nivå, ikke mot 4t-trenden.
  - **Potensielle (RISKY)**: løsere oppsett, se egen seksjon under.
- **Koden** regner ut entry, stop, mål, posisjonsstørrelse (med giring), margin og dollarrisiko.
- **AI-en er portvakt:** den får oppsettet og svarer «ta» eller «hopp» med en kort begrunnelse. Den regner aldri penger og endrer ingen tall.
- Du får bare varsel når AI-en sier «ta». Sterke krever minst «middels» sikkerhet, potensielle godtas med «lav». Ingenting handles automatisk.
- **24/7 for alle instrumenter.** Aksjene (TSLA, NVDA, AMZN, SPCX) handles som perps på kryptobørs og analyseres døgnet rundt, også natt og helg. Prisene kommer fra Hyperliquid/Trade.xyz (`xyz:TSLA` osv.), samme perp-marked som SizeProp. Vil du likevel begrense aksjene til amerikansk børstid, sett `tid.begrens_aksjer_til_boerstid` til `true` i config.
- AI-en får vite om det er innenfor ordinær amerikansk børstid (kun for aksjer), og vurderer tynnere likviditet utenfor, men hopper ikke over bare på grunn av klokka.

---

## Potensiell long/short (RISKY)

Dette er oppsett som er løsere enn de sterke. De varsler tidligere eller går mot trenden, så de feiler oftere. Derfor:

| Type | Hva det er |
|---|---|
| `MOT_TREND` | Avvisning ved et sterkt nivå (minst 3 touch) **mot** 4t-trenden. Ved blandet 4t-trend gis avvisning begge veier |
| `BRUDD_MOT_TREND` | Brudd av et sterkt nivå **mot** 4t-trenden. Kan være et falskt brudd |
| `TIDLIG` | Pris nærmer seg en sone i trendretningen (innen 0,5 ATR), men har ikke vist noen bekreftelse ennå |

- **Halv risiko:** `risiko_faktor` 0,5 gir maks ca. $12,50 i stedet for $25, og dermed halve posisjonen.
- **Egen dagsgrense:** maks 4 potensielle per dag (`maks_per_dag`), uavhengig av de 6 sterke.
- Lavere R:R-krav (1,5), og AI-en er instruert til å være ekstra kritisk og peke på en konkret grunn for å si «ta».
- Sterke oppsett går alltid foran potensielle på samme instrument. Du får maks ett varsel per instrument om gangen.
- Varselet har tittel **POTENSIELL**, typen i parentes, risiko i prosent av vanlig, prioritet 3 (aldri høyeste) og et gult varselsymbol.
- De logges med `niva = potensiell`, og `evaluer` viser statistikken separat. Bruk den etter et par uker til å se om de lønner seg før du stoler på dem.
- Slå av helt med `potensielle.aktiv: false`, eller bare én type med `tidlig: false` / `mot_trend: false`.
- **Merk:** `TIDLIG` utløses oftest, siden pris ofte er nær EMA50 i en trend. Blir det for mange, senk `tidlig_avstand_atr` (f.eks. 0,3) eller `maks_per_dag`.

---

## Oppdater filene (3 stk)

1. **alerts.py og config.json:** Gå til repoet → **Add file → Upload files**, dra inn begge og trykk **Commit changes**. Filer med samme navn blir erstattet.
2. **alerts.yml:** Er den uendret fra forrige versjon trenger du ikke gjøre noe. Hvis du ikke har lastet opp v2 ennå: åpne `.github/workflows/alerts.yml` i repoet, trykk blyant-ikonet, slett alt innholdet, lim inn den nye filen og trykk **Commit changes**.
3. Hvis du har en gammel `signals.csv` i repoet, kan du slette den. Den brukes ikke lenger (nå heter loggen `signaler.csv`). En eksisterende `signaler.csv` oppgraderes automatisk med en `niva`-kolonne.
4. Test: **Actions → Trading-varsler → Run workflow → test**. Se at alle 7 instrumentene er `OK`, og at du får testvarsel.

---

## Kjør manuelt (Run workflow)

| Modus | Hva skjer |
|---|---|
| `vanlig` | Som den automatiske kjøringen |
| `test` | Sjekker data, ntfy og AI |
| `torr` | Viser oppsett (sterke og potensielle) og hvorfor noe ble avvist. Ingen AI, ingen varsel |
| `tving` | **Tvinger analyse + AI + varsel nå**, selv om det ikke finnes noe oppsett. Fyll inn `instrument` (f.eks. `TSLA`) for bare ett, ellers kjøres alle. Varselet merkes `[TEST]` og påvirker ikke cooldown eller loggen |
| `evaluer` | Måler hva som skjedde med tidligere signaler (se nederst) |

---

## Slik leser du varselet

```
LONG TSLA 2x
Entry 371.6
SL 369.5 (-0.58 %)
TP 381.1
R:R 3.7
Størrelse $2 500 (2x), margin $1 250
Risiko $15
Risikofaktor: Lav (kode) | Middels (AI)
AI: Gir mening – Trend og nivå stemmer.
```

De aller beste oppsettene får **GOD MULIGHET** i tittelen, høyeste prioritet (varselet bryter gjennom stillemodus hvis du har tillatt det i ntfy-appen) og en stjerne:

```
GOD MULIGHET – LONG TSLA 2x
...
Risikofaktor: Lav (kode) | Lav (AI)
AI: Gir veldig god mening – Ren pullback i trend mot sterkt nivå.
```

Potensielle signaler ser slik ut (tittelen sier hvilken type, og risikoen er halvert):

```
POTENSIELL LONG TSLA 2x (tidlig)
...
Risiko $11 (50 % av vanlig)
Risikofaktor: Høy (kode) | Høy (AI)
AI: Litt tvilsom, men kan gi mening – Tydelig avvisning, men går mot trenden.
```

- **SL / TP** er stop loss og take profit. **R:R** er etter avgifter.
- **Størrelse** er posisjonen med giring. **Margin** er det som bindes av kontoen din.
- **Risiko** er tapet i dollar hvis SL treffes.
- **Risikofaktor** (Lav / Middels / Høy) sier hvor risky selve oppsettet er. Du får to vurderinger side om side: **(kode)** og **(AI)**. AI-en vurderer selv ut fra candles, nivå og trend. Er de uenige, bør du se ekstra nøye på oppsettet. Kodens faktor regnes ut med poeng:
  - +1 for `tidlig` (ikke bekreftet), +2 for oppsett mot 4t-trenden
  - +1 hvis R:R er under 2,5
  - +1 ved høy volatilitet (ATR 1t over 1,5 % av pris)
  - +1 hvis AI-en var usikker (lav), -1 hvis AI-en var trygg (høy)
  - Poeng 0 eller lavere = Lav, 1 = Middels, 2 eller mer = Høy.
  - Dette er ikke det samme som dollarrisikoen. Høy risikofaktor betyr at oppsettet er mer sannsynlig å feile, ikke at du taper mer.
  - `evaluer` viser treffprosent per risikofaktor, så du kan se om Lav faktisk gjør det bedre enn Høy.
- **AI-linjen** nederst er AI-ens mening i klartekst, med én kort begrunnelse: «Gir veldig god mening» (høy sikkerhet), «Gir mening» (middels), «Litt tvilsom, men kan gi mening» (lav) eller «Ikke en god trade». Sikkerhet og risikofaktor er to ulike ting: AI-en kan være sikker på at et oppsett er risky.
- **GOD MULIGHET** får bare sterke oppsett (aldri potensielle) der AI-en sier ta med **høy** sikkerhet, kodens risikofaktor er **Lav** og AI-en ikke vurderer risikoen som Høy. Det skal være sjeldent. Får du for få, senk `god_mulighet.min_sikkerhet` til `middels`. Slå av med `god_mulighet.aktiv: false`. `evaluer` viser statistikk for GOD MULIGHET separat, så du ser om merket faktisk betyr noe. Står det «utilgjengelig» var AI-en nede, og da må du vurdere selv. Vil du ha varselet uten AI-linjen, sett `varsel.vis_ai_begrunnelse` til `false`. Alt AI-en sier, også når den sier hopp, ligger i `signaler.csv`.
- Du får bare varsel når AI-en har sagt «ta».
- Med `varsel.modus = "alle"` sendes også oppsett AI-en sa «hopp» til, med «– ikke anbefalt» i tittelen og lav prioritet.
- Prisene er fra Hyperliquid og kan avvike litt fra SizeProp-terminalen. Sjekk nivåene mot det du ser der.

## Regnestykket (så du kan etterprøve)

1. Risikobudsjett = konto × `risiko_per_trade_pst` (5000 × 0,5 % = **$25**).
2. Posisjon for budsjettet = $25 / stop-avstand i prosent.
3. Tak = konto × 25 % × giring (2x: **$2 500**, 5x: **$6 250**). Posisjonen er den minste av de to.
4. Margin = posisjon / giring. Tap ved stop = posisjon × stop-avstand.
5. Avgifter trekkes fra når R:R beregnes (`avgift_rundtur_pst`).

`maks_posisjon_er` kan settes til `"notional"` hvis 25 % skal gjelde selve posisjonsstørrelsen i stedet for margin. Da blir taket $1 250 uansett giring.

## Viktig om risiko

- Med 0,5 % per trade tar 6 tap på rad deg til maks drawdown (3 % = $150), og 4 tap tar dagsgrensen (2 % = $100).
- 8 % mål ($400) tilsvarer ca. 16 R ved 0,5 % risiko. Det krever mange gode handler, ikke noen få store.
- **Scriptet vet ikke hva du faktisk har tatt i dag.** Hold selv oversikt over dagens tap. Varselet viser hvor stor del av dagsgrensen hvert signal bruker.
- Sjekk om SizeProps drawdown er fast eller flytende, og om åpne posisjoner teller med.
- Avgifter og spread kan spise mye når stop er tett. `avgift_rundtur_pst` (0,09 %) er et anslag. Sjekk det mot SizeProps faktiske kostnader.

---

## Innstillinger i `config.json`

- **konto:** størrelse, 25 %-regelen, risiko per trade, dagstap, drawdown, avgifter og minste posisjon.
- **instrumenter:** `giring` per instrument og `type` (`aksje` eller `krypto`). Legg til flere ved å kopiere en linje.
- **tid:** `begrens_aksjer_til_boerstid` (standard `false` = 24/7). Vinduet (`aksje_fra`/`aksje_til`) brukes bare hvis den settes til `true`, og som info til AI-en.
- **potensielle:** `aktiv`, `mot_trend`, `tidlig`, `tidlig_avstand_atr` (0,5), `min_touches_mot_trend` (3), `risiko_faktor` (0,5), `min_rr` (1,5), `maks_per_dag` (4) og `min_sikkerhet` (`lav`).
- **analyse:** de viktigste er `min_rr` (minste R:R, standard 2), `cooldown_minutter` (hvor lenge samme oppsett dempes, 90), `maks_signaler_per_dag` (6, motvirker overtrading) og `sone_toleranse_atr` (hvor nær sonen prisen må være).
- **ai:** `modell` (`claude-haiku-5-5` billigst, `claude-sonnet-5-5` grundigere), `min_sikkerhet`, og `aktiv: false` for å få oppsettene uten AI.
- **varsel.modus:** `"kun_signal"` (bare når AI sier ta) eller `"alle"` (også «hopp», med lav prioritet).

## Måle om det virker: `evaluer`

Alle oppsett som passerer kodens filtre, også de AI-en sier «hopp» til, lagres i `signaler.csv`. Kjør **Run workflow → evaluer**. Scriptet sjekker mot 15-minuttersdata om stop eller mål ble truffet først (maks 24 timer, begge i samme candle regnes som stop, avgifter trukket fra) og skriver `resultater.csv`. Loggen viser treffprosent og snitt-R for «alle», per nivå (sterk/potensiell), «AI = ta», «AI = hopp» og per instrument. Da ser du om AI-vetoet faktisk hjelper, før du stoler på det.

---

## Begrensninger

- **GitHub-tidsplanen er «best effort».** Kjøringer kan bli forsinket eller hoppet over. Oppsett leses fra siste ferdige 15-minutterscandle, så korte forsinkelser går bra, men uteblir kjøringene i mer enn ca. 15 minutter kan du gå glipp av et oppsett. Vil du ha sikker timing, flytter vi scriptet til en liten VPS.
- **Repoet er offentlig:** `config.json`, `signaler.csv` og `resultater.csv` kan leses av alle. API-nøkkel og ntfy-tema ligger trygt i Secrets. Ikke legg noe privat i konfigurasjonen. Ikke gjør repoet privat uten å senke frekvensen: hvert 5. minutt bruker mer enn de 2000 gratis minuttene i privat repo.
- GitHub kan pause planlagte kjøringer i offentlige repoer uten aktivitet over lang tid. Se innom Actions-fanen av og til.
- Scriptet kjenner ikke til regnskapsrapporter, nyheter eller SizeProps regler om nyheter og helg. Det må du holde selv.
- AI-en er en second opinion, ikke en fasit. Dette er teknisk oppsett, ikke finansiell rådgivning.
