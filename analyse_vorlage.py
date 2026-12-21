"""Feste Analyse-Vorlage: baut aus den Screener-Daten eine Text-Analyse in Abschnitten.
Alle Aussagen kommen aus data.json. Fehlt ein Wert, entfällt die Zeile."""
import html
import re
from datetime import datetime, timezone

DIV = "──────────────"
TITLES = {
    "swing": "Rücksetzer in der Kaufzone",
    "surge": "Starker Anstieg mit Volumen",
    "charged": "Enge Spanne vor dem Ausbruch",
    "short": "Schwacher Trend, Short-Setup",
}
LABEL = {"swing": "Swing-Analyse", "surge": "Anstiegs-Analyse", "charged": "Ausbruchs-Analyse", "short": "Short-Analyse"}


def e(x):
    return html.escape(str(x), quote=False)


def num(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None


def de(v, nd=2):
    try:
        return f"{float(v):,.{nd}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "-"


def zone_de(txt):
    return re.sub(r"\d+\.\d+", lambda m: de(m.group(0), 2), str(txt))


REC = {"STRONG_BUY": "starker Kauf", "STRONGBUY": "starker Kauf", "BUY": "kaufen", "HOLD": "halten", "UNDERPERFORM": "untergewichten", "SELL": "verkaufen", "STRONG_SELL": "starker Verkauf"}


def px(v, cur=""):
    n = 2 if (num(v) or 0) >= 1 else 3
    return f"{de(v, n)} {cur}".strip()


def sg(v, nd=1):
    return ("+" if v >= 0 else "") + de(v, nd)


def _days_to(s):
    ed = str(s.get("earningsDate") or "")[:10]
    try:
        return (datetime.strptime(ed, "%Y-%m-%d").date() - datetime.now(timezone.utc).date()).days, ed
    except Exception:
        return None, ""


def _de_date(iso):
    try:
        d = datetime.strptime(iso, "%Y-%m-%d")
        mon = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober", "November", "Dezember"][d.month - 1]
        return f"{d.day}. {mon} {d.year}"
    except Exception:
        return iso


def _sec(icon, title, bullets):
    bullets = [b for b in bullets if b]
    if not bullets:
        return ""
    return f"{DIV}\n🔶 <b>{e(title)}</b> {icon}\n" + "\n".join("◾ " + b for b in bullets)


def _intro(s, kind, cur):
    p = num(s.get("price"))
    out = []
    bits = [x for x in (s.get("country"), s.get("industry") or s.get("sector")) if x and x != "Sonstige"]
    out.append(f"<b>{e(str(s.get('name') or s['ticker']).rstrip(' ,.'))}</b>" + (f" ({e(', '.join(bits))})" if bits else "") + f", Kurs {e(px(p, cur))}.")
    if kind == "swing":
        lo, hi = num(s.get("buyZone1Low")), num(s.get("buyZone1High"))
        if p and lo and hi:
            pos = "in der Kaufzone" if lo <= p <= hi else (f"{de((p - hi) / hi * 100, 1)} % über der Kaufzone" if p > hi else f"{de((lo - p) / lo * 100, 1)} % unter der Kaufzone")
            out.append(f"Anlass: {e(s.get('setup_label') or s.get('setuplabel') or 'Setup')}. Der Kurs liegt {e(pos)} ({e(px(lo))}–{e(px(hi))}).")
    elif kind == "surge":
        rs = ", ".join((s.get("anomalyReasons") or [])[:3])
        out.append(f"Anlass: {e(s.get('anomalyLevel') or 'Anomalie')} bei Kurs und Volumen" + (f" ({e(rs)})." if rs else "."))
    elif kind == "charged":
        rs = ", ".join((s.get("buildupReasons") or [])[:3])
        out.append(f"Anlass: enge Handelsspanne seit {e(s.get('buildupDays') or '?')} Tagen" + (f" ({e(rs)})." if rs else "."))
    elif kind == "short":
        out.append(f"Anlass: {e(s.get('shortSetup') or 'Short-Setup')} bei schwachem Trend.")
    for n in (s.get("news") or []):
        if str(n.get("publisher") or "").startswith("Telegram"):
            ttl = e(str(n.get("title") or "")[:160])
            url = str(n.get("url") or "")
            if url.startswith("http"):
                ttl = f'<a href="{html.escape(url, quote=True)}">{ttl}</a>'
            out.append(f"{'🚨' if s.get('tgBreaking') else '📨'} <b>Kanal-Meldung ({e(n.get('date') or '')}):</b> {ttl}")
            break
    strat = s.get("strategy")
    if strat == "Wachstum" and (num(s.get("revGrowth")) is None or num(s.get("revGrowth")) < 8):
        strat = None
    if s.get("status") or strat:
        out.append("Einstufung: " + e(" · ".join(x for x in (s.get("status"), ("Strategie-Typ " + str(strat)) if strat else "") if x)) + ".")
    return out


def _numbers(s, cur):
    out = []
    g, m, r, pe = num(s.get("revGrowth")), num(s.get("profitMargin")), num(s.get("roe")), num(s.get("forwardPE"))
    if g is not None:
        out.append(f"<b>Umsatz:</b> {e(sg(g))} % Wachstum laut Datenanbieter.")
    if m is not None or r is not None:
        out.append("<b>Rentabilität:</b> " + " · ".join(x for x in (f"Marge {de(m, 1)} %" if m is not None else "", f"Eigenkapitalrendite {de(r, 1)} %" if r is not None else "") if x) + ".")
    if pe is not None:
        out.append(f"<b>Bewertung:</b> Forward-KGV {e(de(pe, 1))}.")
    tm, up, rec = num(s.get("targetMean")), num(s.get("upsidePct")), s.get("analystRec")
    if tm:
        tl, th = num(s.get("targetLow")), num(s.get("targetHigh"))
        t = f"<b>Analysten:</b> Ø-Kursziel {e(px(tm, cur))}"
        if up is not None:
            t += f" ({e(sg(up))} % zum Kurs)"
        if tl and th:
            t += f", Spanne {e(px(tl))}–{e(px(th))}"
        if rec and rec != "—":
            t += f", Konsens {e(REC.get(str(rec).upper(), str(rec).lower()))}"
        out.append(t + ".")
    ep = num(s.get("epsSurprisePct"))
    if ep is not None:
        t = "<b>Letzte Zahlen:</b> "
        t += ("deutlich " + ("über" if ep > 0 else "unter") + " der Schätzung (Basis sehr klein)") if abs(ep) > 100 else f"{e(sg(ep))} % gegenüber der Schätzung"
        per = str(s.get("epsSurprisePeriod") or "")[:10]
        if per:
            t += f" (Quartal per {e(per)})"
        b = s.get("epsBeats")
        if isinstance(b, int):
            t += f", {b} von 4 Quartalen über Schätzung"
        out.append(t + ".")
    if s.get("cashBurn"):
        out.append("<b>Cash:</b> Free Cashflow negativ und hoch im Verhältnis zur Barreserve (Cash-Burn).")
    f = num(s.get("funda_score") or s.get("fundascore"))
    if f is not None:
        out.append(f"<b>Fundamentaldaten-Score:</b> {e(de(f, 0))} von 100.")
    return out


def _chart(s, cur):
    out = []
    p, a50, a200 = num(s.get("price")), num(s.get("sma50")), num(s.get("sma200"))
    if p and a50 and a200:
        rise = "steigend" if s.get("sma50Rising") else "fallend"
        pos = "über beiden Durchschnitten" if p > a50 and p > a200 else ("über SMA 50, unter SMA 200" if p > a50 else ("unter SMA 50, über SMA 200" if p > a200 else "unter beiden Durchschnitten"))
        out.append(f"<b>Trend:</b> Kurs {e(pos)} (SMA 50 {e(px(a50))}, {rise}; SMA 200 {e(px(a200))}).")
    h, dh = num(s.get("high52w")), num(s.get("distHighPct"))
    if h and dh is not None:
        out.append(f"<b>52-Wochen-Hoch:</b> {e(px(h, cur))} (dividendenbereinigt, Tageshoch), der Kurs liegt {e(de(abs(dh), 1))} % darunter.")
    m3, rs = num(s.get("mom3m")), num(s.get("rs3m"))
    if m3 is not None and rs is not None:
        out.append(f"<b>Relative Stärke:</b> {e(sg(m3))} % in 3 Monaten, {e(sg(rs))} Punkte gegenüber {e(s.get('benchmark') or 'S&P 500')}.")
    rsi, vr = num(s.get("rsi")), num(s.get("volRatio"))
    if rsi is not None:
        zone = "überkauft" if rsi >= 70 else ("überverkauft" if rsi <= 30 else "neutral")
        t = f"<b>Momentum:</b> RSI {e(de(rsi, 0))} ({zone})"
        r5, r20 = num(s.get("ret5d")), num(s.get("ret20d"))
        if r5 is not None and r20 is not None:
            t += f", 5 Tage {e(sg(r5))} %, 20 Tage {e(sg(r20))} %"
        if vr:
            t += f", Volumen {e(de(vr, 1))}x des 20-Tage-Schnitts"
        out.append(t + ".")
    a, d, c = num(s.get("athDistPct")), num(s.get("maxDD10y")), num(s.get("cagr10y"))
    if a is not None or d is not None or c is not None:
        out.append("<b>Langfrist:</b> " + " · ".join(x for x in (f"{de(abs(a), 0)} % unter dem Hoch der Wochenschlusskurse (10 Jahre)" if a is not None else "", f"größter Rückgang in 10 Jahren {de(d, 0)} %" if d is not None else "", f"Rendite 10 Jahre {de(c, 1)} % p. a." if c is not None else "") if x))
    return out


def _marks(s, kind, cur):
    out = []
    p = num(s.get("price"))
    a50, a200 = num(s.get("sma50")), num(s.get("sma200"))
    atr = num(s.get("atr14")) or 0.0
    if kind == "swing":
        lo, hi, stop, tg = num(s.get("buyZone1Low")), num(s.get("buyZone1High")), num(s.get("stopLoss")), s.get("sellZone")
        if lo and hi:
            out.append(f"🟢 <b>Kaufzone:</b> {e(px(lo))}–{e(px(hi))}. Gestaffelt kaufen statt auf einmal.")
        if s.get("buyZoneStructureOverlap") and s.get("srSupportNear"):
            out.append(f"🧱 <b>Struktur:</b> Kaufzone fällt mit technischer Unterstützung {e(zone_de(s.get('srSupportNear')))} zusammen.")
        if s.get("hurdleState") == "vor_huerde":
            out.append(f"🧱 <b>Vor Hürde:</b> {e(zone_de(str(s.get('hurdleLow')) + ' – ' + str(s.get('hurdleHigh'))))} ({e(s.get('hurdleDistPct'))} %, {e(s.get('hurdleTouches'))} Berührungen). Trigger Tagesschluss &gt; {e(s.get('hurdleTrigger'))}, Invalidierung &lt; {e(s.get('hurdleInvalidation'))}.")
        ladder = s.get("targetLadder") or []
        if ladder:
            steps = " → ".join(f"{e(x.get('label'))} {e(x.get('price'))}" for x in ladder[:4])
            out.append(f"🪜 <b>Ziel-Leiter:</b> {steps} · CRV Ziel1 {e(s.get('crvTarget1'))} (Warnsignal, kein Filter).")
        if s.get("confluenceScore"):
            out.append(f"🎯 <b>Konfluenz Kaufzone:</b> {e(s.get('confluenceScore'))}/100 ({e(', '.join(s.get('confluenceReasons') or []))}).")
        if s.get("roleReversal"):
            rr = s.get("roleReversal") or {}
            out.append(f"🔄 <b>Rollenwechsel:</b> frühere Hürde {e(rr.get('zoneLow'))} – {e(rr.get('zoneHigh'))} jetzt Support, Rückfall darunter entwertet.")
        if s.get("volumeExpirySuspect"):
            out.append("⚠️ <b>Volumen:</b> Verfallstag-Verdacht (3. Freitag) – Volumen nicht als Bestätigung werten.")
        if s.get("shortHistory"):
            out.append(f"⚠️ <b>Kurz-Historie:</b> nur {e(s.get('historyBars'))} Tageskerzen – Beobachtung, kein Kaufsignal.")
        if s.get("retestState") == "aktiv" and s.get("retestConfirm"):
            out.append("🔁 <b>Retest bestätigt (15m):</b> Schluss über dem Hoch der Berührungs-Kerze. Trotzdem Tagesschluss und Risiko prüfen.")
        elif s.get("retestState") == "aktiv":
            out.append("🔁 <b>Retest:</b> Kurs in der Rücksetzer-Zone – Bestätigung per Schlusskurs abwarten, nicht in den ersten Tick kaufen.")
        elif s.get("retestState") == "wartend":
            out.append("🔁 <b>Retest:</b> Kurs über der Rücksetzer-Zone – erst einen Rücklauf abwarten.")
        sst = num(s.get("swingStructStop"))
        if sst and stop and abs(sst - stop) > 1e-9:
            out.append(f"🛟 <b>Struktur-Stopp (ergänzend):</b> {e(px(sst))} (Tief der letzten 5 Tage minus Puffer).")
        z2 = [float(x) for x in re.findall(r"\d+\.\d+", str(s.get("buyZone2") or ""))]
        if z2 and stop and max(z2) <= stop:
            out.append(f"ℹ️ Eine tiefere Zone ({e(zone_de(s['buyZone2']))}) läge unter dem Stopp und wird nicht als Einstieg genannt.")
        elif z2:
            out.append(f"🟢 <b>Tiefere Zone:</b> {e(zone_de(s['buyZone2']))}, falls der Kurs weiter fällt.")
        if tg:
            out.append(f"🔵 <b>Zielzone:</b> {e(zone_de(tg))}.")
        if stop:
            out.append(f"🔴 <b>Ungültig unter {e(px(stop))}</b> (Schlusskurs). Das Chartbild wäre dann gebrochen.")
    elif kind == "charged":
        piv = num(s.get("buildupPivot"))
        if piv:
            out.append(f"🔵 <b>Ausbruch über {e(px(piv, cur))}</b> mit Schlusskurs und Volumen ab 1,5x des Schnitts.")
            if atr:
                out.append(f"🔴 <b>Ungültig unter {e(px(piv - atr))}</b> (eine ATR unter der Marke).")
    elif kind == "surge":
        if p and atr:
            out.append(f"🟢 <b>Rücksetzer-Bereich:</b> {e(px(p - atr))}–{e(px(p - 0.5 * atr))} (0,5 bis 1 ATR unter dem Kurs).")
            out.append(f"🔴 <b>Ungültig unter {e(px(p - 1.5 * atr))}</b> (1,5 ATR unter dem Kurs).")
    elif kind == "short":
        lo, hi, stop, tg = num(s.get("shortZone1Low")), num(s.get("shortZone1High")), num(s.get("shortStop")), num(s.get("shortTargetMid"))
        if lo and hi:
            out.append(f"🟡 <b>Short-Zone:</b> {e(px(lo))}–{e(px(hi))}. Nur auf einen Rücklauf in die Zone, nie in einen Anstieg hinein.")
        if s.get("shortZoneStructureOverlap") and s.get("srResistanceNear"):
            out.append(f"🧱 <b>Struktur:</b> Short-Zone fällt mit Widerstand {e(zone_de(s.get('srResistanceNear')))} zusammen.")
        if tg:
            out.append(f"🔵 <b>Ziel:</b> etwa {e(px(tg))}.")
        if stop:
            out.append(f"🔴 <b>Ungültig über {e(px(stop))}</b> (Schlusskurs).")
    if a50 and a200:
        out.append(f"🟡 <b>Durchschnitte:</b> SMA 50 bei {e(px(a50))}, SMA 200 bei {e(px(a200))}.")
    zs = [z for z in (s.get("srZones") or []) if isinstance(z, dict)]
    for z in [z for z in zs if z.get("type") == "R"][:1]:
        out.append(f"🟠 <b>Widerstand:</b> {e(px(z.get('low')))}–{e(px(z.get('high')))} ({e(z.get('touches'))} Berührungen).")
    for z in [z for z in zs if z.get("type") == "S"][:1]:
        out.append(f"🟤 <b>Unterstützung:</b> {e(px(z.get('low')))}–{e(px(z.get('high')))} ({e(z.get('touches'))} Berührungen).")
    return out


def _risks(s, kind, regime):
    out = []
    d, ed = _days_to(s)
    if d is not None and 0 <= d <= 14:
        out.append(f"<b>Quartalszahlen in {d} Tagen</b> ({e(_de_date(ed))}): Kurslücken über den Stopp hinaus sind möglich.")
    if s.get("stopInsideGap"):
        out.append(f"<b>Kurslücken:</b> Der Stopp liegt innerhalb üblicher Tagesbewegungen (größter Tagesverlust der letzten 120 Tage {e(de(num(s.get('gapRiskPct')) or 0, 1))} %). Der Verlust kann größer ausfallen.")
    ap = num(s.get("atrPct"))
    if ap is not None and ap >= 5:
        out.append(f"<b>Hohe Schwankung:</b> Die durchschnittliche Tagesspanne beträgt {e(de(ap, 1))} % des Kurses.")
    sf = num(s.get("shortFloatPct"))
    if sf is not None and sf >= 10:
        out.append(f"<b>Hohe Short-Quote:</b> {e(de(sf, 1))} % des Streubesitzes, das erhöht die Ausschläge in beide Richtungen.")
    if s.get("stocktwitsTrending") or s.get("wsbTrend"):
        out.append("<b>Social-Hype:</b> Die Aktie trendet bei Stocktwits oder Reddit. Solche Bewegungen drehen schnell.")
    av = num(s.get("avgVolume"))
    if av is not None and av < 1_000_000:
        out.append(f"<b>Handelsvolumen:</b> Im Schnitt nur {e(de(av / 1e6, 2))} Mio. Aktien pro Tag, Kauf und Verkauf können Aufschläge kosten.")
    if s.get("tgNegative"):
        out.append("<b>Kanal-Meldung:</b> Der Titel enthält Stichwörter mit negativem Tenor (automatische Erkennung). Inhalt selbst prüfen.")
    if s.get("cashBurn"):
        out.append("<b>Finanzierung:</b> Negativer Cashflow, mögliche Kapitalerhöhungen belasten den Kurs.")
    rsi = num(s.get("rsi"))
    if rsi is not None and rsi >= 70:
        out.append(f"<b>Überhitzung:</b> RSI {e(de(rsi, 0))}, kurzfristige Rücksetzer sind wahrscheinlicher.")
    if regime == "Risk-Off" and kind != "short":
        out.append("<b>Marktphase:</b> Der Screener stuft den Gesamtmarkt als Risk-Off ein. Käufe gegen den Markt sind riskanter.")
    if kind == "short":
        out.append("<b>Short-Risiko:</b> Der Verlust ist theoretisch unbegrenzt, dazu kommen Leihegebühren und die Gefahr eines Short-Squeeze.")
    out.append("Stopp und Ziele sind Rechenregeln (ATR, Zonen), keine Garantie.")
    return out


def _view(s, kind, stand):
    out = []
    d, ed = _days_to(s)
    trend = "intakt" if (num(s.get("price")) or 0) > (num(s.get("sma50")) or 1e18) and (num(s.get("price")) or 0) > (num(s.get("sma200")) or 1e18) else "gemischt oder schwach"
    if kind == "swing":
        stop = num(s.get("stopLoss"))
        out.append(f"Nach den Regeln passt das Setup: Der Trend ist {trend}, der Kurs steht nahe der Kaufzone." + (f" Solange der Schlusskurs über {e(px(stop))} bleibt, gilt die Idee." if stop else ""))
        out.append("Die Bestätigung ist ein Schlusskurs, der wieder anzieht. Wer wartet, kauft später, aber mit mehr Sicherheit.")
    elif kind == "charged":
        piv = num(s.get("buildupPivot"))
        out.append("Heute entscheidet noch nichts." + (f" Der Ausbruch zählt erst mit einem Schlusskurs über {e(px(piv))} und deutlich mehr Volumen." if piv else "") + " Bis dahin bleibt es eine Seitwärtsphase.")
    elif kind == "surge":
        out.append("Nach einem starken Anstieg läuft man dem Kurs besser nicht hinterher. Die Regeln sehen den Einstieg bei einem Rücksetzer, nicht am Hoch.")
    elif kind == "short":
        out.append("Die Regeln sehen einen schwachen Trend, aber kein Short ohne Zone. Die Einstiegsdisziplin ist hier wichtiger als die Richtung.")
    if d is not None and d >= 0:
        out.append(f"Die nächsten Zahlen sind laut Datenanbieter für den <b>{e(_de_date(ed))}</b> angesetzt (Termin kann abweichen).")
    return out


def build(s, kind, regime="", stand=""):
    """Gibt den Analyse-Text als Telegram-HTML zurueck (unter 4000 Zeichen)."""
    cur = s.get("currency") or ""
    name = str(s.get("name") or s["ticker"]).rstrip(" ,.")
    age = ""
    try:
        dt = datetime.strptime(str(stand).replace(" UTC", "").strip(), "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)
        hrs = (datetime.now(timezone.utc) - dt).total_seconds() / 3600
        if hrs > 3:
            age = f" · Kurse vom letzten Börsenschluss, Daten {int(hrs)} Std. alt"
    except Exception:
        pass
    head = (f"🔶 <b>{e(name)} ${e(s['ticker'])}: {e(TITLES.get(kind, 'Signal'))}</b>\n"
            f"<i>{e(LABEL.get(kind, 'Analyse'))} · Stand {e(stand or datetime.now(timezone.utc).strftime('%d.%m.%Y'))}{e(age)}</i>")
    parts = [head,
             _sec("🌐", "Worum es geht", _intro(s, kind, cur)),
             _sec("📈", "Die Zahlen", _numbers(s, cur)),
             _sec("📊", "Der Chart", _chart(s, cur)),
             _sec("🎯", "Die Marken", _marks(s, kind, cur)),
             _sec("⚠️", "Die Risiken", _risks(s, kind, regime)),
             _sec("👀", "Einordnung nach Regeln", _view(s, kind, stand)),
             f"{DIV}\n<i>Rechenregel-Analyse aus Screener-Daten, ohne eigene Recherche. Keine Anlageberatung.</i>"]
    text = "\n\n".join(p for p in parts if p)
    while len(text) > 3900 and "\n◾ " in text:
        text = text[:text.rindex("\n◾ ")]
    return text
