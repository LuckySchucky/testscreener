# AlphaPulse P1-Paket 2027-01-02

Basis: LuckySchucky/testscreener main, Commit 266a14e.
P0 bleibt die Grundlage. Dieses Paket ändert nur die P1-Punkte.
data.json wurde nicht überschrieben. Bestehende Felder bleiben.
Neue Felder kommen erst beim nächsten Screener-Lauf in die gespeicherte Datei.

Kein Push auf main. Kein Live-Telegram.

## Eingebaut

1. Formatter-Wahrheit
   - Eine Aktion: Handeln, Warten, Kein Trade. Ohne decisionBox: Legacy, kein Plan.
   - `trade_action()` in decision_engine.py ist die Quelle für Telegram und alerts.
   - app.js und modal.js rechnen dieselbe Regel lokal nach.
   - Erste Zeile der Telegram-Signale und der neu gebauten Alerts ist die Aktion.
   - Grün nur bei actionable und Kurs in der Zone oder höchstens 0,25 ATR darüber.
     Konstante: ACTION_GREEN_MAX_ATR_ABOVE_ZONE = 0.25.
   - Modal-Tranchen und Long-Risiko lesen entryZoneLow, entryZoneHigh und stop aus der Box.
   - Fehlt die Box, zeigt das Modal Legacy, kein Plan.

2. Surge-Datenqualität
   - dataQuality wird als Zahl gelesen.
   - Plan nur ab SURGE_PLAN_MIN_DATA_QUALITY = 80, mit frischem lastBarDate
     über SURGE_PLAN_MAX_DATA_AGE_DAYS = 5.
   - Wert 40 bekommt keinen Plan.

3. Long-Stop
   - Für Long gilt stop < invalidation <= entry_low.
   - stop = min(swingStructStop, entry_low - Puffer), Puffer ist die bestehende
     Konstante STOP_STRUCTURE_BUFFER_ATR = 0.30.
   - Long-Box ohne Zone, im gespeicherten Stand JLHL, bekommt Strukturwerte
     aus swingStructStop, damit die Ungleichung prüfbar bleibt. Die Aktion bleibt Kein Trade.

4. Bestätigter Ausbruch
   - Einstieg: Hürdenoberkante bis Oberkante plus BREAKOUT_RETEST_ATR = 0.5.
   - Kurs darüber: warten, nicht zum Marktpreis.

5. Unvollständige Tageskerze
   - Laufende Kerze wird markiert, solange der Heimatmarkt offen ist.
   - Bestätigung nutzt die letzte fertige Kerze.
   - Volumen der laufenden Kerze wird zeitanteilig hochgerechnet.
     Untergrenze: VOLUME_SESSION_MIN_PROGRESS = 0.05.

6. Setup-Erkennung
   - Pullback auch bei rating halten in intaktem Trend.
     Grenze: PULLBACK_HALTEN_MAX_DIST_PCT = 8.0 in decision_engine.py,
     PULLBACK_HALTEN_MIN_DIST_ZONE_PCT in universe_and_market.py.
   - Mehrfach berührter Widerstand schlägt ein knapp überschrittenes Pivot-Hoch,
     wenn der Bruch höchstens BARELY_BROKEN_PIVOT_MAX_ATR = 0.5 ATR beträgt
     und die Zone mindestens MULTI_TOUCH_RESISTANCE_MIN_TOUCHES = 2 Berührungen hat.
   - Wochen aus Kalenderwochen W-FRI. weeklyBasis wird gesetzt.

7. Währungen
   - Unbekannte Währung: Faktor null, Stückzahl nicht berechenbar.
   - SHARE_CURRENCIES = EUR, USD, HKD, KRW, SEK.
   - update_screener.py lädt EURKRW=X und EURSEK=X und schreibt eur_krw, eur_sek, fxRates
     mit Datum und Alter.
   - Fehlt ein Kurs, gibt es eine Warnung. Vorheriger Kurs nur mit Warnung.
   - FX_MAX_AGE_CALENDAR_DAYS = 5.
   - app.js warnt, wenn EUR/USD, EUR/KRW oder EUR/SEK fehlt oder EUR/USD kein Datum hat.

8. Börsenkalender
   - US Good Friday 2027 ist 2027-03-26. 2027-04-02 ist kein US-Feiertag.
   - 2027-07-05 ist US-Feiertag.
   - Eigene Schließtage für KR, AU und HK in 2026 und 2027.
   - .KS/.KQ, .AX und .HK fallen nicht mehr still auf den US-Kalender.
   - Unbekannter Markt: calendarFallback wahr, Markt gilt nicht als offen.

## Bewusst nicht eingebaut

- data.json, alerts.json und telegram_sent.json wurden nicht neu geschrieben.
- update_screener.py wurde nicht gegen Yahoo ausgeführt. KRW- und SEK-Kurse sind
  im gespeicherten data.json deshalb noch nicht vorhanden.
- GitHub Actions wurden nicht gestartet.
- extras.js blieb unverändert. Der Trade-Planer dort liest bereits decisionBox.
- Short-Tranchen im Modal bleiben bei den bisherigen Short-Zonen.
- Die Kaufzonen-Karten im Modal bleiben Beobachtung. Stopp und Tranchen des Long-Plans
  kommen aus der Entscheidungsbox.
- Halbtage und frühe Schlüsse der Börsen bleiben Handelstage, keine vollen Feiertage.
- Märkte ohne eigenen Kalender, etwa .T, .TO und .V, werden als UNKNOWN markiert.
  Für sie wurde kein neuer Feiertagskalender gebaut.

## Bekannte Grenzen

- Gespeichertes data.json, Stand 2027-01-01 22:24 UTC, 1185 Aktien:
  eur_usd 1.0544, kein eur_krw, kein eur_sek, kein fxRates.
  Währungen: USD 949, EUR 233, KRW 2, SEK 1.
  Die Oberfläche warnt auf diesem Stand, weil KRW und SEK fehlen und EUR/USD kein Datum hat.
- Nachrechnung der gespeicherten Aktien ohne OHLC-Reihe und ohne Schreiben von data.json:
  Warten 1164, Kein Trade 21, Handeln 0.
  Long-Boxen 1134, Stop-Verletzungen 0.
- Dieselbe Nachrechnung für AMZN, Kurs 270.02 aus dem gespeicherten Stand:
  vor_huerde, Warten, Hürde Wochenzone 273.68–275.82, Einstieg 275.82,
  Stopp 266.13, Invalidierung 273.68, actionable false.
  weeklyBasis blieb leer, weil die Nachrechnung keine Kursreihe hatte.
- build_alerts auf den gespeicherten Boxen: 27 Alerts, alle mit Aktionspräfix.
- TELEGRAM_DRY_RUN=1: 104 Signale, Push-Plan Sofort 0/3, Abend 0, Ideen 0,
  0 Meldungen gesendet. Alle 104 Signale beginnen mit der Aktion.
  Der Dry-Run schreibt telegram_sent.json neu, Inhalt unverändert, Formatierung anders.
  Die Datei wurde danach wiederhergestellt.
- Der bestehende Bodenbildungs-Test akzeptiert jetzt auch vor_huerde,
  weil W-FRI die Wochenbestätigung gegenüber den alten 5-Kerzen-Blöcken verschiebt.
- Die Kalenderlisten sind die festen Listen im Code, kein Live-Abruf der Börsen.

## Urteil hochladen

Ja für die sieben Codedateien plus diese README, nach dem nächsten eigenen Check.
Nein als sofortiger Ersatz des Live-Datenstands: data.json und alerts.json
enthalten die neuen Felder erst nach dem nächsten Screener-Lauf.
Nicht auf main pushen, bevor dieser Lauf und der Dry-Run lokal wiederholt sind.
