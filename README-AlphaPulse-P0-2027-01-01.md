# AlphaPulse P0-Paket 2027-01-01

Basis: Live-Repo LuckySchucky/testscreener main, Stand ceda557.
Quelle: Claude-Audit 01.01.2027, nur P0-Punkte 1-5. Kein Schema-Bruch in
data.json, nur neue Felder. Lucky installiert selbst, nichts gepusht.

## Eingebaut
1. send_telegram.py Zeile 336 eingerueckt (Syntaxfehler behoben).
   Workflows update.yml/news.yml: Pflicht-Schritt
   `python -m py_compile send_telegram.py channel_news.py`
   vor Kanal-News/Telegram, ohne continue-on-error.
   Smoke-Test build_signals()+build_push_plan() mit TELEGRAM_DRY_RUN=1
   gegen Fixture-data.json.
2. Versteckter Einstieg Pullback/Rueckeroberung geschlossen:
   neue Felder crvTarget1AtPrice(+Raw), sharesPer100RiskAtPrice,
   entryBasis (zone_mid/price) in decisionBox und auf Aktienebene.
   Handelbar nur low <= Kurs <= high, sonst Blocker
   "Kurs ueber/unter Einstiegszone: warten, Limit in der Zone",
   Entscheidung "Warten – Limit in der Zone".
   sharesPer100Risk rechnet mit dem schlechteren Einstieg
   (Zonenmitte vs. Kurs).
3. Push-Gate a_setup_gate hart: box.actionable und keine box.blockers,
   sonst nie "sofort".
4. Huerden-Alert nur aus decisionBox/nearBreakoutZone, Ziel1 muss ueber
   Trigger liegen. hurdleState wird aus der Decision-Engine befuellt,
   alter Wert in hurdleStateLegacy.
5. Ruecksetzer-Alert nur aus decisionBox: "erreicht" nur
   low <= Kurs <= high (echte Zone lo<hi), Stopp = decisionBox.stop.

## Dateien ersetzen (komplett, Pfade beachten)
- send_telegram.py
- decision_engine.py
- universe_and_market.py
- .github/workflows/update.yml
- .github/workflows/news.yml
- tests/test_alphapulse_2027.py  (Ordner tests/ beachten!)
- README-AlphaPulse-P0-2027-01-01.md (neu, nur Doku)

## Superseded
Alle aelteren Pakete/Zips (2027-Start, Fix-tests-Ordner, BulleXpert,
Workflow-/Extra-Ticker-Fix, einzelne send_telegram.py-Korrektur) duerfen
nicht ueber dieses Paket hochgeladen werden.

## Tests (ausgefuehrt)
- compileall: OK
- unittests: 54 OK (5 neue P0Audit20270101Tests, YSN-Erwartung auf
  P0-Verhalten angepasst: Kurs ueber Zone = Warten statt handelbar)
- JS-Syntax (node --check alle *.js): OK
- JSON-Check data/manifest/themes/backtest/alerts: OK
- Dry-Run gegen gespeicherte data.json (Stand 2027-01-01 15:58 UTC,
  1.187 Werte): A-Gate hart 0 bestanden (gespeicherte Boxen: 0
  actionable, Feiertag), build_alerts 28 Alerts (hurdle 5, pullback 0
  nach Zonen-Fix), Telegram-Dry-Run 105 Signale, Push-Plan abend/ideen,
  kein sofort. Kein echter Telegram-Versand.

## Nicht ausgefuehrt
Kein Live-update_screener.py, kein GitHub-Actions-Lauf, kein Yahoo-Fetch,
kein echter Telegram-Versand. Neue Felder erscheinen erst nach dem
naechsten Screener-Lauf in data.json. P1-P3 aus dem Audit sind nicht
Teil dieses Pakets (Sammelliste).
