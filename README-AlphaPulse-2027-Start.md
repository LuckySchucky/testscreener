# AlphaPulse 2027-Start-Paket

## Zweck

Dieses Paket ist das eine kombinierte AlphaPulse-Update für den Start 2027. Es ersetzt die unten genannten Dateien vollständig und ergänzt eine neue, testbare Entscheidungslogik. Es ist Paper-/Beobachtungslogik: **kein bewiesener Edge und kein Anlagerat**.

## Basis und Versionslinie

- **Phase-2-Basis (verbindlich, vom Nutzer bestätigt):** aktueller lokaler HEAD `efaf875f4628143f826ca8a7774f7d404d980a28` (`main`, Datenstand `data.json` vom 2026-12-30 07:49 UTC, 1.205 Aktien). Auf diesem Stand wurde Phase 2 gebaut.
- **Offene Differenz zur früheren Angabe:** Eine ältere Fassung dieser README nannte als Basis `387c064f433fdd9f9e5a9108775601a04b25f886` vom 2026-12-29, `Update screener data` (darin BulleXpert-Paket vom 2026-12-21 plus Workflow-/Extra-Ticker-Fixes vom 2026-12-22). Ob `387c064…` ein Vorfahre von `efaf875…` ist, ließ sich in der Sandbox ohne Git-CLI nicht aus der Commit-Kette beweisen; die Differenz wird hier offen dokumentiert statt still überschrieben. Maßgeblich für dieses Paket ist `efaf875…`.
- Ältere AlphaPulse-Zips vom 2026-12-19/21 dürfen **nicht** über dieses Paket gelegt werden.
- `data.json` wird nicht mitgeliefert und nicht überschrieben. Bestehende Felder bleiben erhalten; neue Felder sind additiv (siehe Phase-2-Felder unten).
- Veraltete Workflow-Kopien im Repo-Root (`update.yml`, `news.yml`, `check.yml`) wurden in Phase 2 nach `_archive/` verschoben (mit `_archive/README.md`). Ausgeführt werden nur `.github/workflows/*.yml`. Die archivierten Dateien nicht wieder hochladen.

## Phase 2 (P0 komplett) – was sich gegenüber dem Stand oben ändert

- **RHM-nahe Zone:** Führende Hürde nur noch aus enger Struktur (max. `ZONE_MAX_WIDTH_ATR = 1,5`). Neue Konstanten `HURDLE_JUST_BROKEN_MAX_ATR = 1,0`, `PIVOT_CLUSTER_TOL_ATR = 0,35`, `PIVOT_CLUSTER_TOL_PCT = 1,0` in `decision_engine.py`. Quellen-Priorität Struktur (0) vor Hochs (1) vor Gap (2) vor EMA-Cluster (3); frisch gebrochene Struktur (≤ 1 ATR über der Zone) bleibt Bestätigungs-Hürde. Neue Felder: `nearBreakoutZone.sourceRank`, `nearBreakoutZone.hurdleWidthAtr`, `hurdleWidthAtr`, `hurdleSourceRank`. Breite Zonen bleiben in `srZonesEnriched` sichtbar, führen aber keine Entscheidung mehr.
- **Tote Zustände:** `Failed-Reclaim-Short` wird jetzt in `score_stock` erzeugt (Konstante `FAILED_RECLAIM_LOOKBACK_BARS = 10` in `universe_and_market.py`, Squeeze-/Earnings-Ausschlüsse wie bei Shorts) und auf `setupState = failed_reclaim_short` abgebildet. Box/Flagge ist vor einer Hürde ohne erkannte Basis erreichbar, bestätigter Wochenboden ist eigener Zustand, Retest-Watch auch aus `retestState = wartend` / Rollentausch.
- **Score-Herkunft im Frontend:** Tabelle und Detailkarte zeigen Rohwert → kalibrierter Wert, `Cap 49` bei kurzer Historie, `fehlt → neutral` bei fehlenden Fundamentaldaten und den CRV-Deckel. Kein neues Datenfeld nötig (liest `tech_score_raw`, `funda_score_raw`, `techScoreCappedShortHistory`, `fundaScoreNeutralMissing`, `rrCapped`, `crvTarget1Raw`). CSV um Roh-/Cap-Spalten erweitert.
- **Anomalie-Cap:** Liste zeigt `ANOMALY_TOP_N = 12`, Alerts sind eine benannte Teilmenge `ANOMALY_ALERT_MAX = 8` (Kategorie-Cap ebenfalls 8). Kein Widerspruch mehr zwischen Liste und Alert-Auswahl.
- **Coverage-Diagnose je Ticker:** `coverageDiagnostics.perTicker` (additiv) mit `status`, `reason`, `alerted`, `alertReason`, `setupState`, `historyBars`, `lastBarDate`, `fundamentalAvailable`, `missingFundamentals`. Gründe u. a. „nicht im Universum“, „durch Kandidaten-Cap aussortiert“, „keine oder zu kurze Kurshistorie“, „nicht bewertet“, „veraltete Daten“, „Setup-Blocker: …“. Aggregierte Zähler bleiben unverändert erhalten.
- **Struktur-Ziel über Analysten-Hoch:** `targetLadder[].aboveAnalystHigh` (additiv, bool). Struktur-Ziele über dem Analysten-Hoch sind erlaubt, aber gekennzeichnet – in der Box als Warnung und im Frontend als „(Struktur über Analysten-Hoch)“.
- Neue Regressionstests in `tests/test_alphapulse_2027.py` (`P0RegressionTests`, 10 Tests): RHM breit/frisch gebrochen, Failed-Reclaim, Box, Boden, Retest-Watch, Anomalie-Caps, Coverage-Gründe, Analysten-Hoch-Flag, Frontend-Vertrag.

### Nicht in Phase 2 behauptet

- In der Sandbox standen weder Python noch Node noch Git zur Verfügung. Es wurde **kein** Testlauf, kein `py_compile`, kein `node --check` und kein Backend-Live-Lauf ausgeführt und keine Telegram-Nachricht gesendet. Bitte lokal bzw. über `.github/workflows/check.yml` prüfen: `python -m unittest discover -s tests -v`, `python -m compileall -q .`, JS-Syntax über den Check-Workflow.
- Erwartete Live-Marker nach dem nächsten Lauf: RHM.DE ohne Gap-Hürde 900–1003 als führende Hürde (enge Struktur oder frisch gebrochene Zone), erste `failed_reclaim_short`-Zustände, `box_ausbruch_watch > 0`, `coverageDiagnostics.perTicker` gefüllt, `aboveAnalystHigh`-Flags in der Ziel-Leiter.

## Enthaltene Dateien

Alle Dateien liegen im Zip in Repo-relativen Pfaden:

- `.github/workflows/check.yml`
- `.github/workflows/update.yml`
- `_archive/README.md`, `_archive/update.yml`, `_archive/news.yml`, `_archive/check.yml` (nur Archiv, nicht hochladen/ausführen)
- `app.js`
- `channel_news.py`
- `decision_engine.py` (neu)
- `extra_tickers.txt`
- `extras.js`
- `index.html`
- `modal.js`
- `scoring_and_backtest.py`
- `send_telegram.py`
- `slim.css`
- `slim.html`
- `styles.css`
- `tests/test_alphapulse_2027.py` (neu)
- `themes.json`
- `universe_and_market.py`
- `update_screener.py`
- `README-AlphaPulse-2027-Start.md` (diese Datei)

## Was sich ändert

- Neue Entscheidungsbox je Aktie: Entscheidung, Setup-Zustand, Bestätigung, Einstieg/Trigger, Umwandlungsbedingung, Invalidierung, Stopp in ATR/%, Struktur-Ziel-Leiter, CRV Ziel 1/2, Risiko, Katalysator, Themen, Regime, Datenstand/Qualität, Blocker und Warnungen.
- Setup-Zustände u. a. Basis/Aufbau, Vor Hürde, Ausbruch unbestätigt/bestätigt, Retest/Pullback-Watch, Pullback aktiv, Rückeroberung, Extended, Fehlausbruch, Bodenbildung, Box/Flagge, Short und Failed-Reclaim-Short.
- Nahe Hürden aus Pivot-Hochs, SR-/Innenzonen, Gap-Zonen, Wochenzonen, 52W-/Mehrjahreshochs und EMA-Clustern. EMA-Cluster sind Konfluenz, kein Ersatz für Struktur.
- Analystenziele sind nur Kontext und werden nicht als Struktur-Ziel 1 verkauft.
- ANT ist als Anthropic, PBC korrigiert und als eigener Call sichtbar; kurze Historie wird ehrlich markiert.
- Coverage ergänzt: `SIVE.ST`, `SKHY`, `AREC`, `PRY.MI`, `TKR`, `SHA0.DE`, `KGS`; `R3NK.DE` bleibt korrekt.
- Allgemeine Themenkörbe und Themen-Radar mit Breite, Ø5T, Leadern und Extended-Werten; Signals-Gruppenmeldungen werden als temporäres Thema geparst.
- Katalysator-Klassifikation: harte Ereignisse, weiche Kontextmeldungen und Meinung/Aggregator/Social werden getrennt. Meinung erzeugt keinen Score-Boost.
- Regime-Marken für S&P 500, Nasdaq 100 und DAX mit Pivot, Wochenzone, Hürde, Support, Ziel-/Support-Leiter, Invalidierung, Rundmarke und EMA-Zustand. Anzeige/Backtest-Bedingung, kein hartes Gate.
- Täglicher, kostenloser GEX-Proxy für SPY/QQQ aus Optionsdaten, ausdrücklich nur Beobachtung und kein Intraday-GEX/PIN/HVL.
- Funnel-Fixes: Anomalie-`ret2`, Spike-Volumen ab 1,8×, Anomalie-Top-12, Aufbau-`ret10` blockiert nur „Aufgeladen“.
- Kurze Historie: Tech-Score-Anzeige bleibt nach Kalibrierung bei maximal 49 gedeckelt. Fehlende Fundamentaldaten werden neutral markiert statt als schlechte Firma gewertet.
- Alerts mit Kategorie-Caps. Telegram führt mit der Entscheidungsbox; Watch/Extended wird nicht als Kaufsignal dargestellt.
- Frontend: Entscheidungs-/Setup-/Themen-Badges, Setup-Zustand-Filter, „Entscheidung aktiv“, Markt-/Themen-/Coverage-/GEX-Leiste, Entscheidungsbox im Detail vor Scores, erweiterte CSV.
- Journal: Entscheidungsbox laden, Setup/Entscheidung/Bestätigung/Trigger/Invalidierung/Ziel 2/CRV/Katalysator/Thema/Regime/Datenqualität/Fill/Spread/Slippage sowie MAE/MFE/Fehlerklasse beim Schließen; CSV-Export erweitert, alte Einträge bleiben lesbar.
- Backtest: Setup-/Regime-/Themen-/Katalysator-/Alertiert-Aufschlüsselungen, Walk-Forward Train/Test, Median/getrimmter Mittelwert, MAE/MFE und Ziel-vor-Stopp, Mindestfallzahl und Grenzen werden ausgewiesen.
- Workflows: Code-Check kompiliert alle Python-Module, prüft alle JS-Dateien und Inline-Skripte, validiert JSON und führt die Regressionstests aus. Update-Validierung prüft Legacy-Felder und Entscheidungsfeld-Abdeckung.

## Installation

1. Aktuellen Stand sichern: in GitHub einen Commit als Rückfallpunkt merken oder das Repo als Zip herunterladen.
2. Dieses Paket entpacken.
3. **Alle** Dateien unter Beibehaltung der Ordnerstruktur ins Repo kopieren/hochladen, insbesondere `.github/workflows/`, `tests/` und `decision_engine.py`.
4. Änderungen selbst committen und pushen.
5. In GitHub Actions zuerst **Code Check** abwarten.
6. Danach **Update Screener Data** einmal manuell per `workflow_dispatch` starten.
7. Erst nach erfolgreichem Lauf die Live-Prüfung unten machen. Bis dahin zeigt die Website weiter den alten Datenstand; die neue Oberfläche meldet dann ehrlich, dass die Entscheidungsbox für diesen Datenstand noch fehlt.

## Live-Prüfung nach dem ersten Lauf

- `data.json`: `updated_at` neu, `warnings` plausibel, `decisionSchemaVersion` vorhanden.
- `coverageDiagnostics.extraTickers`: `ANT`, `SIVE.ST`, `SKHY`, `AREC`, `PRY.MI`, `TKR`, `SHA0.DE`, `KGS` vorhanden oder mit klarer Fehlermeldung.
- ANT: Name Anthropic, PBC; Setup/Entscheidung sichtbar; kurze Historie markiert; kein erfundenes Struktur-Ziel.
- Mindestens 95 % der Aktien haben `setupState`, `decisionBox` und `targetLadder` (Workflow prüft das).
- `themeRadar` enthält die erweiterten Themen; `regime_lights` enthält `US`, `NASDAQ`, `DE`.
- `gexProxy` ist entweder verfügbar oder ehrlich als nicht verfügbar markiert.
- `alerts.json`: höchstens 30 Alerts, keine Kategorie über ihrem Cap.
- Website Desktop und Handy: Markt-/Themen-Leiste, Setup-Filter, Entscheidungs-Badges und Detail-Entscheidungsbox öffnen ohne Konsolenfehler.
- Telegram: erste Meldungen führen mit Entscheidungsbox; Watch/Extended ist nicht als Long-Setup formuliert.

## Rollback

- Am einfachsten: den Installations-Commit in GitHub reverten.
- Alternativ die gesicherten alten Dateien wieder hochladen.
- Wenn `decision_engine.py` entfernt wird, müssen auch die Importe in `update_screener.py`, `channel_news.py` und `scoring_and_backtest.py` auf den alten Stand zurück. Nur die Datei zu löschen reicht nicht.
- Neue `data.json`-Felder sind additiv; die alte Oberfläche ignoriert sie.

## Ausgeführte Tests und Dry-Runs

- 24 Regressionstests mit `python -m unittest discover -s tests -v`: **OK**.
  - U. a. ANT, Singulus/ALKS Extended, BB-Doppeltop/Earnings, HPE/SPCX/NVDA nahe Hürden, synthetische RHM-819–824-Zone, TKR-EMA-Cluster, PRY-Wochenboden, AFX-Analystenziel, YSN-Pullback, TSCO-Plan, Katalysator hart/Meinung/Dilution/Relevanz, Rare-Earth-Gruppenmeldung, Themen-Radar, Regime, GEX-Proxy, Funnel, Score-Caps, Backtest, Alert-Caps, Telegram-Entscheidung und Schema-Erhalt.
- `python -m compileall -q .`: **OK**.
- `node --check` für alle JS-Dateien und Inline-Skripte in `index.html`/`slim.html`: **OK**.
- JSON-Validierung für `data.json`, `manifest.json`, `themes.json`, `backtest.json`: **OK**.
- Dry-Run gegen die vorhandene `data.json` vom 2026-12-29 mit 1.192 Aktien:
  - 85 actionable Entscheidungsboxen, 54 Extended, 417 Trigger-Watch.
  - 30 Alerts, Kategorie-Caps eingehalten.
  - ANT Vor Hürde/Trigger abwarten, Singulus und ALKS Extended, BB mit Earnings-Blocker, HPE/SPCX/NVDA nahe Hürden erkannt, YSN/TSCO als Long-Setup im gespeicherten Snapshot.
  - Im alten Snapshot fehlten noch `SIVE.ST`, `AREC`, `PRY.MI`, `TKR`, `SHA0.DE`, `KGS`; das ist vor dem ersten neuen Lauf erwartbar.
- Telegram-Dry-Run gegen den angereicherten Snapshot: 195 Kandidaten, durch Caps 4 Meldungen ausgewählt (2 Entscheidung, 2 generisch). **Keine echte Telegram-Nachricht gesendet.**
- Kanal-News-Dry-Run mit gespeicherter synthetischer Signals-Meldung: Rare-Earth-Gruppe erkannt, Breite 100 %, Leader CRML. Im alten Snapshot waren 5 der 6 Werte vorhanden; AREC fehlte noch.
- Frontend lokal mit angereichertem Snapshot gerendert: `index.html` und `slim.html`, Desktop 1440×1000 und Handy 390×844, keine Konsolenfehler, ANT-Entscheidungsbox im Detail geöffnet, keine horizontale Seitenüberbreite.

## Nicht ausgeführt / Grenzen

- Kein Live-Lauf von `update_screener.py`, kein GitHub-Actions-Lauf, kein Live-Yahoo-Abruf und kein echter Telegram-Versand wurden ausgeführt.
- Ob Yahoo alle neuen Coverage-Ticker live liefert, entscheidet erst der erste echte Lauf; `coverageDiagnostics` zeigt Fehlende ausdrücklich.
- GEX wurde nur synthetisch und deaktiviert im Dry-Run geprüft, nicht live gegen die Options-Kette. Der Proxy ist eine tägliche Näherung aus kostenloser Options-Kette und ersetzt kein bezahltes Intraday-GEX/PIN/HVL. Mit `ALPHAPULSE_GEX=0` kann er abgeschaltet werden.
- Wochen-/Monatsmarken nutzen 5 bzw. 21 Handelstage als Näherung.
- Ein separater FDA-/Politik-/Konferenz-Kalender aus kostenloser, verlässlicher Quelle ist nicht gebaut. Earnings-Blocker, SEC-/News-Katalysatoren und Klassifikation sind enthalten; ein eigener Ereigniskalender bleibt ein späterer Schritt.
- Backtest-Grenzen bleiben: Survivorship Bias durch heutige Indexlisten, Alert-Cap-Auswahlbias, Bid/Ask/Spread/Slippage/Halt/Borrow nicht vollständig gemessen. Zellen unter 30 Fällen sind nur Beobachtung.
- Nach Installation erst Paper-Journal-Daten sammeln: Ziel 30–50 ausgewertete Papier-Setups, bevor aus den neuen Zuständen ein Edge behauptet wird.
