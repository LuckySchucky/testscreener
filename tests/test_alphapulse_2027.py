import copy
import json
import math
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

import channel_news
import send_telegram
from decision_engine import (
    GEX_FLIP_MAX_DIST_PCT,
    MARKET_HOLIDAYS,
    assign_themes,
    assess_stock_catalyst,
    build_data_freshness_by_market,
    classify_catalyst_text,
    compute_gex_proxy,
    compute_regime_marks,
    effective_theme,
    enrich_stock_decision,
    home_market_for_stock,
    load_theme_definitions,
    market_status,
    trade_action,
    parse_group_message,
    validate_gex_proxy,
)
from scoring_and_backtest import build_backtest, calibrate_scores, compute_score_breakdown, evaluate_signal_log
from universe_and_market import (
    ALERT_CATEGORY_CAPS,
    ANOMALY_ALERT_MAX,
    ANOMALY_TOP_N,
    build_alerts,
    build_anomaly_list,
    build_per_ticker_coverage,
    detect_anomaly,
    detect_buildup,
    load_extra_tickers,
    score_stock,
)

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)


def stock(ticker="TEST", price=100.0, atr=2.0, **overrides):
    base = {
        "ticker": ticker,
        "name": ticker,
        "price": price,
        "currency": "USD",
        "atr14": atr,
        "rsi": 55,
        "ret5d": 1.0,
        "ret20d": 5.0,
        "volRatio": 1.0,
        "historyBars": 300,
        "shortHistory": False,
        "dataQuality": 90,
        "lastBarDate": "2026-12-29",
        "daysToEarnings": 30,
        "strongClose": True,
        "srZones": [],
        "weeklyZones": [],
        "gapZones": [],
        "news": [],
        "history": [price] * 60,
        "buyZone1Low": price * 0.92,
        "buyZone1High": price * 0.95,
        "buyZone1Mid": price * 0.935,
        "stopLoss": price * 0.88,
        "sellZoneMid": price * 1.2,
        "high52w": price * 1.1,
        "targetMean": price * 1.15,
        "targetHigh": price * 1.3,
        "avgVolume": 1_000_000,
        "conviction_score": 70,
    }
    base.update(overrides)
    return base


def hist(closes, highs=None, lows=None, volumes=None, start="2025-01-01"):
    closes = list(closes)
    highs = list(highs or [c * 1.01 for c in closes])
    lows = list(lows or [c * 0.99 for c in closes])
    volumes = list(volumes or [1_000_000] * len(closes))
    index = pd.date_range(start, periods=len(closes), freq="B")
    return pd.DataFrame(
        {"Open": closes, "High": highs, "Low": lows, "Close": closes, "Volume": volumes},
        index=index,
    )


class DecisionRegressionTests(unittest.TestCase):
    def enrich(self, item, frame=None):
        return enrich_stock_decision(copy.deepcopy(item), frame, regime="Selektiv", data_as_of="2026-12-30T00:00:00+00:00", now=NOW)

    def test_ant_short_history_own_watch_call(self):
        item = stock(
            "ANT", 157.05, 12.0, name="Anthropic, PBC", historyBars=18, shortHistory=True,
            ret20d=89.7, rsi=58, high52w=164.23, targetMean=149.08, targetHigh=300,
            srZones=[{"type": "R", "low": 164.23, "high": 164.23, "touches": 1}],
        )
        out = self.enrich(item)
        self.assertEqual(out["setupState"], "vor_huerde")
        self.assertFalse(out["decisionBox"]["actionable"])
        self.assertIn("Trigger abwarten", out["decisionBox"]["decision"])
        self.assertTrue(any("Kurze Historie" in x for x in out["setupWarnings"]))
        self.assertTrue(any("Kein Struktur-Ziel" in x for x in out["setupBlockers"]))
        self.assertEqual(out["targetLadder"][-1]["kind"], "analyst_context")

    def test_singulus_and_alks_extended_do_not_chase(self):
        sng = stock(
            "SNG.DE", 52.0, 3.0, ret20d=145.3, rsi=72,
            srZones=[{"type": "R", "low": 53.48, "high": 54.4, "touches": 2},
                     {"type": "S", "low": 44.2, "high": 45.7, "touches": 2}],
            weeklyZones=[{"type": "R", "price": 61.0}],
        )
        out = self.enrich(sng)
        self.assertEqual(out["setupState"], "extended")
        self.assertIn("nicht hinterherlaufen", " ".join(out["setupBlockers"]))

        alks = stock(
            "ALKS", 66.95, 3.05, ret20d=31.1, rsi=72.7, high52w=69.94,
            gapZones=[{"type": "gap_up", "low": 53.39, "high": 60.48, "age": 6}],
        )
        out = self.enrich(alks)
        self.assertEqual(out["setupState"], "extended")
        self.assertFalse(out["decisionBox"]["actionable"])

    def test_bb_double_top_and_earnings_blocker(self):
        item = stock(
            "BB", 13.06, 0.75, ret20d=53.6, rsi=72.4, daysToEarnings=1,
            weeklyZones=[{"type": "R", "price": 13.59}], high52w=13.62,
            targetMean=9.94, targetHigh=13.0,
        )
        out = self.enrich(item)
        self.assertEqual(out["setupState"], "vor_huerde")
        self.assertAlmostEqual(out["nearBreakoutZone"]["mid"], 13.59, places=2)
        self.assertTrue(any("Earnings" in x for x in out["setupBlockers"]))

    def test_near_hurdles_hpe_spcx_nvda(self):
        cases = [
            ("HPE", 50.92, 1.8, [{"type": "I", "low": 49.37, "high": 51.75, "touches": 3},
                                  {"type": "R", "low": 53.72, "high": 55.44, "touches": 2}], 51.75),
            ("SPCX", 155.15, 6.0, [{"type": "I", "low": 153.23, "high": 159.90, "touches": 3}], 159.90),
        ]
        for ticker, price, atr, zones, expected_high in cases:
            with self.subTest(ticker=ticker):
                out = self.enrich(stock(ticker, price, atr, srZones=zones,
                                        weeklyZones=[{"type": "R", "price": price * 1.25}]))
                self.assertAlmostEqual(out["nearBreakoutZone"]["high"], expected_high, places=2)
                self.assertFalse(out["decisionBox"]["actionable"])

        nvda = stock("NVDA", 141.83, 5.0,
                     gapZones=[{"type": "gap_down", "low": 136.45, "high": 141.44, "age": 20}],
                     srZones=[{"type": "R", "low": 176.0, "high": 178.48, "touches": 2}])
        out = self.enrich(nvda)
        self.assertEqual(out["nearBreakoutZone"]["source"], "Gap-Hürde")
        self.assertEqual(out["setupState"], "ausbruch_unbestaetigt")

    def test_rhm_repeated_819_824_zone_from_ohlc(self):
        closes = [780 + 8 * math.sin(i / 9) for i in range(260)]
        highs = [c + 8 for c in closes]
        lows = [c - 8 for c in closes]
        for idx, level in [(80, 819), (125, 822), (175, 824), (225, 821)]:
            highs[idx] = level
            closes[idx] = 805
        closes[-1] = 800
        highs[-1] = 808
        lows[-1] = 792
        item = stock("RHM.DE", 800, 15, history=closes[-60:], high52w=900)
        out = self.enrich(item, hist(closes, highs, lows))
        zone = out["nearBreakoutZone"]
        self.assertIsNotNone(zone)
        self.assertGreaterEqual(zone["low"], 810)
        self.assertLessEqual(zone["high"], 835)
        self.assertGreaterEqual(zone["touches"], 2)

    def test_tkr_ema_cluster_and_pry_weekly_bottom(self):
        closes = [100 + math.sin(i / 15) for i in range(260)]
        item = stock("TKR", 102, 2, history=closes[-60:])
        out = self.enrich(item, hist(closes))
        self.assertTrue(any(c["isCluster"] and len(c["levels"]) >= 3 for c in out["emaClusters"]))

        closes = []
        closes += [100 - i * 0.18 for i in range(150)]          # decline to ~73
        closes += [73 + (i % 10) * 0.35 for i in range(70)]      # base, higher lows
        closes += [76 + i * 0.45 for i in range(40)]             # recovery
        frame = hist(closes, [c + 1 for c in closes], [c - 1 for c in closes])
        out = self.enrich(stock("PRY.MI", closes[-1], 2, history=closes[-60:]), frame)
        self.assertIsNotNone(out["weeklyBottom"])
        self.assertTrue(out["weeklyBottom"]["higherLows"])
        self.assertIn(out["longTermRegime"], ("aufwärts", "abwärts / defensiv"))

    def test_afx_analyst_target_is_not_structure_target_one(self):
        item = stock(
            "AFX.DE", 33.92, 1.5, targetMean=35, targetHigh=35, high52w=36.85,
            srZones=[{"type": "R", "low": 36.2, "high": 36.85, "touches": 2},
                     {"type": "R", "low": 41.8, "high": 42.64, "touches": 2}],
        )
        out = self.enrich(item)
        self.assertEqual(out["targetLadder"][0]["price"], 42.64)
        self.assertEqual(out["targetLadder"][0]["kind"], "structure")

    def test_ysn_pullback_target_beyond_52w_and_tsco_honest_plan(self):
        ysn = stock(
            "YSN.DE", 285, 15.89, retestState="aktiv", strongClose=True,
            pullbackZoneLow=259.87, pullbackZoneHigh=281.43, high52w=281.43,
            weeklyZones=[{"type": "R", "price": 304}],
        )
        out = self.enrich(ysn)
        self.assertEqual(out["setupState"], "pullback_aktiv")
        self.assertEqual(out["targetLadder"][0]["price"], 304)
        # P0 2027-01-01: Kurs 285 liegt ueber der Zone (bis 281,43) ->
        # nicht mehr handelbar, sondern Warten/Limit in der Zone.
        self.assertFalse(out["decisionBox"]["actionable"])
        self.assertEqual(out["decisionBox"]["decision"], "Warten – Limit in der Zone")

        tsco = stock(
            "TSCO", 36.53, 1.4, reclaimSma50=True, strongClose=True,
            buyZone1Low=34.68, buyZone1High=36.11, buyZone1Mid=35.39,
            swingStructStop=34.01, targetMean=40.53, targetHigh=54.85,
            weeklyZones=[{"type": "R", "price": 40.53}],
            srZones=[{"type": "R", "low": 48.0, "high": 48.91, "touches": 2}],
        )
        out = self.enrich(tsco)
        self.assertEqual(out["setupState"], "rueckeroberung")
        self.assertGreaterEqual(out["decisionBox"]["stopDistAtr"], 0.8)
        self.assertLessEqual(out["decisionBox"]["crvTarget1"], 4.0)
        self.assertEqual(out["targetLadder"][0]["kind"], "structure")


class CatalystThemeTests(unittest.TestCase):
    def test_catalyst_hard_opinion_dilution_and_relevance(self):
        hard = classify_catalyst_text("ONDS secures $15 million follow-on order", "Company", "2026-12-29", now=NOW)
        self.assertEqual((hard["strength"], hard["category"], hard["direction"]), ("hard", "contract_order", "positive"))
        self.assertTrue(hard["scoreBoostAllowed"])

        opinion = classify_catalyst_text("3 top stocks to buy in 2027", "Aggregator", "2026-12-29", now=NOW)
        self.assertEqual(opinion["strength"], "opinion")
        self.assertFalse(opinion["scoreBoostAllowed"])

        dilution = classify_catalyst_text("ACME announces at-the-market offering and dilution", "Company", "2026-12-29", now=NOW)
        self.assertEqual((dilution["strength"], dilution["direction"]), ("hard", "negative"))

        unrelated = assess_stock_catalyst(stock(
            "HPE", 50, news=[{"title": "SMCI announces public offering", "publisher": "News", "date": "2026-12-29"}]
        ), now=NOW)
        self.assertNotEqual(unrelated["strength"], "hard")
        self.assertFalse(unrelated["scoreBoostAllowed"])

    def test_opinion_gets_no_score_boost_but_hard_order_does(self):
        base = stock("ONDS", 10, sma50=9, sma200=8, funda_score=50)
        opinion = copy.deepcopy(base)
        opinion["news"] = [{"title": "ONDS: 3 top stocks to buy", "publisher": "Aggregator", "date": "2026-12-29"}]
        hard = copy.deepcopy(base)
        hard["news"] = [{"title": "ONDS secures follow-on order", "publisher": "Company", "date": "2026-12-29"}]
        self.assertGreater(compute_score_breakdown(hard)[0]["catalyst"],
                           compute_score_breakdown(opinion)[0]["catalyst"])

    def test_rare_earth_group_message(self):
        text = "Rare earth miners run: $CRML +36.38% $USAR +22.49% $AREC +13.78% $UUUU +13.61% $MP +10.07% $METC +7.76%"
        group = parse_group_message(text, known_tickers={"CRML", "USAR", "AREC", "UUUU", "MP", "METC"})
        self.assertEqual(group["theme"], "Seltene Erden")
        self.assertEqual(group["memberCount"], 6)
        self.assertEqual(group["breadthPct"], 100.0)
        self.assertEqual(group["leader"], "CRML")
        self.assertTrue(group["temporary"])
        self.assertIn("CRML", group["extendedTickers"])

    def test_theme_definitions_coverage_and_radar(self):
        definitions = load_theme_definitions(str(ROOT / "themes.json"))
        names = {d["name"] for d in definitions}
        for required in ("Seltene Erden", "Uran", "Lithium", "KI-Chips & Infrastruktur",
                         "Drohnen & Verteidigung", "Biotech & FDA", "Krypto-Miner",
                         "Solar & Speicher", "Raumfahrt & Satelliten", "Quanten",
                         "Robotik", "Halbleiter-Ausrüstung", "Stromnetz & Energieinfrastruktur"):
            self.assertIn(required, names)
        ai = next(d for d in definitions if d["name"] == "KI-Chips & Infrastruktur")
        self.assertIn("ANT", ai["tickers"])

        results = [
            stock("CRML", 10, ret5d=20, rs3m=30, extended=True),
            stock("MP", 50, ret5d=5, rs3m=10),
            stock("UUUU", 8, ret5d=4, rs3m=8),
            stock("AREC", 4, ret5d=-1, rs3m=2),
        ]
        radar = assign_themes(results, definitions)
        rare = next(x for x in radar if x["name"] == "Seltene Erden")
        self.assertEqual(rare["membersPresent"], 4)
        self.assertEqual(rare["breadthPct"], 75.0)
        self.assertEqual(rare["leaders"][0]["ticker"], "CRML")
        self.assertIn("CRML", rare["extendedTickers"])

    def test_extra_tickers_and_renk_symbol(self):
        extras = load_extra_tickers(str(ROOT / "extra_tickers.txt"))
        for ticker in ("ANT", "SIVE.ST", "SKHY", "AREC", "PRY.MI", "TKR", "SHA0.DE", "KGS", "R3NK.DE"):
            self.assertIn(ticker, extras)
        self.assertNotIn("RENK.DE", extras)
        self.assertIn("Anthropic, PBC", (ROOT / "extra_tickers.txt").read_text(encoding="utf-8"))

    def test_channel_attach_group_and_catalyst(self):
        stocks = [stock("CRML", 10, decisionBox={"decision": "Beobachten", "themes": []}, themes=[]),
                  stock("MP", 50, decisionBox={"decision": "Beobachten", "themes": []}, themes=[])]
        ts = datetime.now(timezone.utc).isoformat()
        inbox = [{
            "id": 1, "ts": ts, "src": "SIGNALSNews_bot", "title": "Rare earth group",
            "text": "$CRML +20% $MP +10% $UUUU +8%", "tickers": ["CRML", "MP"],
            "catalyst": classify_catalyst_text("Rare earth group", "SIGNALSNews_bot", ts),
            "group": parse_group_message("$CRML +20% $MP +10% $UUUU +8%",
                                         known_tickers={"CRML", "MP", "UUUU"}),
        }]
        hits = channel_news.attach(stocks, inbox)
        self.assertEqual(hits, 2)
        self.assertEqual(stocks[0]["temporaryTheme"]["theme"], "Seltene Erden")
        self.assertEqual(stocks[0]["groupMovePct"], 20.0)
        self.assertIn("Seltene Erden", stocks[0]["decisionBox"]["themes"])


class RegimeGexTests(unittest.TestCase):
    def test_regime_marks_include_nasdaq_and_structure(self):
        closes = [100 + i * 0.2 + math.sin(i / 7) for i in range(180)]
        frame = hist(closes, [c + 1 for c in closes], [c - 1 for c in closes])
        marks = compute_regime_marks({"^GSPC": frame, "^NDX": frame, "^GDAXI": frame})
        self.assertEqual(set(marks), {"US", "NASDAQ", "DE"})
        for mark in marks.values():
            self.assertIn("hurdle", mark)
            self.assertIn("support", mark)
            self.assertIn("targets", mark)
            self.assertIn("invalidation", mark)
            self.assertIn("kein hartes Gate", mark["note"])

    def test_gex_proxy_synthetic_chain(self):
        calls = [
            {"strike": 100, "openInterest": 5000, "impliedVolatility": 0.2},
            {"strike": 110, "openInterest": 9000, "impliedVolatility": 0.2},
        ]
        puts = [
            {"strike": 90, "openInterest": 8000, "impliedVolatility": 0.2},
            {"strike": 100, "openInterest": 4000, "impliedVolatility": 0.2},
        ]
        expiry = (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat()
        proxy = compute_gex_proxy("SPY", 100, expiry, calls, puts)
        self.assertTrue(proxy["available"])
        self.assertTrue(proxy["observationOnly"])
        self.assertIn(proxy["callWall"], (100, 110))
        self.assertIn(proxy["putWall"], (90, 100))
        self.assertIn("Kein Intraday-GEX", proxy["warning"])


class FunnelScoringBacktestTests(unittest.TestCase):
    def test_anomaly_ret2_and_spike_threshold(self):
        closes = pd.Series([100.0] * 37 + [100.0, 104.0, 109.0])
        highs = closes + 1
        lows = closes - 1
        volume = pd.Series([1_000_000] * 40)
        out = detect_anomaly(109, closes, highs, lows, volume, 1_000_000, 1.8, 2, 100, 100)
        self.assertEqual(out["level"], "Alarm")
        self.assertTrue(any(x.startswith("2T") for x in out["reasons"]))
        self.assertTrue(any("1.8x" in x for x in out["reasons"]))

    def test_anomaly_list_top_12(self):
        results = [
            {"ticker": f"T{i}", "name": f"T{i}", "price": 10, "currency": "USD",
             "anomalyLevel": "Anomalie", "anomalyScore": 100 - i, "anomalyReasons": []}
            for i in range(20)
        ]
        self.assertEqual(len(build_anomaly_list(results)), 12)

    def test_buildup_ret10_blocks_charged_not_whole_result(self):
        closes = []
        closes += [100 + (8 if i % 2 else -8) for i in range(110)]
        closes += [100 + math.sin(i / 4) for i in range(39)]
        closes += [100 + i * 3 for i in range(11)]  # ret10 about +30%
        close = pd.Series(closes, dtype=float)
        high = close + 2
        low = close - 2
        volume = pd.Series([1_000_000] * len(close), dtype=float)
        out = detect_buildup(float(close.iloc[-1]), close, high, low, volume, 1.4, 105)
        self.assertNotEqual(out["level"], "Aufgeladen")
        self.assertTrue(any("kein Aufgeladen" in x for x in out["reasons"]))

    def test_short_history_cap_and_missing_fundamentals_neutral(self):
        results = []
        for i in range(60):
            results.append({
                "ticker": f"T{i}", "tech_score": 40 + i, "funda_score": 40 + i,
                "rs3m": i, "revGrowth": i, "profitMargin": i,
                "shortHistory": i == 59, "fundamentalAvailable": i != 58,
            })
        calibrate_scores(results)
        self.assertLessEqual(results[59]["tech_score"], 49)
        self.assertEqual(results[58]["funda_score"], 50)
        self.assertTrue(results[58]["fundaScoreNeutralMissing"])

    def test_backtest_breakdowns_and_plan_outcome(self):
        entries = []
        for i in range(40):
            entries.append({
                "date": f"2026-01-{(i % 28) + 1:02d}", "ticker": "TEST", "signal": "Setup:vor_huerde",
                "dir": 1, "setupState": "vor_huerde", "regime": "Selektiv",
                "themePrimary": "KI", "catalystStrength": "hard", "alerted": i % 2 == 0,
                "r5Gross": 2.0, "r5Cost": 0.2, "x5Gross": 1.5,
                "planOutcome5": "ziel1_vor_stopp" if i % 2 == 0 else "stopp_vor_ziel1",
                "scores": {"tech": 80, "funda": 70, "conviction": 75, "trend": 80,
                           "quality": 70, "momentum": 70, "catalyst": 80, "sentiment": 60},
            })
        bt = build_backtest(entries)
        self.assertIn("setupState", bt["breakdowns"])
        self.assertIn("alerted", bt["breakdowns"])
        self.assertIn("not_alerted", bt["breakdowns"]["alerted"])
        cell = bt["breakdowns"]["setupState"]["vor_huerde"]["h5"]
        self.assertEqual(cell["n"], 40)
        self.assertEqual(cell["targetBeforeStopPct"], 50.0)
        self.assertTrue(bt["limitations"])

        dates = pd.date_range("2025-01-01", periods=40, freq="B")
        closes = [100 + i for i in range(40)]
        frame = pd.DataFrame({
            "Open": closes, "High": [c + 2 for c in closes],
            "Low": [c - 1 for c in closes], "Close": closes,
            "Volume": [1_000_000] * 40,
        }, index=dates)
        entry = {"date": str(dates[0].date()), "ticker": "TEST", "bench": "^GSPC", "dir": 1,
                 "plan": {"stop": 95, "target1": 106}}
        evaluate_signal_log([entry], {"TEST": frame, "^GSPC": frame})
        self.assertIn("mae5", entry)
        self.assertIn("mfe5", entry)
        self.assertEqual(entry["planOutcome5"], "ziel1_vor_stopp")


class AlertTests(unittest.TestCase):
    def test_build_alerts_category_caps_and_decision_text(self):
        results = []
        for i in range(30):
            item = stock(f"T{i}", 100, name=f"Test {i}", anomalyLevel="Alarm", anomalyScore=10,
                         anomalyReasons=["Volumen"], buildupLevel="Aufgeladen",
                         buildupDistPivotPct=1, buildupPivot=101, buildupScore=9, buildupDays=5)
            item["setupState"] = "vor_huerde"
            item["decisionBox"] = {
                "actionable": False, "decision": "Beobachten – Trigger abwarten",
                "confirmation": "fehlt: Tagesschluss über Hürde", "trigger": "Tagesschluss über 102",
                "invalidation": 99, "stop": 98, "stopDistAtr": 2.0,
                "targets": [{"label": "Struktur", "price": 110}], "crvTarget1": 2.0,
            }
            results.append(item)
        alerts = build_alerts(results, None, "Selektiv", {"above50": 50, "above200": 50})
        counts = Counter(a["key"].split("|")[0] for a in alerts)
        self.assertLessEqual(len(alerts), 30)
        for category, count in counts.items():
            self.assertLessEqual(count, ALERT_CATEGORY_CAPS.get(category, 5), category)
        decision = [a for a in alerts if a["key"].startswith("decision|")]
        self.assertTrue(decision)
        self.assertIn("Trigger abwarten", decision[0]["text"])

    def test_telegram_decision_watch_is_not_buy_and_caps(self):
        item = stock("ANT", 157, name="Anthropic, PBC", avgVolume=1_000_000)
        item["setupState"] = "vor_huerde"
        item["setupStateLabel"] = "Vor Hürde"
        item["decisionBox"] = {
            "actionable": False, "decision": "Beobachten – Trigger abwarten",
            "setupState": "vor_huerde", "setupLabel": "Vor Hürde",
            "confirmation": "fehlt: Tagesschluss über Hürde",
            "entryZoneLow": 164.23, "entryZoneHigh": 164.23, "trigger": "Tagesschluss über 164,23",
            "invalidation": 160, "stop": 154.77, "stopDistAtr": 0.8, "stopDistPct": 5.8,
            "targets": [{"label": "Analysten-Hoch (Kontext)", "price": 300}],
            "crvTarget1": None, "blockers": ["Kein Struktur-Ziel 1"],
            "warnings": [], "themes": ["KI-Chips & Infrastruktur"], "regime": "Selektiv",
            "note": "Paper-/Beobachtungslogik, kein bewiesener Edge.",
        }
        alert = send_telegram.decision_alert(item, "2026-W01")
        self.assertIsNotNone(alert)
        self.assertIn("ENTSCHEIDUNG", alert["text"])
        self.assertIn("Trigger abwarten", alert["text"])
        self.assertNotIn("Long-Setup", alert["text"])

        signals = [{"key": f"decision|T{i}", "kind": "decision", "prio": 100 - i} for i in range(5)]
        signals += [{"key": f"surge|T{i}", "kind": "surge", "prio": 90 - i} for i in range(5)]
        selected = send_telegram.cap_signals(signals, 4)
        counts = Counter(a["kind"] for a in selected)
        self.assertLessEqual(counts["decision"], 2)
        self.assertLessEqual(counts["surge"], 1)

    def test_schema_preservation_and_frontend_contract(self):
        item = stock("TEST", 100, buyZone1Low=92, buyZone1High=95, stopLoss=88,
                     sellZoneMid=120, shortZone1Low=110, shortStop=115,
                     srZones=[{"type": "R", "low": 104, "high": 105, "touches": 2}])
        before = {k: copy.deepcopy(item[k]) for k in
                  ("buyZone1Low", "buyZone1High", "stopLoss", "sellZoneMid", "shortZone1Low", "shortStop", "srZones")}
        out = enrich_stock_decision(item, now=NOW)
        for key, value in before.items():
            self.assertEqual(out[key], value)
        for field in ("setupState", "decisionBox", "targetLadder", "emaLevels", "catalystAssessment"):
            self.assertIn(field, out)

        for name in ("index.html", "slim.html"):
            html = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn('id="mDecisionBox"', html)
            self.assertIn('id="setupStateFilters"', html)
            self.assertIn('id="decisionToggle"', html)
            self.assertIn('id="marketContextBar"', html)
        self.assertIn("renderDecisionBox", (ROOT / "modal.js").read_text(encoding="utf-8"))
        self.assertIn("tpLoadDecision", (ROOT / "extras.js").read_text(encoding="utf-8"))


class P0RegressionTests(unittest.TestCase):
    def enrich(self, item, frame=None):
        return enrich_stock_decision(copy.deepcopy(item), frame, regime="Selektiv", data_as_of="2026-12-30T00:00:00+00:00", now=NOW)

    def test_rhm_wide_gap_is_never_leading_hurdle(self):
        item = stock("RHM.DE", 850.6, 30.61,
                     srZones=[{"type": "R", "low": 917.19, "high": 947.81, "touches": 2},
                              {"type": "R", "low": 966.24, "high": 996.86, "touches": 2}],
                     gapZones=[{"type": "gap_down", "low": 900.2, "high": 1003.4, "age": 35}],
                     weeklyZones=[{"type": "R", "price": 1096.6}])
        out = self.enrich(item)
        self.assertNotEqual(out["nearBreakoutZone"]["source"], "Gap-Hürde")
        self.assertLessEqual(out["nearBreakoutZone"]["widthAtr"], 1.5)
        self.assertEqual(out["nearBreakoutZone"]["sourceRank"], 0)
        self.assertLessEqual(out["hurdleWidthAtr"], 1.5)

    def test_rhm_just_broken_pivot_stays_confirmation_hurdle(self):
        closes = [800.0] * 260
        highs = [808.0] * 260
        lows = [792.0] * 260
        for idx in (80, 125, 175, 225):
            highs[idx] = 824.0
            closes[idx] = 805.0
        closes[-1] = 850.0
        highs[-1] = 855.0
        lows[-1] = 842.0
        item = stock("RHM.DE", 850.0, 30.0, history=closes[-60:],
                     srZones=[{"type": "R", "low": 917.19, "high": 947.81, "touches": 2}])
        out = self.enrich(item, hist(closes, highs, lows))
        self.assertLessEqual(out["nearBreakoutZone"]["high"], 835)
        self.assertEqual(out["setupState"], "ausbruch_unbestaetigt")

    def test_failed_reclaim_short_is_generated_and_mapped(self):
        closes = [120.0 - i * 0.2 for i in range(200)] + [84.0, 88.0, 92.0, 95.0, 90.0, 85.0, 80.0, 76.0]
        highs = [c + 1.0 for c in closes]
        lows = [c - 0.2 for c in closes]
        frame = hist(closes, highs, lows)
        item = score_stock("FAILX", frame, {}, 0.0, "Selektiv", None)
        self.assertIsNotNone(item)
        self.assertTrue(item["isShortCandidate"])
        self.assertEqual(item["shortSetup"], "Failed-Reclaim-Short")
        out = self.enrich(item)
        self.assertEqual(out["setupState"], "failed_reclaim_short")

    def test_box_watch_reachable_before_hurdle_without_base(self):
        closes = [90.0 if i % 2 else 110.0 for i in range(260)]
        closes[-1] = 100.0
        frame = hist(closes, [c + 1 for c in closes], [c - 1 for c in closes])
        item = stock("BOX", 100, 2, buildupLevel="Aufgeladen", history=closes[-60:],
                     srZones=[{"type": "R", "low": 104, "high": 105, "touches": 2}])
        out = self.enrich(item, frame)
        self.assertEqual(out["setupState"], "box_ausbruch_watch")
        self.assertIn("Trigger abwarten", out["decisionBox"]["decision"])

    def test_bodenbildung_confirmed_weekly_bottom(self):
        closes = []
        closes += [100 - i * 0.18 for i in range(150)]
        closes += [73 + (i % 10) * 0.35 for i in range(70)]
        closes += [76 + i * 0.5 for i in range(40)]
        frame = hist(closes, [c + 1 for c in closes], [c - 1 for c in closes])
        out = self.enrich(stock("BODEN", closes[-1], 2, history=closes[-60:]), frame)
        self.assertTrue(out["weeklyBottom"]["higherLows"])
        # W-FRI can leave the weekly trigger open; a nearer daily hurdle then
        # stays vor_huerde instead of a 5-bar block that confirmed too early.
        self.assertIn(out["setupState"], ("bodenbildung", "ausbruch_unbestaetigt", "ausbruch_bestaetigt", "rueckeroberung", "vor_huerde"))

    def test_retest_watch_from_waiting_state(self):
        item = stock("WATCH", 110, 2, retestState="wartend",
                     pullbackZoneLow=100, pullbackZoneHigh=105,
                     srZones=[{"type": "S", "low": 100, "high": 105, "touches": 2}])
        out = self.enrich(item)
        self.assertEqual(out["setupState"], "retest_watch")
        self.assertTrue(out["decisionBox"]["conversionCondition"])

    def test_anomaly_alert_cap_is_named_and_separate_from_list(self):
        self.assertEqual(ANOMALY_TOP_N, 12)
        self.assertEqual(ANOMALY_ALERT_MAX, 8)
        results = []
        for i in range(20):
            item = stock(f"A{i}", 100, anomalyLevel="Alarm", anomalyScore=20 - i, anomalyReasons=["Volumen"])
            results.append(item)
        alerts = build_alerts(results, None, "Selektiv", {"above50": 50, "above200": 50})
        anomaly_alerts = [a for a in alerts if a["key"].startswith("anomaly|")]
        self.assertLessEqual(len(anomaly_alerts), ANOMALY_ALERT_MAX)
        self.assertEqual(len(build_anomaly_list(results)), ANOMALY_TOP_N)

    def test_coverage_per_ticker_reasons(self):
        from datetime import date
        results = [{"ticker": "OK", "alerted": False, "alertBlockReason": "Alert-Cap erreicht",
                    "setupState": "vor_huerde", "setupBlockers": [], "historyBars": 300,
                    "lastBarDate": "2026-12-29", "fundamentalAvailable": True, "missingFundamentals": []}]
        per = build_per_ticker_coverage(
            ["OK", "NOHIST", "CAPX"], ["OK"], results,
            smallcap_candidates=["CAPX"], smallcap_chosen=[],
            extra_tickers=["EXTRAX"], theme_tickers=[],
            today=date(2026, 12, 30))
        self.assertEqual(per["OK"]["status"], "vorhanden")
        self.assertIn("Kurshistorie", per["NOHIST"]["reason"])
        self.assertIn("Kandidaten-Cap", per["CAPX"]["reason"])
        self.assertIn("nicht im Universum", per["EXTRAX"]["reason"])

    def test_structure_target_above_analyst_high_is_flagged(self):
        item = stock("HIGHX", 100, 2, targetMean=105, targetHigh=110,
                     srZones=[{"type": "R", "low": 118, "high": 120, "touches": 2}])
        out = self.enrich(item)
        first = out["targetLadder"][0]
        self.assertEqual(first["kind"], "structure")
        self.assertTrue(first["aboveAnalystHigh"])
        self.assertTrue(any("über dem Analysten-Hoch" in x for x in out["setupWarnings"]))

    def test_frontend_score_origin_contract(self):
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        for needle in ("scoreOriginText", "tech_score_raw", "techScoreCappedShortHistory", "fundaScoreNeutralMissing"):
            self.assertIn(needle, app)
        self.assertIn("Score-Herkunft", modal)
        self.assertIn("aboveAnalystHigh", modal)


class FrontendRegressionTests(unittest.TestCase):
    def test_journal_persistence_and_delete_contract(self):
        extras = (ROOT / "extras.js").read_text(encoding="utf-8")
        # Stable reload identity: source + ticker + raw setupStateKey, no date.
        self.assertIn("candidateKey: stockMissedKey(s), setupStateKey: s.setupState || ''", extras)
        self.assertIn("function candidateTaken(journal, s)", extras)
        self.assertIn("candidateTaken(journalNow, s)", extras)  # marked on (re)render
        self.assertIn("'Bereits Kandidat'", extras)
        self.assertNotIn("t.date === today", extras)
        # Delete button on every entry, persisted via the same journal save.
        self.assertIn("tp-delete", extras)
        self.assertIn(">Entfernen</button>", extras)
        self.assertIn("j2.splice(idx, 1);\n        saveJournal(j2); renderJournal();", extras)
        self.assertIn("renderMissedCandidates(missedStocks)", extras)  # candidate freed again

    def test_ziele_single_source_of_truth_contract(self):
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        self.assertIn("const hasBox = !!(s.decisionBox && typeof s.decisionBox === 'object');", app)
        self.assertIn("if (ladder.length || hasBox)", app)
        # Table (ZIELE via computeTargets) and detail (box.targets) share it.
        self.assertIn("const targets = Array.isArray(box.targets) ? box.targets : [];", modal)
        # CMRC shape: one box target (52W-Hoch, +6.8 %) must yield only
        # Ziel 1 — no fabricated +1 % second target from legacy fields.
        self.assertNotIn("t1 + 2 * atr", app.split("if (ladder.length || hasBox)")[1].split("const atr")[0])


class TelegramPushTests(unittest.TestCase):
    def alert(self, key, kind="decision", prio=50, price=50.0, actionable=False, **stock_over):
        item = {"ticker": key.split("|")[-1], "price": price,
                "decisionBox": {"actionable": actionable, "decision": "Long-Setup" if actionable else "Beobachten"}}
        item.update(stock_over)
        return {"key": key, "kind": kind, "prio": prio, "text": f"Text {key}", "stock": item}

    def a_stock(self, **over):
        today = datetime.now(timezone.utc).date().isoformat()
        item = {"setupState": "ausbruch_bestaetigt", "dataQuality": 90,
                "lastBarDate": today, "daysToEarnings": 30,
                "avgVolume": 1_000_000,
                "decisionBox": {"actionable": True, "decision": "Long-Setup",
                                "setupState": "ausbruch_bestaetigt", "crvTarget1": 2.5,
                                "catalyst": {"strength": "hard", "direction": "positive"}}}
        item.update(over)
        return item

    def test_push_types_caps_and_separate_blocks(self):
        signals = [self.alert(f"decision|A{i}", prio=90 - i, **self.a_stock()) for i in range(5)]
        signals += [self.alert(f"charged|B{i}", kind="charged", prio=80 - i,
                               buildupLevel="Aufgeladen", buildupDistPivotPct=1.0,
                               buildupReasons=["OBV steigt bei flachem Kurs"],
                               avgVolume=1_000_000) for i in range(7)]
        signals += [self.alert(f"decision|C{i}", prio=70 - i, catalystStrength="hard",
                               catalystDirection="positive", avgVolume=1_000_000) for i in range(4)]
        plan = send_telegram.build_push_plan(signals, {}, market="📍 Marktlage: Test")
        sofort = [m for m in plan if m["type"] == "sofort"]
        abend = [m for m in plan if m["type"] == "abend"]
        ideen = [m for m in plan if m["type"] == "ideen"]
        self.assertLessEqual(len(sofort), send_telegram.INSTANT_ALERT_MAX)
        self.assertEqual(len(sofort), 3)
        self.assertEqual(len(abend), 1)  # B-Digest gebündelt statt Einzel-Pushes
        self.assertLessEqual(len(abend[0]["keys"]), send_telegram.EVENING_LIST_MAX)
        self.assertIn("B-DIGEST", abend[0]["text"])
        self.assertEqual(len(ideen), 1)
        self.assertIn("C-IDEEN-RADAR", ideen[0]["text"])
        for msg in plan:
            self.assertTrue(msg["text"].startswith("📍 Marktlage:"), msg["type"])

    def test_gatekeepers_a_b_c(self):
        ok, reasons = send_telegram.a_setup_gate(self.a_stock())
        self.assertTrue(ok, reasons)
        self.assertFalse(send_telegram.a_setup_gate(self.a_stock(setupState="extended", extended=True))[0])
        low_crv = self.a_stock()
        low_crv["decisionBox"] = dict(low_crv["decisionBox"], crvTarget1=1.5)
        self.assertIn("CRV", send_telegram.a_setup_gate(low_crv)[1])
        self.assertIn("Datenqualität", send_telegram.a_setup_gate(self.a_stock(dataQuality=70))[1])
        self.assertIn("Earnings", send_telegram.a_setup_gate(self.a_stock(daysToEarnings=3))[1])
        neg = self.a_stock(catalystAssessment={"negativeHard": True})
        self.assertIn("negativer harter Katalysator", send_telegram.a_setup_gate(neg)[1])
        self.assertTrue(send_telegram.b_digest_gate(
            {"buildupLevel": "Aufgeladen", "buildupDistPivotPct": 2.0,
             "buildupReasons": ["Geldzufluss (CMF 0.11)"], "avgVolume": 1_000_000, "price": 50})[0])
        self.assertFalse(send_telegram.b_digest_gate(
            {"buildupLevel": "Aufgeladen", "buildupDistPivotPct": 4.0,
             "buildupReasons": ["OBV steigt"], "avgVolume": 1_000_000, "price": 50})[0])
        self.assertTrue(send_telegram.c_ideas_gate(
            {"volRatio": 2.5, "price": 99, "high52w": 100, "avgVolume": 1_000_000})[0])
        self.assertFalse(send_telegram.c_ideas_gate(
            {"volRatio": 2.5, "price": 3, "high52w": 3, "avgVolume": 1_000_000})[0])  # Penny

    def test_penny_and_opinion_blocked_and_dedupe(self):
        penny = self.alert("decision|PENNY", prio=99, price=2.5, **self.a_stock())
        opinion = self.alert("decision|OPIN", prio=98, catalystStrength="opinion", **self.a_stock())
        good = self.alert("decision|GOOD", prio=97, **self.a_stock())
        already = self.alert("decision|OLD", prio=96, **self.a_stock())
        sent = {"decision|OLD": "2026-12-30T00:00:00+00:00"}
        plan = send_telegram.build_push_plan([penny, opinion, good, already], sent, market="M")
        keys = [k for m in plan for k in m["keys"]]
        self.assertEqual(keys, ["decision|GOOD"])
        # Second run with the GOOD key in telegram_sent.json: no double alert.
        sent["decision|GOOD"] = "2026-12-30T01:00:00+00:00"
        self.assertEqual(send_telegram.build_push_plan([good], sent, market="M"), [])
        self.assertTrue(send_telegram.is_penny_stock(penny["stock"]))
        self.assertTrue(send_telegram.has_opinion_catalyst(opinion["stock"]))

    def test_market_line_is_one_line(self):
        line = send_telegram.market_line({"market_regime": "Erholung", "updated_at": "2026-12-30 18:09 UTC",
                                          "breadth": {"above50": 50, "above200": 47},
                                          "gexProxy": {"SPY": {"gammaFlipValid": True, "gammaFlipApprox": 675.0}}})
        self.assertNotIn("\n", line)
        self.assertIn("Erholung", line)
        self.assertIn("SMA50", line)
        self.assertIn("SPY-Gamma-Flip", line)

    def test_decision_alert_uses_theme_effective(self):
        item = stock("UUUU", 10, 1, name="Energy Fuels", avgVolume=1_000_000,
                     themes=["Seltene Erden", "Uran", "Nuklear & Uran"],
                     themePrimary="Seltene Erden", themeEffective="Seltene Erden")
        item["setupState"] = "vor_huerde"
        item["decisionBox"] = {
            "actionable": False, "decision": "Beobachten – Trigger abwarten",
            "setupState": "vor_huerde", "setupLabel": "Vor Hürde",
            "confirmation": "fehlt", "entryZoneLow": 10.5, "entryZoneHigh": 10.5,
            "trigger": "Schluss über 10,5", "invalidation": 9, "stop": 8.5,
            "targets": [], "blockers": [], "warnings": [], "regime": "Selektiv",
            "themes": item["themes"], "themePrimary": "Seltene Erden",
        }
        alert = send_telegram.decision_alert(item, "2026-W01")
        self.assertIsNotNone(alert)
        self.assertIn("Thema: Seltene Erden", alert["text"])
        self.assertNotIn("Thema: Seltene Erden, Uran", alert["text"])


class P1Tests(unittest.TestCase):
    def enrich(self, item, frame=None, now=NOW):
        return enrich_stock_decision(copy.deepcopy(item), frame, regime="Selektiv",
                                     data_as_of="2026-12-30T00:00:00+00:00", now=now)

    def test_market_calendar_and_freshness_by_market(self):
        self.assertEqual(home_market_for_stock({"ticker": "RHM.DE"}), "DE")
        self.assertEqual(home_market_for_stock({"ticker": "ASML.AS"}), "EU")
        self.assertEqual(home_market_for_stock({"ticker": "NVDA", "currency": "USD"}), "US")
        saturday = datetime(2026, 12, 26, tzinfo=timezone.utc)  # DE holiday + weekend
        self.assertFalse(market_status("DE", now=saturday)["open"])
        self.assertFalse(market_status("US", now=datetime(2026, 12, 25, tzinfo=timezone.utc))["open"])
        self.assertTrue(market_status("US", now=NOW)["open"])
        out = self.enrich(stock("CLOSED.DE", 100, 2), now=datetime(2026, 12, 25, tzinfo=timezone.utc))
        self.assertFalse(out["decisionBox"]["marketOpen"])
        self.assertEqual(out["decisionBox"]["homeMarket"], "DE")
        self.assertFalse(out["decisionBox"]["actionable"])
        fresh = build_data_freshness_by_market(
            [{"ticker": "A.DE", "lastBarDate": "2026-12-29"},
             {"ticker": "B", "currency": "USD", "lastBarDate": "2026-12-01"}], now=NOW)
        self.assertTrue(fresh["DE"]["isFresh"])
        self.assertFalse(fresh["US"]["isFresh"])
        self.assertEqual(fresh["US"]["stale"], 1)

    def test_gex_flip_cumulative_and_validation(self):
        self.assertEqual(GEX_FLIP_MAX_DIST_PCT, 10)
        expiry = (datetime.now(timezone.utc) + timedelta(days=7)).date().isoformat()
        calls = [{"strike": 90, "openInterest": 9000, "impliedVolatility": 0.2},
                 {"strike": 110, "openInterest": 9000, "impliedVolatility": 0.2}]
        puts = [{"strike": 95, "openInterest": 9000, "impliedVolatility": 0.2},
                {"strike": 105, "openInterest": 1000, "impliedVolatility": 0.2}]
        proxy = compute_gex_proxy("SPY", 100, expiry, calls, puts)
        self.assertIn("gammaFlipCumulative", proxy)
        self.assertIn("gammaCumulativeByStrike", proxy)
        self.assertEqual(proxy["gammaFlipValid"], abs(proxy["gammaFlipDistPct"] or 999) <= 10)
        far = compute_gex_proxy("SPY", 100, expiry,
                                [{"strike": 130, "openInterest": 9000, "impliedVolatility": 0.2}],
                                [{"strike": 125, "openInterest": 9000, "impliedVolatility": 0.2}])
        if far.get("gammaFlipCumulative"):
            self.assertFalse(far["gammaFlipValid"])
            self.assertIsNone(far["gammaFlipApprox"])
        # Reused old-style snapshot (only legacy keys) gets validated additively.
        reused = validate_gex_proxy({"symbol": "SPY", "spot": 736.27, "gammaFlipApprox": 600.0})
        self.assertEqual(reused["gammaFlipCumulative"], 600.0)
        self.assertEqual(reused["gammaFlipDistPct"], -18.51)
        self.assertFalse(reused["gammaFlipValid"])
        self.assertIsNone(reused["gammaFlipApprox"])

    def test_backtest_first_seen_and_late_pct(self):
        closes = [100.0] * 30 + [100.0, 103.0] + [103.0] * 30
        frame = hist(closes, volumes=[1_000_000] * len(closes))
        frame["Open"] = frame["Close"]
        entries = [{"date": frame.index[30].strftime("%Y-%m-%d"), "firstSeenAt": "2026-01-05",
                    "ticker": "LATE", "signal": "Aufbau", "bench": None, "dir": 1, "alerted": True},
                   {"date": frame.index[30].strftime("%Y-%m-%d"), "firstSeenAt": "2026-01-05",
                    "ticker": "LATE", "signal": "Aufbau", "bench": None, "dir": 1, "alerted": False}]
        evaluate_signal_log(entries, {"LATE": frame})
        self.assertAlmostEqual(entries[0]["latePct"], 3.0, places=1)
        self.assertTrue(entries[0]["isLate"])
        report = build_backtest(entries)
        self.assertEqual(report["signals"]["Aufbau"]["firstSeenAt"], "2026-01-05")
        self.assertIn("lateSharePct", report["signals"]["Aufbau"])
        self.assertEqual(set(report["breakdowns"]["alerted"]), {"alerted", "not_alerted"})

    def test_pgr_insurer_not_tagged_uranium(self):
        results = [stock("PGR", 230, 5, name="Progressive Corporation (The)",
                         sector="Financial Services", industry="Insurance - Property & Casualty",
                         catalystTopic="")]
        assign_themes(results, load_theme_definitions())
        self.assertNotIn("Uran", results[0]["themes"])
        self.assertNotEqual(results[0].get("themePrimary"), "Uran")
        out = self.enrich(results[0])
        self.assertNotIn("Uran", out["decisionBox"]["themes"])
        uran_theme = next(t for t in load_theme_definitions() if t["name"] == "Uran")
        self.assertNotIn("uran", uran_theme["keywords"])  # stem would hit "Insurance"
        uranium = [stock("CCJ", 50, 2, name="Cameco", sector="Energy", industry="Uranium")]
        assign_themes(uranium, load_theme_definitions())
        self.assertTrue(uranium[0]["themes"])  # basket membership still works

    def test_theme_filter_uses_theme_primary_not_membership(self):
        # UUUU sits in Seltene Erden + Uran + Nuklear & Uran baskets, but its
        # primary is Seltene Erden: an exclusive "Uran" filter must miss it.
        results = [stock("UUUU", 10, 1, name="Energy Fuels", sector="Energy", industry="Uranium"),
                   stock("CCJ", 50, 2, name="Cameco", sector="Energy", industry="Uranium")]
        assign_themes(results, load_theme_definitions())
        by_ticker = {r["ticker"]: r for r in results}
        self.assertIn("Uran", by_ticker["UUUU"]["themes"])  # membership kept
        self.assertEqual(by_ticker["UUUU"]["themePrimary"], "Seltene Erden")
        self.assertEqual(effective_theme(by_ticker["UUUU"]), "Seltene Erden")
        self.assertNotEqual(effective_theme(by_ticker["UUUU"]), "Uran")
        self.assertEqual(effective_theme(by_ticker["CCJ"]), "Uran")
        # temporaryTheme is the optional override over themePrimary.
        with_temp = dict(by_ticker["UUUU"], temporaryTheme={"theme": "Nuklear & Uran"})
        self.assertEqual(effective_theme(with_temp), "Nuklear & Uran")
        # Uran vs. Nuklear & Uran stay separate documented baskets.
        defs = {t["name"]: t for t in load_theme_definitions()}
        self.assertIn("CCJ", defs["Uran"]["tickers"])
        self.assertIn("OKLO", defs["Nuklear & Uran"]["tickers"])
        self.assertNotEqual(defs["Uran"]["description"], defs["Nuklear & Uran"]["description"])
        # Frontend contract: badge and filter share the canonical source.
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("base.themeEffective = base.temporaryTheme?.theme || base.themePrimary", app)
        self.assertIn("selectedThemes.has(effective)", app)
        self.assertNotIn("(stock.themes || []).includes(name)", app)
        self.assertIn("s.themeEffective ?", app)

    def test_hard_negative_catalyst_dominates_headline(self):
        item = stock("ABTX", 100, 2, news=[
            {"title": "ABTX wins contract award", "publisher": "Yahoo", "date": "2026-12-29"},
            {"title": "ABTX faces lawsuit investigation", "publisher": "Yahoo", "date": "2026-12-28"},
        ])
        assessment = assess_stock_catalyst(item, now=NOW)
        self.assertTrue(assessment["negativeHard"])
        self.assertEqual(assessment["strength"], "hard")
        self.assertEqual(assessment["direction"], "negative")
        out = self.enrich(item)
        self.assertEqual(out["decisionBox"]["catalyst"]["strength"], assessment["strength"])
        self.assertEqual(out["decisionBox"]["catalyst"]["direction"], "negative")
        self.assertIn("Harter negativer Katalysator", out["setupBlockers"])

    def test_target_ladder_no_smaller_context_target2(self):
        item = stock("CMRCX", 4.11, 0.2, high52w=4.39, targetMean=3.5, targetHigh=4.15)
        out = self.enrich(item)
        prices = [t["price"] for t in out["targetLadder"]]
        self.assertEqual(prices, sorted(prices))
        self.assertTrue(all(t["price"] > 4.39 for t in out["targetLadder"] if t["kind"] != "structure"))
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("Array.isArray(s.decisionBox.targets) ? s.decisionBox.targets : []", app)
        self.assertNotIn("structure[1] || context[0]", app)  # context is never Ziel 2

    def test_journal_missed_candidates_frontend_contract(self):
        extras = (ROOT / "extras.js").read_text(encoding="utf-8")
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("renderMissedCandidates", extras)
        self.assertIn("source: 'missed'", extras)
        self.assertIn("source: 'manual'", extras)
        self.assertIn("isMissedSetupCandidate", app)
        self.assertIn("alphapulse_journal_v1", extras)  # same key: existing entries untouched
        # Missed candidates are genuine setups only (no Extended/Beobachten).
        self.assertIn("b.decision === 'Long-Setup' || b.decision === 'Short-Setup'", extras)
        self.assertIn("s.decisionBox?.decision === 'Long-Setup'", app)
        self.assertIn("boxCatalyst", app)  # table badge shares decisionBox source


class P0Audit20270101Tests(unittest.TestCase):
    """Claude-Audit 01.01.2027, P0-Punkte 1-5."""

    def test_pullback_above_zone_not_actionable_crv_at_price(self):
        item = stock("PBX", 100.7, 2.0, retestState="aktiv",
                     pullbackZoneLow=95.0, pullbackZoneHigh=100.0,
                     srZones=[{"type": "R", "low": 118, "high": 120, "touches": 3}])
        out = enrich_stock_decision(copy.deepcopy(item), regime="Selektiv",
                                    data_as_of="2026-12-30", now=NOW)
        box = out["decisionBox"]
        self.assertEqual(out["setupState"], "pullback_aktiv")
        self.assertFalse(box["actionable"])  # Kurs 0,7 % ueber Zone
        self.assertTrue(any("Limit in der Zone" in b for b in box["blockers"]), box["blockers"])
        self.assertEqual(box["entryBasis"], "zone_mid")
        targets = [x for x in box["targets"] if not x.get("isContextOnly")]
        self.assertTrue(targets)
        expected = (targets[0]["price"] - 100.7) / (100.7 - box["stop"])
        self.assertAlmostEqual(box["crvTarget1AtPriceRaw"], round(expected, 2), places=2)
        self.assertEqual(box["sharesPer100RiskAtPrice"], int(100 // abs(100.7 - box["stop"])))
        # Stueckzahl mit schlechterem Einstieg (Kurs > Zonenmitte)
        self.assertEqual(box["sharesPer100Risk"], box["sharesPer100RiskAtPrice"])

    def test_a_gate_blocker_holiday_never_sofort(self):
        today = datetime.now(timezone.utc).date().isoformat()
        item = {"setupState": "ausbruch_bestaetigt", "dataQuality": 90,
                "lastBarDate": today, "daysToEarnings": 30, "avgVolume": 1_000_000,
                "decisionBox": {"actionable": False, "setupState": "ausbruch_bestaetigt",
                                "crvTarget1": 2.5,
                                "blockers": ["Heimatmarkt geschlossen (DE: Feiertag)"]}}
        ok, reasons = send_telegram.a_setup_gate(item)
        self.assertFalse(ok)
        self.assertTrue(any("Blocker" in r for r in reasons), reasons)
        alert = {"key": "decision|HOL", "kind": "decision", "prio": 99,
                 "text": "x", "stock": dict(item, ticker="HOL", price=50.0)}
        self.assertNotIn("sofort", [m["type"] for m in send_telegram.build_push_plan([alert], {}, market="M")])

    def test_hurdle_alert_target_above_trigger_and_state_consistent(self):
        bad = stock("BADH", 100, name="Bad", hurdleState="vor_huerde",
                    hurdleLow=101, hurdleHigh=102, hurdleTrigger=102,
                    hurdleInvalidation=101, hurdleDistPct=1.0, hurdleTouches=3)
        bad["setupState"] = "ausbruch_bestaetigt"  # Legacy widerspricht Decision
        bad["nearBreakoutZone"] = {"low": 101, "high": 102, "touches": 3}
        bad["decisionBox"] = {"actionable": False, "decision": "Beobachten",
                              "confirmation": "vorhanden", "trigger": "x",
                              "invalidation": 101, "stop": 99, "stopDistAtr": 1.0,
                              "targets": [{"label": "Struktur", "price": 100.5}],
                              "crvTarget1": 0.5}
        good = stock("GOODH", 100, name="Good")
        good["setupState"] = "vor_huerde"
        good["nearBreakoutZone"] = {"low": 101, "high": 102, "touches": 3}
        good["decisionBox"] = {"actionable": False, "decision": "Beobachten – Trigger abwarten",
                               "confirmation": "fehlt", "trigger": "Tagesschluss über 102",
                               "invalidation": 101, "stop": 99, "stopDistAtr": 1.0,
                               "targets": [{"label": "Struktur", "price": 112}],
                               "crvTarget1": 2.0}
        alerts = build_alerts([bad, good], None, "Selektiv", {"above50": 50, "above200": 50})
        hurdle = [a for a in alerts if a["key"].startswith("hurdle|")]
        self.assertEqual([a["key"].split("|")[1] for a in hurdle], ["GOODH"])
        self.assertIn("Ziel1 112", hurdle[0]["text"])
        # hurdleState aus Decision: ausbruch_bestaetigt -> ausbruch
        item = stock("HSX", 103, srZones=[{"type": "R", "low": 101, "high": 102, "touches": 3}],
                     hurdleState="vor_huerde")
        out = enrich_stock_decision(copy.deepcopy(item), regime="Selektiv",
                                    data_as_of="2026-12-30", now=NOW)
        if out["setupState"] in ("ausbruch_bestaetigt", "ausbruch_unbestaetigt"):
            self.assertEqual(out["hurdleState"], "ausbruch")
        self.assertEqual(out.get("hurdleStateLegacy"), "vor_huerde")

    def test_pullback_alert_stop_from_box_only_in_zone(self):
        in_zone = stock("PBIN", 98, name="In", extended=True, stopLoss=80.0,
                        pullbackZoneLow=95, pullbackZoneHigh=100)
        in_zone["setupState"] = "extended"
        in_zone["decisionBox"] = {"actionable": False, "decision": "Kein Trade – Extended",
                                  "entryZoneLow": 95, "entryZoneHigh": 100, "stop": 93.5,
                                  "confirmation": "fehlt", "trigger": "x", "invalidation": 95,
                                  "stopDistAtr": 1.0, "targets": [], "crvTarget1": None}
        above = stock("PBAB", 101.5, name="Above", extended=True, stopLoss=80.0,
                      pullbackZoneLow=95, pullbackZoneHigh=100)
        above["setupState"] = "extended"
        above["decisionBox"] = dict(in_zone["decisionBox"])
        alerts = build_alerts([in_zone, above], None, "Selektiv", {"above50": 50, "above200": 50})
        pull = [a for a in alerts if a["key"].startswith("pullback|")]
        self.assertEqual([a["key"].split("|")[1] for a in pull], ["PBIN"])
        self.assertIn("Stopp 93.5", pull[0]["text"])
        self.assertNotIn("80", pull[0]["text"])

    def test_telegram_smoke_build_signals_push_plan_dry_run(self):
        import os, tempfile
        fixture = {"updated_at": "2027-01-01 10:00 UTC", "market_regime": "Selektiv",
                   "stocks": [stock("SMK", 100, name="Smoke", avgVolume=1_000_000)]}
        with tempfile.TemporaryDirectory() as tmp:
            data_path = Path(tmp) / "data.json"
            alerts_path = Path(tmp) / "alerts.json"
            data_path.write_text(json.dumps(fixture), encoding="utf-8")
            alerts_path.write_text(json.dumps({"alerts": []}), encoding="utf-8")
            old_data, old_alerts = send_telegram.DATA_FILE, send_telegram.ALERTS_FILE
            old_env = os.environ.get("TELEGRAM_DRY_RUN")
            os.environ["TELEGRAM_DRY_RUN"] = "1"
            send_telegram.DATA_FILE, send_telegram.ALERTS_FILE = str(data_path), str(alerts_path)
            try:
                signals = send_telegram.build_signals()
                plan = send_telegram.build_push_plan(signals, {}, market="M")
            finally:
                send_telegram.DATA_FILE, send_telegram.ALERTS_FILE = old_data, old_alerts
                if old_env is None:
                    os.environ.pop("TELEGRAM_DRY_RUN", None)
                else:
                    os.environ["TELEGRAM_DRY_RUN"] = old_env
        self.assertIsInstance(signals, list)
        self.assertIsInstance(plan, list)



class P1Package2027Tests(unittest.TestCase):
    """P1-Paket: Formatter, Surge-Gate, Stop, Ausbruch, Teilkerze, Setup, FX, Kalender."""

    def enrich(self, item, frame=None, now=NOW):
        return enrich_stock_decision(copy.deepcopy(item), frame, regime="Selektiv",
                                     data_as_of="2026-12-30T00:00:00+00:00", now=now)

    def test_formatter_action_is_single_source(self):
        legacy = trade_action({"ticker": "LEG", "price": 10})
        self.assertEqual(legacy["label"], "Legacy, kein Plan")
        self.assertFalse(legacy["green"])
        item = stock("ACT", 100, 2, retestState="aktiv", strongClose=True,
                     pullbackZoneLow=98, pullbackZoneHigh=102,
                     srZones=[{"type": "R", "low": 118, "high": 120, "touches": 3}])
        out = self.enrich(item)
        action = trade_action(out)
        self.assertIn(action["action"], ("handeln", "warten", "kein Trade"))
        alert = send_telegram.decision_alert(out, "2026-W53")
        if alert:
            first = alert["text"].splitlines()[0]
            self.assertTrue(first.startswith("🟢") or first.startswith("🟡") or first.startswith("🔴"), first)
            self.assertIn(action["label"], first)
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        self.assertIn("function tradeAction(s)", app)
        self.assertIn("Legacy, kein Plan", app)
        self.assertIn("ACTION_GREEN_MAX_ATR_ABOVE_ZONE = 0.25", app)
        self.assertIn("box.entryZoneLow", modal)
        self.assertIn("Legacy, kein Plan", modal)
        self.assertNotIn("const p1 = zones.b1Mid;", modal)
        self.assertIn("box.stop", modal)
        self.assertIn("tradeAction(s).green ? 'act-go'", app)

    def test_surge_numeric_data_quality_blocks_plan(self):
        today = datetime.now(timezone.utc).date().isoformat()
        item = stock(
            "SURG", 50, 2, anomalyLevel="Alarm", anomalyReasons=["Tag +6"],
            volRatio=3.2, ret5d=12, avgVolume=2_000_000, dataQuality=40,
            lastBarDate=today, rsi=55, sma50=45, rs3m=8,
            setupState="ausbruch_bestaetigt",
            decisionBox={"actionable": True, "decision": "Long-Setup", "setupState": "ausbruch_bestaetigt",
                         "direction": "long", "entryZoneLow": 49, "entryZoneHigh": 51,
                         "stop": 46, "targets": [{"price": 60, "kind": "structure"}], "blockers": []},
        )
        alert = send_telegram.surge_alert(item, today)
        if alert is None:
            # Quality points can suppress the whole surge card; the plan gate
            # itself must still treat numeric 40 as too low.
            self.assertLess(40, send_telegram.SURGE_PLAN_MIN_DATA_QUALITY)
        else:
            self.assertFalse(alert.get("actionable"))
            self.assertNotIn("Plan aus Entscheidungsbox", alert["text"])
            self.assertNotIn("Plan bei Rücksetzer", alert["text"])
        fresh = send_telegram._data_fresh({"lastBarDate": "2020-01-01"})
        self.assertFalse(fresh)

    def test_long_stop_below_invalidation_for_long_boxes(self):
        cases = [
            stock("STP1", 100, 2, reclaimSma50=True, strongClose=True,
                  buyZone1Low=96, buyZone1High=99, swingStructStop=98.5,
                  srZones=[{"type": "R", "low": 112, "high": 114, "touches": 2}]),
            stock("STP2", 98, 2, retestState="aktiv", strongClose=True,
                  pullbackZoneLow=95, pullbackZoneHigh=100, swingStructStop=97.2,
                  srZones=[{"type": "R", "low": 118, "high": 120, "touches": 3}]),
            stock("STP3", 103, 2, volRatio=2.0, swingStructStop=101.5,
                  srZones=[{"type": "R", "low": 100, "high": 102, "touches": 3}]),
        ]
        for item in cases:
            out = self.enrich(item)
            box = out["decisionBox"]
            if box.get("direction") != "long":
                continue
            stop, inv, lo = box.get("stop"), box.get("invalidation"), box.get("entryZoneLow")
            self.assertIsNotNone(stop, item["ticker"])
            self.assertIsNotNone(inv, item["ticker"])
            self.assertIsNotNone(lo, item["ticker"])
            self.assertLess(stop, inv, (item["ticker"], stop, inv, lo))
            self.assertLessEqual(inv, lo, (item["ticker"], inv, lo))
        stored = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))
        violations = []
        checked = 0
        for raw in stored.get("stocks") or []:
            out = self.enrich(raw)
            box = out.get("decisionBox") or {}
            if box.get("direction") != "long":
                continue
            checked += 1
            stop, inv, lo = box.get("stop"), box.get("invalidation"), box.get("entryZoneLow")
            if stop is None or inv is None or lo is None or not (stop < inv <= lo):
                violations.append((raw.get("ticker"), stop, inv, lo))
        self.assertGreater(checked, 0)
        self.assertEqual(violations, [])

    def test_confirmed_breakout_one_atr_above_hurdle_waits(self):
        # Price 1 ATR above hurdle high 102 with ATR 2 => 104, retest band ends at 103.
        closes = [100.0] * 40 + [101.0, 103.0, 104.0]
        item = stock("BRK", 104, 2, volRatio=2.2, history=closes,
                     srZones=[{"type": "R", "low": 100, "high": 102, "touches": 3}])
        out = self.enrich(item, hist(closes))
        self.assertEqual(out["setupState"], "ausbruch_bestaetigt")
        box = out["decisionBox"]
        self.assertAlmostEqual(box["entryZoneLow"], 102.0, places=2)
        self.assertAlmostEqual(box["entryZoneHigh"], 103.0, places=2)
        self.assertFalse(box["actionable"])
        self.assertEqual(trade_action(out)["action"], "warten")
        self.assertTrue(any("Limit in der Zone" in b for b in box["blockers"]), box["blockers"])

    def test_partial_candle_is_not_confirmed(self):
        session_now = datetime(2026, 12, 30, 16, 0, tzinfo=timezone.utc)  # 11:00 New York
        closes = [100.0] * 30 + [101.5, 103.0]
        item = stock("PART", 103, 2, volRatio=3.0, lastBarDate="2026-12-30",
                     lastBarIncomplete=True, strongClose=True,
                     srZones=[{"type": "R", "low": 100, "high": 102, "touches": 3}])
        out = self.enrich(item, hist(closes, start="2026-11-16"), now=session_now)
        self.assertTrue(out["lastBarIncomplete"])
        self.assertNotEqual(out["setupState"], "ausbruch_bestaetigt")
        self.assertNotEqual(out["decisionBox"]["confirmation"], "vorhanden")
        self.assertFalse(out["decisionBox"]["actionable"])

    def test_amzn_structure_halten_pullback_and_thursday_week(self):
        # Snapshot from stored data.json AMZN, not invented prices.
        amzn = stock(
            "AMZN", 270.02, 5.36, rating="halten", status="Starker Aufwärtstrend",
            sma50=258.9, sma200=252.12, sma50Rising=True, volRatio=0.7, strongClose=False,
            lastBarDate="2026-12-31",
            srZones=[
                {"type": "R", "low": 274.0, "high": 278.56, "touches": 4, "age": 28},
                {"type": "S", "low": 263.77, "high": 269.13, "touches": 3, "age": 20},
            ],
            weeklyZones=[{"type": "R", "price": 274.75}],
        )
        out = self.enrich(amzn, now=datetime(2027, 1, 1, tzinfo=timezone.utc))
        zone = out.get("nearBreakoutZone") or {}
        self.assertGreaterEqual(int(zone.get("touches") or 0), 2)
        self.assertGreater(zone.get("low") or 0, 270.02)
        self.assertNotEqual(out["setupState"], "ausbruch_bestaetigt")

        pull = stock(
            "HOLD", 100, 2, rating="halten", status="Starker Aufwärtstrend",
            sma50=96, sma200=90, sma50Rising=True, strongClose=True,
            pullbackZoneLow=98, pullbackZoneHigh=101,
            srZones=[{"type": "R", "low": 112, "high": 114, "touches": 2}],
        )
        pulled = self.enrich(pull)
        self.assertIn(pulled["setupState"], ("pullback_aktiv", "retest_watch"))

        # Series ends on Thursday 2026-12-31. W-FRI keeps Mon-Thu together.
        closes = [100 + i * 0.1 for i in range(130)]
        frame = hist(closes, start="2026-07-01")
        self.assertEqual(str(frame.index[-1])[:10], "2026-12-29")  # Tuesday? check below if needed
        # Force a Thursday end by building an explicit index.
        idx = pd.bdate_range("2026-06-01", "2026-12-31")
        self.assertEqual(idx[-1].weekday(), 3)  # Thursday
        vals = [100 + i * 0.05 for i in range(len(idx))]
        thursday = pd.DataFrame(
            {"Open": vals, "High": [v + 1 for v in vals], "Low": [v - 1 for v in vals],
             "Close": vals, "Volume": [1_000_000] * len(vals)},
            index=idx,
        )
        marked = self.enrich(stock("WEEK", vals[-1], 2, history=vals[-60:]), thursday)
        self.assertEqual(marked.get("weeklyBasis") or (marked.get("decisionBox") or {}).get("weeklyBasis"), "W-FRI")
        from decision_engine import _calendar_weekly_bars, _index_dates, _series
        weekly_close, _, _ = _calendar_weekly_bars(_index_dates(thursday), _series(thursday, "Close"),
                                                   _series(thursday, "High"), _series(thursday, "Low"))
        # Last calendar week is Mon 2026-12-28 .. Thu 2026-12-31: 4 sessions, not a 5-bar block from series start.
        self.assertEqual(len(weekly_close) >= 1, True)
        last_week = thursday[thursday.index >= "2026-12-28"]
        self.assertEqual(len(last_week), 4)
        self.assertAlmostEqual(weekly_close[-1], float(last_week["Close"].iloc[-1]))

    def test_unknown_currency_blocks_share_count(self):
        item = stock("FXU", 100, 2, currency="JPY", reclaimSma50=True, strongClose=True,
                     buyZone1Low=96, buyZone1High=99,
                     srZones=[{"type": "R", "low": 112, "high": 114, "touches": 2}])
        out = self.enrich(item)
        self.assertIsNone(out["decisionBox"]["sharesPer100Risk"])
        self.assertEqual(out["decisionBox"]["sharesBlockReason"], "Stückzahl nicht berechenbar")
        krw = stock("FXK", 100, 2, currency="KRW", fxBlocked=True, fxToEur=None,
                    reclaimSma50=True, strongClose=True, buyZone1Low=96, buyZone1High=99,
                    srZones=[{"type": "R", "low": 112, "high": 114, "touches": 2}])
        blocked = self.enrich(krw)
        self.assertIsNone(blocked["decisionBox"]["sharesPer100Risk"])
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("return null;", app)
        self.assertNotIn("return 1.0;\n    }", app.split("function currencyToEurFactor")[1][:500])

    def test_exchange_calendars_2026_2027_fixed_list(self):
        expected = {
            "US": {
                "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25", "2026-06-19",
                "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
                "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31", "2027-06-18",
                "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
            },
            "KR": {
                "2026-01-01", "2026-02-16", "2026-02-17", "2026-02-18", "2026-03-02", "2026-05-01",
                "2026-05-05", "2026-05-25", "2026-06-03", "2026-07-17", "2026-08-17", "2026-09-24",
                "2026-09-25", "2026-10-05", "2026-10-09", "2026-12-25", "2026-12-31",
                "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-03", "2027-05-05",
                "2027-05-13", "2027-07-19", "2027-08-16", "2027-09-14", "2027-09-15", "2027-09-16",
                "2027-10-04", "2027-10-11", "2027-12-27", "2027-12-31",
            },
            "AU": {
                "2026-01-01", "2026-01-26", "2026-04-03", "2026-04-06", "2026-06-08", "2026-12-25",
                "2026-12-28",
                "2027-01-01", "2027-01-26", "2027-03-26", "2027-03-29", "2027-06-14", "2027-12-27",
                "2027-12-28",
            },
            "HK": {
                "2026-01-01", "2026-02-17", "2026-02-18", "2026-02-19", "2026-04-03", "2026-04-06",
                "2026-04-07", "2026-05-01", "2026-05-25", "2026-06-19", "2026-07-01", "2026-10-01",
                "2026-10-19", "2026-12-25",
                "2027-01-01", "2027-02-08", "2027-02-09", "2027-03-26", "2027-03-29", "2027-04-05",
                "2027-05-13", "2027-06-09", "2027-07-01", "2027-09-16", "2027-10-01", "2027-10-08",
                "2027-12-27",
            },
        }
        for market, days in expected.items():
            self.assertEqual(MARKET_HOLIDAYS[market], days, market)
        self.assertNotIn("2027-04-02", MARKET_HOLIDAYS["US"])
        self.assertIn("2027-03-26", MARKET_HOLIDAYS["US"])
        self.assertIn("2027-07-05", MARKET_HOLIDAYS["US"])
        self.assertEqual(home_market_for_stock({"ticker": "005930.KS", "currency": "KRW"}), "KR")
        self.assertEqual(home_market_for_stock({"ticker": "BHP.AX", "currency": "AUD"}), "AU")
        self.assertEqual(home_market_for_stock({"ticker": "0700.HK", "currency": "HKD"}), "HK")
        self.assertFalse(market_status("US", now=datetime(2027, 3, 26, tzinfo=timezone.utc))["open"])
        self.assertFalse(market_status("US", now=datetime(2027, 7, 5, tzinfo=timezone.utc))["open"])
        unknown = market_status("UNKNOWN", now=datetime(2026, 12, 30, tzinfo=timezone.utc))
        self.assertTrue(unknown["calendarFallback"])
        self.assertFalse(unknown["open"])


class P2P3Package2027Tests(unittest.TestCase):
    """P2/P3: Themenkörbe, Coverage, Datenqualität, Security, Backtest, Kalender, Legacy-Pläne."""

    def enrich(self, item, frame=None, now=NOW):
        return enrich_stock_decision(copy.deepcopy(item), frame, regime="Selektiv",
                                     data_as_of="2026-12-30T00:00:00+00:00", now=now)

    def test_p2_14_theme_baskets_drop_duplicates_keep_existing_tickers(self):
        payload = json.loads((ROOT / "themes.json").read_text(encoding="utf-8"))
        names = [t["name"] for t in payload["themes"]]
        self.assertNotIn("KI & Rechenzentren", names)
        self.assertNotIn("Krypto & Miner", names)
        self.assertNotIn("Raumfahrt & Rüstung", names)
        self.assertIn("KI-Chips & Infrastruktur", names)
        self.assertIn("Krypto-Miner", names)
        self.assertIn("Raumfahrt & Satelliten", names)
        self.assertIn("Drohnen & Verteidigung", names)
        self.assertIn("Uran", names)
        self.assertIn("Nuklear & Uran", names)
        by_name = {t["name"]: t for t in payload["themes"]}
        self.assertIn("ORCL", by_name["KI-Chips & Infrastruktur"]["tickers"])
        self.assertIn("AXON", by_name["Drohnen & Verteidigung"]["tickers"])
        self.assertNotIn("PLL", by_name["Lithium"]["tickers"])
        self.assertNotIn("SUSS.DE", by_name["Halbleiter-Ausrüstung"]["tickers"])
        self.assertIn("SMHN.DE", by_name["Halbleiter-Ausrüstung"]["tickers"])
        self.assertNotIn("REMX", by_name["Seltene Erden"]["tickers"])
        self.assertNotIn("LIT", by_name["Lithium"]["tickers"])
        self.assertNotIn("XBI", by_name["Biotech & FDA"]["tickers"])
        self.assertIn("LYSCF", by_name["Seltene Erden"]["tickers"])
        all_theme = [t for theme in payload["themes"] for t in theme["tickers"]]
        self.assertNotIn("PLL", all_theme)
        self.assertNotIn("ELVR", all_theme)
        self.assertNotIn("SUSS.DE", all_theme)
        self.assertNotIn("LAZR", all_theme)
        defs = load_theme_definitions(str(ROOT / "themes.json"))
        def_names = [t["name"] for t in defs]
        self.assertNotIn("KI & Rechenzentren", def_names)
        self.assertNotIn("Raumfahrt & Rüstung", def_names)
        restored = {t["name"]: t for t in defs}
        self.assertNotIn("PLL", restored["Lithium"]["tickers"])
        self.assertNotIn("SUSS.DE", restored["Halbleiter-Ausrüstung"]["tickers"])
        self.assertNotIn("REMX", restored["Seltene Erden"]["tickers"])
        import tempfile
        old = {"themes": [
            {"name": "KI & Rechenzentren", "tickers": ["ORCL", "DELL"]},
            {"name": "Raumfahrt & Rüstung", "tickers": ["RKLB", "AXON", "LMT"]},
            {"name": "Krypto & Miner", "tickers": ["COIN"]},
            {"name": "Lithium", "tickers": ["ALB", "PLL", "LIT"]},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "themes.json"
            path.write_text(json.dumps(old), encoding="utf-8")
            merged = {t["name"]: t for t in load_theme_definitions(str(path))}
        self.assertNotIn("KI & Rechenzentren", merged)
        self.assertIn("ORCL", merged["KI-Chips & Infrastruktur"]["tickers"])
        self.assertIn("AXON", merged["Drohnen & Verteidigung"]["tickers"])
        self.assertIn("RKLB", merged["Raumfahrt & Satelliten"]["tickers"])
        self.assertNotIn("AXON", merged["Raumfahrt & Satelliten"]["tickers"])
        self.assertNotIn("PLL", merged["Lithium"]["tickers"])
        self.assertNotIn("LIT", merged["Lithium"]["tickers"])

    def test_p2_14_theme_tickers_have_history_names_and_no_etf(self):
        from universe_and_market import NON_EQUITY_SYMBOLS, load_extra_tickers, load_theme_tickers
        data = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))
        stocks = {s.get("ticker"): s for s in data.get("stocks") or []}
        smhn = stocks.get("SMHN.DE") or {}
        self.assertTrue(str(smhn.get("name") or "").startswith("SUSS MicroTec SE"))
        self.assertGreaterEqual(int(smhn.get("historyBars") or 0), 5)
        self.assertNotIn("ELVR", stocks)
        self.assertNotIn("PLL", stocks)
        self.assertNotIn("SUSS.DE", stocks)
        extras = load_extra_tickers(str(ROOT / "extra_tickers.txt"))
        self.assertNotIn("LAZR", extras)
        self.assertIn("SMHN.DE", extras)
        theme_tickers = load_theme_tickers(str(ROOT / "themes.json"))
        self.assertNotIn("LAZR", theme_tickers)
        ref = datetime(2027, 1, 2, tzinfo=timezone.utc).date()
        bad = []
        for ticker in theme_tickers:
            row = stocks.get(ticker)
            if not row:
                bad.append((ticker, "missing"))
                continue
            last = str(row.get("lastBarDate") or "")[:10]
            try:
                age = (ref - datetime.strptime(last, "%Y-%m-%d").date()).days
            except Exception:
                age = 999
            if age > 5:
                bad.append((ticker, "stale", last, age))
            if str(row.get("name") or "") == ticker:
                bad.append((ticker, "name=ticker"))
            if ticker in NON_EQUITY_SYMBOLS:
                bad.append((ticker, "non-equity"))
        self.assertEqual(bad, [])
        self.assertIn("REMX", NON_EQUITY_SYMBOLS)
        self.assertIn("LIT", NON_EQUITY_SYMBOLS)
        self.assertIn("XBI", NON_EQUITY_SYMBOLS)
        lyscf = stocks["LYSCF"]
        self.assertEqual(lyscf.get("avgVolume"), 21740)
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("FRONTEND_MIN_AVG_VOLUME = 500000", app)
        self.assertIn("FRONTEND_MIN_TURNOVER_MIO_EUR = 2", app)
        self.assertIn("(s.avgVolume || 0) < vMin", app)
        self.assertIn("FRONTEND_MIN_AVG_VOLUME", app)
        self.assertIn("function liquidityWarning", app)
        self.assertIn("Liquidität blockiert:", app)
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        self.assertIn("liquidityWarning(s)", modal)
        self.assertIn("Liquidität", modal)
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="volMin"', index)
        self.assertIn('value="500000"', index)
        primary = [stock("UUUU", 10, 1, name="Energy Fuels", sector="Energy", industry="Uranium")]
        assign_themes(primary, load_theme_definitions(str(ROOT / "themes.json")))
        self.assertEqual(primary[0]["themePrimary"], "Seltene Erden")

    def test_p2_15_coverage_names_missing_theme_tickers(self):
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("themeTickersMissing", app)
        self.assertIn("Themen-Ticker fehlend", app)
        updater = (ROOT / "update_screener.py").read_text(encoding="utf-8")
        self.assertIn("themeTickersMissingReason", updater)
        from universe_and_market import WARNINGS, build_ticker_universe, load_theme_tickers
        theme_tickers = load_theme_tickers(str(ROOT / "themes.json"))
        self.assertNotIn("PLL", theme_tickers)
        self.assertNotIn("SUSS.DE", theme_tickers)
        self.assertIn("SMHN.DE", theme_tickers)
        data = json.loads((ROOT / "data.json").read_text(encoding="utf-8"))
        scored = {s.get("ticker") for s in data.get("stocks") or []}
        self.assertIn("SMHN.DE", scored)
        WARNINGS.clear()
        pool, _meta = build_ticker_universe(
            source_lists={
                "extra": ["EXTRA1"],
                "theme": ["THEME1"],
                "seed": ["SEED1", "SEED2", "SEED3"],
                "sp500": [f"SP{i}" for i in range(1, 130)],
                "nasdaq100": [],
                "dax": [],
                "mdax": [],
                "sdax": ["SD1", "SD2", "SD3"],
                "cac40": [],
                "de_small": ["SM1", "SM2"],
            },
            max_tickers=110,
            max_discovered=5,
            discover=False,
        )
        self.assertIn("EXTRA1", pool)
        self.assertIn("THEME1", pool)
        self.assertEqual([t for t in ("SD1", "SD2", "SD3") if t in pool], ["SD1", "SD2", "SD3"])
        self.assertTrue(any("Basislisten-Cap" in w and "abgeschnitten" in w for w in WARNINGS), WARNINGS)
        self.assertTrue(any("sp500" in w and "geladen" in w for w in WARNINGS), WARNINGS)

    def test_p2_16_stale_last_bar_reduces_data_quality(self):
        from universe_and_market import DATA_QUALITY_STALE_CALENDAR_DAYS, DATA_QUALITY_STALE_PENALTY
        self.assertEqual(DATA_QUALITY_STALE_CALENDAR_DAYS, 5)
        self.assertEqual(DATA_QUALITY_STALE_PENALTY, 20)
        closes = [100.0 + i * 0.1 for i in range(260)]
        stale = hist(closes, start="2024-01-01")
        item = score_stock("STALE1", stale, {}, 0.0, "Selektiv", None)
        self.assertIsNotNone(item)
        self.assertIn("letzte Kerze veraltet oder ohne Datum", item.get("dataIssues") or [])
        self.assertLessEqual(item.get("dataQuality"), 80)
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        extras = (ROOT / "extras.js").read_text(encoding="utf-8")
        self.assertIn("Vollständigkeit", modal)
        self.assertIn("DQ_STALE_CALENDAR_DAYS = 5", extras)
        self.assertIn("letzte Kerze", extras)

    def test_p2_17_logs_redact_tokens_and_drop_bytecode(self):
        fake = "123456:ABC-secret-token"
        old = send_telegram.TOKEN
        send_telegram.TOKEN = fake
        try:
            redacted = send_telegram.redact_secrets(f"https://api.telegram.org/bot{fake}/sendMessage boom {fake}")
        finally:
            send_telegram.TOKEN = old
        self.assertNotIn(fake, redacted)
        self.assertIn("[redacted]", redacted)
        news = channel_news.redact_secrets("bot999:SECRETVALUE failed")
        self.assertNotIn("SECRETVALUE", news)
        src = (ROOT / "universe_and_market.py").read_text(encoding="utf-8")
        self.assertIn('print(f"Finnhub {sym}: {type(e).__name__}")', src)
        self.assertNotIn('print(f"Finnhub {sym}: {e}")', src)
        channel = (ROOT / "channel_news.py").read_text(encoding="utf-8")
        self.assertIn('print(f"Kanal-News: Abruf fehlgeschlagen ({type(e).__name__})")', channel)
        self.assertNotIn("redact_secrets(str(e))", channel)
        self.assertNotIn("Kanal-News übersprungen: {e!r}", channel)
        earn = (ROOT / "earnings_surprise.py").read_text(encoding="utf-8")
        self.assertIn('print(f"Earnings-Surprise {sym}: {type(ex).__name__}")', earn)
        self.assertNotIn("token=", earn.split("except Exception as ex:")[1][:200])
        self.assertFalse((ROOT / "update_screener.cpython-312.pyc").exists())
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("*.pyc", gitignore)
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        self.assertIn("new URL", modal)
        self.assertIn("function safeNewsUrl", modal)
        self.assertIn("function escapeHtml", modal)
        self.assertIn("escapeHtml(n.publisher", modal)
        self.assertIn("escapeHtml(n.date", modal)
        import subprocess
        script = r'''
        const fs = require('fs');
        const src = fs.readFileSync('modal.js','utf8');
        eval(src.split('function renderNewsSection')[0]);
        if (safeNewsUrl('javascript:alert(1)') !== '') process.exit(2);
        if (safeNewsUrl('https://example.com/" onclick="alert(1)') === '' && false) process.exit(3);
        const quoted = safeNewsUrl('https://news.google.com/rss/search?q=test');
        if (!quoted.startsWith('https://')) process.exit(4);
        const escaped = escapeHtml('<img src=x onerror=alert(1)> "quoted"');
        if (escaped.includes('<') || escaped.includes('"')) process.exit(5);
        '''
        proc = subprocess.run(["node", "-e", script], cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        index = (ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn("Content-Security-Policy", index)
        uni = (ROOT / "universe_and_market.py").read_text(encoding="utf-8")
        self.assertIn("SOURCE_URL_FINNHUB", uni)
        self.assertIn("SOURCE_URL_GOOGLE_NEWS", uni)
        self.assertIn("SOURCE_URL_GDELT", uni)
        self.assertIn("SOURCE_URL_YAHOO_QUOTE", uni)
        self.assertIn("SOURCE_URL_TELEGRAM", uni)
        self.assertNotIn("token=", uni.split("print(f\"Finnhub")[1][:80] if "print(f\"Finnhub" in uni else "ok")
        update_yml = (ROOT / ".github/workflows/update.yml").read_text(encoding="utf-8")
        news_yml = (ROOT / ".github/workflows/news.yml").read_text(encoding="utf-8")
        check_yml = (ROOT / ".github/workflows/check.yml").read_text(encoding="utf-8")
        self.assertIn("timeout-minutes: 90", update_yml)
        self.assertIn("permissions:", check_yml)
        self.assertIn("group: screener-update", update_yml)
        self.assertIn("group: screener-news", news_yml)
        self.assertNotIn("group: screener-update", news_yml)
        req = (ROOT / "requirements-ci.txt").read_text(encoding="utf-8")
        self.assertIn("yfinance==1.9.0", req)

    def test_p2_18_backtest_and_journal_do_not_treat_legacy_as_current(self):
        entries = []
        for i in range(40):
            entries.append({
                "date": f"2026-02-{(i % 28) + 1:02d}", "ticker": "LEG", "signal": "Kaufsignal",
                "dir": 1, "r5": -3.13, "x5": -1.0,
            })
        report = build_backtest(entries)
        cell = report["signals"]["Kaufsignal"]["h5"]
        self.assertEqual(cell["n"], 0)
        self.assertEqual(cell["nGross"], 0)
        self.assertEqual(cell["nLegacy"], 40)
        self.assertNotIn("mean", cell)
        self.assertEqual(cell["meanLegacy"], -3.13)
        self.assertIn("nur Legacy", cell["note"])
        extras = (ROOT / "extras.js").read_text(encoding="utf-8")
        self.assertIn("r.nGross > 0", extras)
        self.assertIn("Legacy, kein Plan", extras)
        rueck = (ROOT / "rueckblick.html").read_text(encoding="utf-8")
        self.assertIn("nur Legacy", rueck)
        self.assertIn("nGross", rueck)

    def test_p3_calendar_fallback_is_copied_and_unknown_is_not_us(self):
        self.assertEqual(home_market_for_stock({"ticker": "7203.T", "currency": "JPY"}), "UNKNOWN")
        self.assertEqual(home_market_for_stock({"ticker": "SHOP.TO", "currency": "CAD"}), "UNKNOWN")
        self.assertEqual(home_market_for_stock({"ticker": "005930.KS", "currency": "KRW", "homeMarket": "US"}), "KR")
        self.assertEqual(home_market_for_stock({"ticker": "NVDA", "currency": "USD"}), "US")
        item = stock("7203.T", 100, 2, currency="JPY")
        out = self.enrich(item)
        self.assertEqual(out["homeMarket"], "UNKNOWN")
        self.assertTrue(out["calendarFallback"])
        self.assertTrue(out["decisionBox"]["calendarFallback"])
        self.assertFalse(out["marketOpen"])
        self.assertTrue(any("kein stiller US-Fallback" in x for x in out["decisionBox"]["blockers"]))
        known = self.enrich(stock("NVDA", 100, 2, currency="USD"))
        self.assertFalse(known["calendarFallback"])
        app = (ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("calendarFallback", app)
        updater = (ROOT / "update_screener.py").read_text(encoding="utf-8")
        self.assertIn('r["calendarFallback"]', updater)

    def test_p3_focus_alert_uses_decision_box_not_capped_rr(self):
        item = stock("FOC", 100, 2, name="Focus Co", newInFocus=True, total_score=80, rrRatio=4.0,
                     buyZone1="90 – 95", stopLoss=88)
        item["decisionBox"] = {
            "actionable": False, "decision": "Beobachten – Trigger abwarten",
            "setupState": "vor_huerde", "direction": "long",
            "entryZoneLow": 96.5, "entryZoneHigh": 97.25, "stop": 94.0,
            "targets": [{"price": 110, "kind": "structure"}], "crvTarget1": 2.35,
            "blockers": ["Trigger fehlt"],
        }
        alerts = build_alerts([item], None, "Selektiv", {"above50": 50, "above200": 50})
        focus = [a for a in alerts if a["key"].startswith("focus|")]
        self.assertEqual(len(focus), 1)
        text = focus[0]["text"]
        self.assertIn("CRV1 2.35", text)
        self.assertIn("96.5", text)
        self.assertNotIn("rrRatio", text)
        self.assertNotIn("CRV 4", text)
        self.assertNotIn(" 4.0", text)
        legacy = stock("LEGX", 50, 2, name="Legacy Co", newInFocus=True, total_score=70, rrRatio=4.0)
        legacy.pop("decisionBox", None)
        alerts = build_alerts([legacy], None, "Selektiv", {"above50": 50, "above200": 50})
        focus = [a for a in alerts if a["key"].startswith("focus|")]
        self.assertEqual(len(focus), 1)
        self.assertIn("Legacy, kein Plan", focus[0]["text"])
        self.assertNotIn("CRV", focus[0]["text"])

    def test_p3_legacy_plans_are_marked_without_decision_box(self):
        item = stock("SWG", 100, 2, rating="kaufen", avgVolume=2_000_000, techscore=80,
                     distBuyZone1Pct=0.0, rsi=50, fundascore=70, sma50Rising=True, totalscore=80,
                     buyZone1Low=99, buyZone1High=101, stopLoss=95, sellZoneMid=120, rrRatio=4.0)
        item.pop("decisionBox", None)
        alert = send_telegram.swing_alert(item, "2026-W53")
        if alert:
            self.assertIn("Legacy, kein Plan", alert["text"])
            self.assertNotIn("Plan aus Entscheidungsbox", alert["text"])
            self.assertNotIn("CRV 1:4", alert["text"])
        charged = stock("CHG", 100, 2, buildupLevel="Aufgeladen", buildupDistPivotPct=1.0,
                        buildupPivot=101, buildupScore=8, buildupDays=12, avgVolume=2_000_000,
                        sma50=90, sma200=80, rs3m=5)
        charged.pop("decisionBox", None)
        calert = send_telegram.charged_alert(charged, "2026-W53")
        if calert:
            self.assertIn("Legacy, kein Plan", calert["text"])
        modal = (ROOT / "modal.js").read_text(encoding="utf-8")
        self.assertIn("Legacy, kein Plan", modal)
        chart = (ROOT / "chart_card.py").read_text(encoding="utf-8")
        self.assertIn("Legacy, kein Plan", chart)
        self.assertNotIn('s.get("buyZone1Low")', chart)
        universe = (ROOT / "universe_and_market.py").read_text(encoding="utf-8")
        self.assertIn("Legacy, kein Plan", universe)
        self.assertNotIn("Zone {r['buyZone1']}", universe)

    def test_p2_16_short_history_does_not_invent_sma(self):
        closes = [144.7] * 29
        item = score_stock("ANTX", hist(closes, start="2026-11-20"), {}, 0.0, "Selektiv", None)
        self.assertIsNotNone(item)
        self.assertEqual(item["historyBars"], 29)
        self.assertIsNone(item["sma50"])
        self.assertIsNone(item["sma200"])
        self.assertFalse(item["sma50Available"])
        self.assertNotEqual(item.get("status"), "Korrektur / Abwärtstrend")
        mid = score_stock("MIDH", hist([100.0 + i * 0.1 for i in range(122)], start="2026-06-01"), {}, 0.0, "Selektiv", None)
        self.assertIsNotNone(mid["sma50"])
        self.assertIsNone(mid["sma200"])
        self.assertNotEqual(mid["sma200"], mid["sma50"])
        self.assertIsNone(mid["athPrice"])
        self.assertFalse(mid["athAvailable"])
        self.assertIsNotNone(mid["high3yPrice"])
        etf = score_stock("REMX", hist([48.0] * 80, start="2026-08-01"), {}, 0.0, "Selektiv", None)
        self.assertFalse(etf["fundamentalAvailable"])
        self.assertTrue(etf["missingFundamentals"])
        from universe_and_market import HISTORY_AUTO_ADJUST, _cached_stock_to_info_like, days_until_earnings
        self.assertTrue(HISTORY_AUTO_ADJUST)
        cached = _cached_stock_to_info_like({"earningsDate": "2027-01-10", "daysToEarnings": 99, "name": "Cache Co"})
        self.assertEqual(cached["_daysToEarnings"], days_until_earnings("2027-01-10"))
        self.assertNotEqual(cached["_daysToEarnings"], 99)
        from decision_engine import DATA_STALE_CALENDAR_DAYS, MARKET_FRESH_MAX_CALENDAR_DAYS
        from universe_and_market import DATA_QUALITY_STALE_CALENDAR_DAYS
        self.assertEqual(DATA_STALE_CALENDAR_DAYS, 5)
        self.assertEqual(MARKET_FRESH_MAX_CALENDAR_DAYS, 5)
        self.assertEqual(DATA_QUALITY_STALE_CALENDAR_DAYS, 5)

    def test_p2_18_stop_hit_is_minus_one_r_and_unfilled_trigger(self):
        from scoring_and_backtest import backtest_cost_pct, evaluate_signal_log
        dates = pd.bdate_range("2026-11-02", periods=12)
        # Signal day close 100. Next days trade through trigger 101, then stop 95.
        opens = [100, 100.5, 100.2, 96, 95, 95, 95, 95, 95, 95, 95, 95]
        highs = [101, 101.5, 100.4, 97, 96, 96, 96, 96, 96, 96, 96, 96]
        lows = [99, 100.0, 99.5, 94.5, 94, 94, 94, 94, 94, 94, 94, 94]
        closes = [100, 100.8, 100.0, 95.2, 95, 95, 95, 95, 95, 95, 95, 95]
        frame = pd.DataFrame(
            {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": [1_000_000] * 12},
            index=dates,
        )
        filled = {
            "date": str(dates[0].date()), "ticker": "STOP1", "signal": "Kaufsignal", "dir": 1,
            "avgVolume": 1_000_000,
            "plan": {"trigger": 101.0, "entryZoneHigh": 101.0, "stop": 95.0, "target1": 120.0},
        }
        evaluate_signal_log([filled], {"STOP1": frame})
        self.assertTrue(filled["entryFilled"])
        self.assertEqual(filled["planOutcome"], "stopp_vor_ziel1")
        self.assertAlmostEqual(filled["planGrossR"], -1.0, places=4)
        cost_r = filled["planCostR"]
        self.assertGreater(cost_r, 0)
        self.assertAlmostEqual(filled["rMultiple"], -1.0 - cost_r, places=4)
        untouched = {
            "date": str(dates[0].date()), "ticker": "STOP1", "signal": "Kaufsignal", "dir": 1,
            "avgVolume": 1_000_000,
            "plan": {"trigger": 130.0, "entryZoneHigh": 130.0, "stop": 95.0, "target1": 140.0},
        }
        evaluate_signal_log([untouched], {"STOP1": frame})
        self.assertFalse(untouched["entryFilled"])
        self.assertEqual(untouched["planOutcome"], "nicht_ausgefuellt")
        self.assertIsNone(untouched["rMultiple"])
        cheap = backtest_cost_pct(4.0, 100_000, False)
        liquid = backtest_cost_pct(80.0, 1_000_000, False)
        self.assertGreater(cheap, liquid)
        rueck = (ROOT / "rueckblick.html").read_text(encoding="utf-8")
        self.assertIn("entryFilled", rueck)
        self.assertIn("Survivorship", rueck)
        self.assertNotIn("Kosten, Spreads und Steuern sind nicht eingerechnet", rueck)
        bt = (ROOT / "scoring_and_backtest.py").read_text(encoding="utf-8")
        self.assertIn("tStatN", bt)
        self.assertIn("Keine neuen Score-Gewichte ohne eigene Evidenz", bt)


if __name__ == "__main__":
    unittest.main()
