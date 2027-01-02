from datetime import datetime, timezone

import json
import os
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
import time

from decision_engine import (
    DECISION_SCHEMA_VERSION,
    FX_MAX_AGE_CALENDAR_DAYS,
    assign_themes,
    build_data_freshness_by_market,
    compute_regime_marks,
    enrich_stock_decision,
    fetch_gex_proxies,
    home_market_for_stock,
    load_theme_definitions,
    market_status,
    validate_gex_proxy,
)
from scoring_and_backtest import (
    apply_piotroski,
    calibrate_scores,
    enrich_stock_scores_and_thesis,
    save_score_snapshot,
    update_signal_log,
)
from universe_and_market import (
    ALERTS_FILE,
    BENCHMARKS,
    FUNDAMENTAL_REFRESH_HOURS,
    INFO_WORKERS,
    SMALLCAP_CACHE_FILE,
    SMALLCAP_SCAN_REFRESH_HOURS,
    WARNINGS,
    _cached_stock_to_info_like,
    _load_json_file,
    _save_json_file,
    apply_previous_scan_diff,
    apply_reddit_signals,
    bench_for,
    build_alerts,
    build_anomaly_list,
    build_buildup_list,
    build_per_ticker_coverage,
    build_sector_radar,
    build_ticker_universe,
    compute_breadth,
    download_history_batches,
    enrich_top_candidates,
    evaluate_fast_regime,
    evaluate_market_regime,
    fetch_confirm_layer,
    fetch_intraday_layer,
    fetch_info_single,
    fetch_russell2000_list,
    fill_isins,
    hist_ret_3m,
    is_previous_data_fresh,
    load_extra_tickers,
    load_theme_tickers,
    load_previous_data,
    mark_dynamic_focus_list,
    score_stock,
    select_active_smallcaps,
    smallcap_cache_is_fresh,
    warn,
)


def _fx_reference(symbol, history_map, prev_data, prev_key, min_rate, fx_rates, currency):
    """Load one EUR FX pair with date and age. Never fall back silently."""
    hist = history_map.get(symbol)
    rate = None
    rate_date = None
    source = None
    age = None
    if hist is not None and "Close" in hist and len(hist["Close"].dropna()) > 0:
        series = hist["Close"].dropna()
        value = float(series.iloc[-1])
        if value > min_rate:
            rate = round(value, 4)
            rate_date = str(series.index[-1])[:10]
            source = symbol
            try:
                age = (datetime.now(timezone.utc).date() - datetime.strptime(rate_date, "%Y-%m-%d").date()).days
            except Exception:
                age = None
                warn(f"{symbol} Kursdatum nicht prüfbar")
            if age is not None and age > FX_MAX_AGE_CALENDAR_DAYS:
                warn(f"{symbol} Kursdatum {rate_date} ist {age} Kalendertage alt")
    if rate is None:
        prev = prev_data.get(prev_key) if isinstance(prev_data, dict) else None
        prev_meta = ((prev_data or {}).get("fxRates") or {}).get(currency) if isinstance(prev_data, dict) else None
        if isinstance(prev, (int, float)) and float(prev) > min_rate:
            rate = float(prev)
            source = "vorheriger Datenstand"
            rate_date = (prev_meta or {}).get("date") if isinstance(prev_meta, dict) else None
            warn(f"{symbol} fehlt: vorheriger {prev_key}={rate} nur mit Warnung übernommen")
        else:
            warn(f"{symbol} fehlt: {currency}-Stückzahl nicht berechenbar")
    fx_rates[currency] = {
        "pair": symbol, "rate": rate, "date": rate_date, "ageDays": age,
        "source": source, "blocked": rate is None,
    }
    return rate


def main():
    tickers, signal_meta = build_ticker_universe()
    prev_data = load_previous_data("data.json")
    prev_fresh = is_previous_data_fresh(prev_data, max_age_hours=FUNDAMENTAL_REFRESH_HOURS)
    prev_stocks = prev_data.get("stocks", []) if isinstance(prev_data, dict) else []
    prev_map = {s.get("ticker"): s for s in prev_stocks if isinstance(s, dict) and s.get("ticker")}

    tickers_set = set(tickers)
    sc_cached = smallcap_cache_is_fresh()
    if sc_cached is None:
        sc_candidates = [s for s in fetch_russell2000_list() if s not in tickers_set]
    else:
        sc_candidates = [s for s in sc_cached if s not in tickers_set]
    history_map = download_history_batches(tickers + sc_candidates)

    if sc_cached is None:
        sc_chosen = select_active_smallcaps(sc_candidates, history_map, signal_meta)
        cache = _load_json_file(SMALLCAP_CACHE_FILE)
        cache["chosen"] = sc_chosen
        cache["scan_updated"] = datetime.now(timezone.utc).isoformat()
        _save_json_file(SMALLCAP_CACHE_FILE, cache)
        print(f"Russell 2000: {len(sc_chosen)} aktive Small-Caps aus {len(sc_candidates)} Kandidaten gewählt")
    else:
        sc_chosen = [s for s in sc_candidates if s in history_map]
        print(f"Russell 2000: {len(sc_chosen)} Small-Caps aus Cache (Scan < {SMALLCAP_SCAN_REFRESH_HOURS}h alt)")
    for s in sc_candidates:
        if s not in sc_chosen:
            history_map.pop(s, None)
    smallcap_set = set(sc_chosen)
    tickers = tickers + sc_chosen
    print(f"Gültige Kursreihen geladen: {len(history_map)} / {len(tickers)}")
    if len(history_map) < 100:
        raise SystemExit("Zu wenige Kursreihen geladen – data.json wird NICHT überschrieben.")
    if len(history_map) < 0.6 * len(tickers):
        warn(f"Nur {len(history_map)} von {len(tickers)} Kursreihen geladen")
    if len(tickers) < 400:
        warn(f"Ticker-Universum ungewöhnlich klein: {len(tickers)}")

    fx_rates = {}
    eurusd_rate = _fx_reference("EURUSD=X", history_map, prev_data, "eur_usd", 0.5, fx_rates, "USD")
    eurhkd_rate = _fx_reference("EURHKD=X", history_map, prev_data, "eur_hkd", 1.0, fx_rates, "HKD")
    eurkrw_rate = _fx_reference("EURKRW=X", history_map, prev_data, "eur_krw", 100.0, fx_rates, "KRW")
    eursek_rate = _fx_reference("EURSEK=X", history_map, prev_data, "eur_sek", 1.0, fx_rates, "SEK")
    print(f"EUR/USD Referenzkurs: {eurusd_rate}")
    print(f"EUR/HKD Referenzkurs: {eurhkd_rate}")
    print(f"EUR/KRW Referenzkurs: {eurkrw_rate}")
    print(f"EUR/SEK Referenzkurs: {eursek_rate}")

    sp500_hist = history_map.get("^GSPC")
    if sp500_hist is None:
        warn("S&P-500-Referenz fehlt – Marktregime 'Neutral' angenommen")
    bench_rets = {}
    for _suf, (bsym, bname) in BENCHMARKS.items():
        r3 = hist_ret_3m(history_map.get(bsym))
        if r3 is not None:
            bench_rets[bsym] = r3
    mkt = evaluate_market_regime(sp500_hist)
    sp500_3m_ret = mkt["mom3m"]
    print(f"Markt-Ampel (^GSPC): {mkt['regime']} · 3M: {sp500_3m_ret}% · 10T: {mkt.get('ret10d')}% · über SMA20: {mkt.get('aboveSma20')}")

    valid_symbols = [s for s in tickers if s in history_map]

    info_map = {}
    need_live_info = []
    stale = [s for s in valid_symbols if (prev_map.get(s) or {}).get("sector") == "Sonstige"]
    random.shuffle(stale)
    retry_set = set(stale[:120])
    for sym in valid_symbols:
        old = prev_map.get(sym)
        if prev_fresh and old and old.get("sector") and sym not in retry_set:
            info_map[sym] = _cached_stock_to_info_like(old)
        else:
            need_live_info.append(sym)

    if need_live_info:
        print(f"Lade Fundamentaldaten für {len(need_live_info)} Ticker (Cache aktiv für {len(info_map)})...")
        failed_syms = []
        with ThreadPoolExecutor(max_workers=INFO_WORKERS) as executor:
            futures = {executor.submit(fetch_info_single, sym): sym for sym in need_live_info}
            for idx, future in enumerate(as_completed(futures), 1):
                sym, info = future.result()
                if not info:
                    failed_syms.append(sym)
                    old_stock = prev_map.get(sym)
                    if old_stock:
                        info = _cached_stock_to_info_like(old_stock)
                info_map[sym] = info
                if idx % 100 == 0:
                    print(f"Fundamentaldaten geladen: {idx}/{len(need_live_info)}")

        if failed_syms:
            print(f"Wiederhole {len(failed_syms)} fehlgeschlagene Info-Abrufe langsam...")
            time.sleep(20)
            recovered = 0
            for sym in failed_syms[:150]:
                _, inf = fetch_info_single(sym)
                if inf:
                    info_map[sym] = inf
                    recovered += 1
                time.sleep(1.0)
            print(f"Nachgeladen: {recovered} von {min(len(failed_syms), 150)}")
    else:
        print(f"Alle {len(info_map)} Fundamentaldaten aus Cache (< {FUNDAMENTAL_REFRESH_HOURS}h) übernommen.")

    # Schnelle Regime-Ebene: Breite aus Vortagesdaten, ETFs aus history_map
    fast_regime = evaluate_fast_regime(history_map, compute_breadth(prev_stocks), mkt["regime"])
    if fast_regime["earlySignal"]:
        print(f"Trendwende-Frühsignal aktiv (Breite {fast_regime['breadthChange5d']:+.1f} Pkt, Tech-Lead {fast_regime['techLead']})")

    results = []
    for sym in valid_symbols:
        bsym, bname = bench_for(sym)
        b_ret = bench_rets.get(bsym) if bsym != "^GSPC" else None
        if bsym != "^GSPC" and b_ret is None:
            bname = "S&P 500"
        item = score_stock(
            sym,
            history_map[sym],
            info_map.get(sym, {}),
            sp500_3m_ret,
            mkt["regime"],
            signal_meta.get(sym),
            bench_ret=b_ret,
            bench_name=bname,
            early_signal=fast_regime["earlySignal"],
            now=datetime.now(timezone.utc),
        )
        if item is not None:
            results.append(item)

    mark_dynamic_focus_list(results, mkt["regime"], max_focus=20, max_trend_continuation=8)
    apply_previous_scan_diff(results, prev_stocks)
    enrich_top_candidates(results, prev_data, prev_fresh)
    apply_reddit_signals(results)
    try:
        apply_piotroski(results)
    except Exception as e:
        print(f"Piotroski übersprungen: {e!r}")
    fill_isins(results, prev_map)
    calibrate_scores(results)
    for r in results:
        enrich_stock_scores_and_thesis(r, smallcap_set)
    theme_definitions = load_theme_definitions()
    theme_radar = assign_themes(results, theme_definitions)
    regime_marks = compute_regime_marks(history_map)
    data_as_of = datetime.now(timezone.utc).isoformat()
    run_now = datetime.now(timezone.utc)
    for r in results:
        r["marketRegime"] = mkt["regime"]
        currency = str(r.get("currency") or "").upper()
        if currency == "EUR":
            r["fxToEur"] = 1.0
            r["fxDate"] = None
            r["fxAgeDays"] = 0
            r["fxBlocked"] = False
        else:
            meta = fx_rates.get(currency) or {}
            rate = meta.get("rate")
            r["fxToEur"] = round(1.0 / rate, 8) if isinstance(rate, (int, float)) and rate > 0 else None
            r["fxDate"] = meta.get("date")
            r["fxAgeDays"] = meta.get("ageDays")
            r["fxBlocked"] = r["fxToEur"] is None
        enrich_stock_decision(r, history_map.get(r["ticker"]), regime=mkt["regime"], data_as_of=r.get("lastBarDate") or data_as_of, now=run_now)
    try:
        fetch_intraday_layer(results)
    except Exception as e:
        print(f"Intraday-Layer übersprungen: {e!r}")
    try:
        fetch_confirm_layer(results)
    except Exception as e:
        print(f"Confirm-Layer übersprungen: {e!r}")
    # Refresh after intraday/confirm layers so retest confirmation is current.
    theme_radar = assign_themes(results, theme_definitions)
    for r in results:
        enrich_stock_decision(r, history_map.get(r["ticker"]), regime=mkt["regime"], data_as_of=r.get("lastBarDate") or data_as_of, now=run_now)
    data_freshness_by_market = build_data_freshness_by_market(results, now=run_now)
    breadth = compute_breadth(results)
    fast_regime = evaluate_fast_regime(history_map, breadth, mkt["regime"])
    print(f"Marktbreite: {breadth['above50']} % über SMA50, {breadth['above200']} % über SMA200")
    sector_radar = build_sector_radar(results, top_n=8)
    try:
        alerts = build_alerts(results, prev_data, mkt["regime"], breadth)
    except Exception as e:
        print(f"Alerts nicht erzeugt: {e!r}")
        alerts = []
    alert_categories = {}
    for alert in alerts:
        parts = str(alert.get("key") or "").split("|")
        if len(parts) >= 2:
            alert_categories.setdefault(parts[1], []).append(parts[0])
    for r in results:
        r["alerted"] = r["ticker"] in alert_categories
        r["alertCategories"] = alert_categories.get(r["ticker"], [])
        if not r["alerted"] and not r.get("alertBlockReason"):
            r["alertBlockReason"] = "Alert-Cap oder keine Kategorie erreicht"
    result_tickers = {r["ticker"] for r in results}
    coverage = {
        "requested": len(tickers),
        "withHistory": sum(1 for t in tickers if t in history_map),
        "scored": len(results),
        "missingHistory": sorted(t for t in tickers if t not in history_map),
        "historyButNotScored": sorted(t for t in tickers if t in history_map and t not in result_tickers),
        "missingFundamentals": sorted(r["ticker"] for r in results if not r.get("fundamentalAvailable")),
        "extraTickers": {
            t: (
                "vorhanden" if t in result_tickers
                else "fehlend: keine Historie oder nicht bewertet"
            )
            for t in load_extra_tickers()
        },
        "themeTickersMissing": sorted(t for t in load_theme_tickers() if t not in result_tickers),
        "themeTickersMissingReason": {
            t: "fehlend: keine Historie oder nicht bewertet"
            for t in load_theme_tickers() if t not in result_tickers
        },
        # Additive per-ticker diagnosis: why a ticker is missing or did not
        # alert (universe / cap / history / stale / setup / alert cap).
        "perTicker": build_per_ticker_coverage(
            tickers, list(history_map), results,
            smallcap_candidates=sc_candidates, smallcap_chosen=sc_chosen,
            extra_tickers=load_extra_tickers(), theme_tickers=load_theme_tickers(),
            today=datetime.now(timezone.utc).date(),
        ),
    }
    # Daily GEX proxy: reuse today's snapshot instead of hitting the free
    # options endpoint on every hourly screener run.
    prev_gex = prev_data.get("gexProxy") if isinstance(prev_data, dict) else None
    today_utc = datetime.now(timezone.utc).date().isoformat()
    if isinstance(prev_gex, dict) and prev_gex and all(
        isinstance(v, dict) and str(v.get("asOf") or "")[:10] == today_utc and v.get("available")
        for v in prev_gex.values()
    ):
        gex_proxy = prev_gex
    else:
        try:
            gex_proxy = fetch_gex_proxies()
        except Exception as e:
            gex_proxy = {"available": False, "reason": f"GEX-Proxy übersprungen: {type(e).__name__}", "observationOnly": True}
    results.sort(
        key=lambda x: (x["is_core"], x.get("conviction_score", 0), x["total_score"]),
        reverse=True,
    )

    # Export wiring (P1): guarantee the additive fields at the write point,
    # independent of earlier enrichment passes or reused GEX snapshots.
    data_freshness_by_market = build_data_freshness_by_market(results, now=run_now)
    for r in results:
        home_market = home_market_for_stock(r)
        status = market_status(home_market, now=run_now)
        r["homeMarket"] = home_market
        r["marketOpen"] = status["open"]
        r["calendarFallback"] = bool(status.get("calendarFallback"))
        box = r.get("decisionBox")
        if isinstance(box, dict):
            box["homeMarket"] = home_market
            box["marketOpen"] = status["open"]
            box["marketStatus"] = status
            box["calendarFallback"] = bool(status.get("calendarFallback"))
    if isinstance(gex_proxy, dict):
        gex_proxy = {k: validate_gex_proxy(v) if isinstance(v, dict) else v
                     for k, v in gex_proxy.items()}

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "benchmark_mom3m": sp500_3m_ret,
        "market_regime": mkt["regime"],
        "eur_usd": eurusd_rate,
        "eur_hkd": eurhkd_rate,
        "eur_krw": eurkrw_rate,
        "eur_sek": eursek_rate,
        "fxRates": fx_rates,
        "sector_radar": sector_radar,
        "anomalies": build_anomaly_list(results),
        "buildups": build_buildup_list(results),
        "count": len(results),
        "benchmarks": {"^GSPC": sp500_3m_ret, **bench_rets},
        "breadth": breadth,
        "fast_regime": fast_regime,
        "regime_lights": regime_marks,
        "themeRadar": theme_radar,
        "coverageDiagnostics": coverage,
        "dataFreshnessByMarket": data_freshness_by_market,
        "gexProxy": gex_proxy,
        "decisionSchemaVersion": DECISION_SCHEMA_VERSION,
        "warnings": list(WARNINGS),
        "stocks": results,
    }

    tmp_path = "data.json.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp_path, "data.json")
    save_score_snapshot(results, mkt["regime"])
    try:
        update_signal_log(results, history_map)
    except Exception as e:
        print(f"Rückblick-Log nicht aktualisiert: {e!r}")
    try:
        with open(ALERTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"generated": datetime.now(timezone.utc).isoformat(), "alerts": alerts}, f, ensure_ascii=False, indent=1)
        print(f"Alerts erzeugt: {len(alerts)}")
    except Exception as e:
        print(f"Alerts nicht gespeichert: {e!r}")

    short_cnt = sum(1 for r in results if r.get("isShortCandidate"))
    print(
        f"Anomalien: {sum(1 for r in results if r.get('anomalyLevel'))} "
        f"(Alarm: {sum(1 for r in results if r.get('anomalyLevel') == 'Alarm')}) · "
        f"Aufgeladen: {sum(1 for r in results if r.get('buildupLevel') == 'Aufgeladen')} · "
        f"Aufbau: {sum(1 for r in results if r.get('buildupLevel') == 'Aufbau')}"
    )
    print(f"Fertig! {len(results)} Aktien ({short_cnt} Short-Kandidaten) in data.json gespeichert.")


if __name__ == "__main__":
    main()
