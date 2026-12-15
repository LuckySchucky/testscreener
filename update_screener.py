from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
import random
import time

from news_and_events import (
    FUNDAMENTAL_REFRESH_HOURS,
    INFO_WORKERS,
    _cached_stock_to_info_like,
    apply_reddit_signals,
    enrich_top_candidates,
    fetch_info_single,
    fill_isins,
    is_previous_data_fresh,
    load_previous_data,
)
from scoring_and_backtest import (
    ALERTS_FILE,
    apply_piotroski,
    build_alerts,
    build_anomaly_list,
    build_buildup_list,
    compute_breadth,
    enrich_stock_scores_and_thesis,
    save_score_snapshot,
    update_signal_log,
)
from universe_and_market import (
    BENCHMARKS,
    SMALLCAP_CACHE_FILE,
    SMALLCAP_SCAN_REFRESH_HOURS,
    WARNINGS,
    _load_json_file,
    _save_json_file,
    apply_previous_scan_diff,
    bench_for,
    build_sector_radar,
    build_ticker_universe,
    download_history_batches,
    evaluate_market_regime,
    fetch_tiingo_history_fallback,
    fetch_russell2000_list,
    hist_ret_3m,
    mark_dynamic_focus_list,
    recover_missing_history_from_prev,
    score_stock,
    select_active_smallcaps,
    smallcap_cache_is_fresh,
    warn,
)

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
    missing_after_yh = [s for s in (tickers + sc_candidates) if s not in history_map]
    if missing_after_yh:
        history_map.update(fetch_tiingo_history_fallback(missing_after_yh))
    recover_missing_history_from_prev(tickers + sc_candidates, history_map, prev_stocks)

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

    eurusd_rate = float(prev_data.get("eur_usd") or 1.08) if isinstance(prev_data, dict) else 1.08
    fx_hist = history_map.get("EURUSD=X")
    if fx_hist is not None and len(fx_hist["Close"]) > 0:
        fx_val = float(fx_hist["Close"].dropna().iloc[-1])
        if fx_val > 0.5:
            eurusd_rate = round(fx_val, 4)
    print(f"EUR/USD Referenzkurs: {eurusd_rate}")
    eurhkd_rate = float(prev_data.get("eur_hkd") or 9.0) if isinstance(prev_data, dict) else 9.0
    hk_hist = history_map.get("EURHKD=X")
    if hk_hist is not None and len(hk_hist["Close"].dropna()) > 0:
        hk_val = float(hk_hist["Close"].dropna().iloc[-1])
        if hk_val > 1:
            eurhkd_rate = round(hk_val, 4)
    print(f"EUR/HKD Referenzkurs: {eurhkd_rate}")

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
    for r in results:
        enrich_stock_scores_and_thesis(r, smallcap_set)
    breadth = compute_breadth(results)
    print(f"Marktbreite: {breadth['above50']} % über SMA50, {breadth['above200']} % über SMA200")
    sector_radar = build_sector_radar(results, top_n=8)
    results.sort(
        key=lambda x: (x["is_core"], x.get("conviction_score", 0), x["total_score"]),
        reverse=True,
    )

    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "benchmark_mom3m": sp500_3m_ret,
        "market_regime": mkt["regime"],
        "eur_usd": eurusd_rate,
        "eur_hkd": eurhkd_rate,
        "sector_radar": sector_radar,
        "anomalies": build_anomaly_list(results),
        "buildups": build_buildup_list(results),
        "count": len(results),
        "benchmarks": {"^GSPC": sp500_3m_ret, **bench_rets},
        "breadth": breadth,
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
        alerts = build_alerts(results, prev_data, mkt["regime"], breadth)
        with open(ALERTS_FILE, "w", encoding="utf-8") as f:
            json.dump({"generated": datetime.now(timezone.utc).isoformat(), "alerts": alerts}, f, ensure_ascii=False, indent=1)
        print(f"Alerts erzeugt: {len(alerts)}")
    except Exception as e:
        print(f"Alerts nicht erzeugt: {e!r}")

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
