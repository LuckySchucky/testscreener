"""Auswertung der gespeicherten Score-Snapshots (score_history.json).

Fragt: Wie entwickelten sich Werte mit Signal 'kaufen', Fokus-Liste, Short-Kandidaten
und bestimmten Score-Stufen in den Folgetagen? Ergebnis: backtest_report.json
"""
import json
import os
import statistics
import sys

HORIZONS = (5, 10, 20)
MIN_N = 20


def load(path="score_history.json"):
    if not os.path.exists(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def collect(hist):
    dates = sorted(hist.keys())
    rows = {h: [] for h in HORIZONS}
    for i, d0 in enumerate(dates):
        for h in HORIZONS:
            if i + h >= len(dates):
                continue
            d1 = dates[i + h]
            s0, s1 = hist[d0]["stocks"], hist[d1]["stocks"]
            for t, v in s0.items():
                p0 = v[0]
                if t not in s1 or not p0:
                    continue
                p1 = s1[t][0]
                rows[h].append({
                    "ret": (p1 / p0 - 1.0) * 100.0,
                    "score": v[1], "rating": v[2], "setup": v[3],
                    "short": bool(v[4]), "core": bool(v[5]),
                    "regime": hist[d0].get("regime"),
                })
    return rows


def stats(vals, invert=False):
    if invert:
        vals = [-x for x in vals]
    n = len(vals)
    if n < MIN_N:
        return {"n": n, "hinweis": f"zu wenig Daten (< {MIN_N})"}
    return {
        "n": n,
        "avg_pct": round(statistics.mean(vals), 2),
        "median_pct": round(statistics.median(vals), 2),
        "trefferquote_pct": round(100.0 * sum(1 for x in vals if x > 0) / n, 1),
    }


def build(rows):
    report = {}
    for h, data in rows.items():
        groups = {
            "alle_im_snapshot": ([r["ret"] for r in data], False),
            "signal_kaufen": ([r["ret"] for r in data if r["rating"] == "kaufen"], False),
            "fokus_liste": ([r["ret"] for r in data if r["core"]], False),
            "short_kandidaten (Rendite invertiert)": ([r["ret"] for r in data if r["short"]], True),
            "score_65_74": ([r["ret"] for r in data if 65 <= r["score"] < 75], False),
            "score_75_plus": ([r["ret"] for r in data if r["score"] >= 75], False),
        }
        for lab in sorted({r["setup"] for r in data if r["setup"]}):
            groups[f"setup_{lab}"] = ([r["ret"] for r in data if r["setup"] == lab and r["rating"] == "kaufen"], False)
        for reg in sorted({r["regime"] for r in data if r["regime"]}):
            groups[f"kaufen_im_regime_{reg}"] = ([r["ret"] for r in data if r["rating"] == "kaufen" and r["regime"] == reg], False)
        report[f"{h}_snapshots"] = {k: stats(v, inv) for k, (v, inv) in groups.items()}
    return report


def main():
    hist = load()
    out = {
        "tage_historie": len(hist),
        "hinweis": "Nur Werte, die im Snapshot und im Folge-Snapshot vorkommen (Survivorship-Bias). Erst ab mehreren Wochen aussagekraeftig.",
        "ergebnisse": build(collect(hist)) if len(hist) > 5 else {},
    }
    with open("backtest_report.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps(out, ensure_ascii=False, indent=2)[:3000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
