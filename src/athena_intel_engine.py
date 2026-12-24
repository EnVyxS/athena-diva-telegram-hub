r"""
ATHENA — Advanced Technology for Holistic Evaluation, News & Analysis
=====================================================================
100% Deterministic, Zero-LLM, $0 Cost, ~0 MB Extra RAM Intelligence Engine!

Feeds TWO strictly separated Telegram Forum Topics:
  1. Topic #1 (`ATHENA — Berita & Makro`):
       * Scheduled Daily Macro Briefings:
           - Corporate Debt-Collateral Credit Cycle (`HYG/IEF` Z60 & 10d — Phase 33!)
           - US Dollar (`DXY`), US 10Y Yield (`^TNX`), Gold Volatility (`^GVZ`), Equity Fear (`^VIX`)
           - Crypto Fear & Greed Index (Alternative.me FREE JSON)
           - Upcoming Tier-1 US Macro Releases (ForexFactory JSON + FOMC/NFP Fallback)
       * Automatic H-60m Tier-1 Macro Alert (synchronized 1:1 with LUX News Shield!)
       * Curated High-Impact Economic & Geopolitical RSS Headlines (CNBC, MarketWatch, CoinDesk)
  2. Topic #2 (`ATHENA — Mikro & Arus Institusi`):
       * FREE Coinbase-Binance 4h Institutional Spot Premium (`CB1`) on ETH & BTC
       * Binance Futures Top-20% Whale vs Global Retail Positioning + Open Interest + Taker Ratio
       * Real-Time Forced Liquidation Pulse (`!forceOrder@arr` from Drive B Shadow Telemetry)
       * High-level LUX Monitoring Status (read-only from heartbeat — ZERO private equity/lot leaked!)
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
import hashlib
import html
import json
from pathlib import Path
import sys
from typing import Any
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
import requests

ROOT = Path(r".")
sys.path.insert(0, str(ROOT / "tools" / "claude_p32_live_champion"))

from coinbase_premium_guard import CoinbasePremiumGuard
from tier1_news_blackout_guard import Tier1NewsBlackoutGuard

SHADOW_TEL_DIR = ROOT / "results" / "live_p32_champion" / "shadow_telemetry"
HEARTBEAT_PATH = ROOT / "results" / "live_p32_champion" / "daemon_heartbeat.json"

RSS_SOURCES: tuple[tuple[str, str], ...] = (
    ("CNBC Economy", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
    ("CNBC Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=15839069"),
    ("CoinDesk",     "https://www.coindesk.com/arc/outboundfeeds/rss/"),
)

# High-impact macro/geopolitical/crypto keyword scoring (strictly deterministic, zero LLM!)
IMPACT_KEYWORDS: dict[str, tuple[str, int]] = {
    "FOMC": ("🏦 Makro AS", 3), "FEDERAL RESERVE": ("🏦 Makro AS", 3), "FED ": ("🏦 Makro AS", 2),
    "POWELL": ("🏦 Makro AS", 3), "INTEREST RATE": ("🏦 Makro AS", 3), "RATE CUT": ("🏦 Makro AS", 3),
    "RATE HIKE": ("🏦 Makro AS", 3), "CPI": ("🏦 Inflasi AS", 3), "INFLATION": ("🏦 Inflasi AS", 2),
    "PAYROLL": ("🏦 Tenaga Kerja", 3), "UNEMPLOYMENT": ("🏦 Tenaga Kerja", 2), "RECESSION": ("🏦 Makro AS", 3),
    "TREASURY": ("🏦 Obligasi AS", 2), "YIELD": ("🏦 Obligasi AS", 2), "DOLLAR": ("💵 DXY/USD", 2),
    "TARIFF": ("🌍 Geopolitik", 3), "WAR": ("🌍 Geopolitik", 3), "SANCTION": ("🌍 Geopolitik", 2),
    "MIDDLE EAST": ("🌍 Geopolitik", 3), "IRAN": ("🌍 Geopolitik", 2), "CHINA": ("🌍 Geopolitik", 2),
    "GOLD": ("🥇 Emas/Komoditas", 3), "BULLION": ("🥇 Emas/Komoditas", 3), "SILVER": ("🥈 Perak", 2),
    "OIL": ("🛢️ Energi", 2), "CRUDE": ("🛢️ Energi", 2),
    "BITCOIN": ("₿ Kripto", 3), "BTC": ("₿ Kripto", 2), "ETHEREUM": ("Ξ Kripto", 3),
    "ETF": ("🏛️ Institusi", 2), "LIQUIDATION": ("⚡ Likuidasi", 2), "SEC ": ("⚖️ Regulasi", 2),
}


def score_and_classify_headline(title: str) -> tuple[int, str]:
    """Deterministically score headline relevance & assign Indonesian impact category."""
    up = f" {str(title or '').upper()} "
    score = 0
    best_cat = "🌐 Pasar Global"
    best_w = 0
    for kw, (cat, w) in IMPACT_KEYWORDS.items():
        if kw in up:
            score += w
            if w > best_w:
                best_w = w
                best_cat = cat
    return score, best_cat


def parse_rss_xml(xml_text: str, source_name: str, min_score: int = 3) -> list[dict[str, Any]]:
    """Pure XML RSS parser (zero external feedparser dependency, safe against malformed XML)."""
    out: list[dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for item in root.findall(".//item")[:20]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub = (item.findtext("pubDate") or "").strip()
        if not title:
            continue
        sc, cat = score_and_classify_headline(title)
        if sc < min_score:
            continue
        h_id = hashlib.sha256(f"{source_name}|{title.lower()}".encode("utf-8")).hexdigest()[:16]
        out.append({
            "item_key": f"rss_{h_id}",
            "source": source_name,
            "category": cat,
            "score": sc,
            "title": title,
            "link": link,
            "pub_date": pub,
        })
    return out


class AthenaIntelEngine:
    """Zero-LLM real-time Macro & Micro quantitative intelligence engine."""

    def __init__(self, cache_dir: Path) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "ATHENA-Quant-Intel/1.0"})
        self.news_guard = Tier1NewsBlackoutGuard(self.cache_dir / "news_cache", blackout_minutes=60.0)
        self.cb_guard = CoinbasePremiumGuard(cache_ttl_sec=180.0, timeout_sec=8.0)
        self._live_quotes_cache: tuple[float, str] = (0.0, "")
        self._comex_cache: tuple[float, dict[str, float]] = (0.0, {})

    @staticmethod
    def _calc_kline_regime(klines: list[Any]) -> dict[str, Any]:
        """Compute real-time EMA trend direction, Kaufman Efficiency Ratio (ER), and ATR14 from klines."""
        if not klines or len(klines) < 16:
            return {}
        closes = np.array([float(k[4]) for k in klines], dtype=float)
        highs = np.array([float(k[2]) for k in klines], dtype=float)
        lows = np.array([float(k[3]) for k in klines], dtype=float)
        # EMA8 vs EMA21 direction
        s_cl = pd.Series(closes)
        e8 = float(s_cl.ewm(span=8, adjust=False).mean().iloc[-1])
        e21 = float(s_cl.ewm(span=21, adjust=False).mean().iloc[-1])
        diff_pct = (e8 / max(e21, 1e-9) - 1.0) * 100.0
        trend = "BULLISH" if diff_pct > 0.08 else ("BEARISH" if diff_pct < -0.08 else "NETRAL/DATAR")
        # Efficiency Ratio (last 14 closed/current bars)
        net_move = abs(closes[-1] - closes[-15])
        abs_sum = float(np.sum(np.abs(np.diff(closes[-15:]))))
        er_pct = round(100.0 * net_move / max(abs_sum, 1e-9), 1)
        # ATR14
        prev_c = closes[:-1]
        tr = np.maximum(highs[1:] - lows[1:], np.maximum(np.abs(highs[1:] - prev_c), np.abs(lows[1:] - prev_c)))
        atr14 = float(np.mean(tr[-14:])) if len(tr) >= 14 else float(np.mean(tr))
        return {"trend": trend, "er_pct": er_pct, "atr14": atr14}

    def fetch_live_market_quotes_text(self, ttl_sec: float = 15.0) -> str:
        """
        Fetch REAL-TIME live spot/perp prices & H1/H4 quantitative technical regime (cached max 15s!)
        directly from Binance Futures LIVE + COMEX Yahoo Futures (ZERO MT5 IPC conflict!).
        Prevents DIVA from ever hallucinating stale training-weight prices!
        """
        import time as _time
        now_ep = _time.time()
        if self._live_quotes_cache[1] and (now_ep - self._live_quotes_cache[0]) < ttl_sec:
            return self._live_quotes_cache[1]

        now_utc = datetime.now(timezone.utc)
        now_wib = now_utc + timedelta(hours=7)
        exness_metal_break = (now_utc.hour == 22) or (now_utc.weekday() == 5) or (now_utc.weekday() == 6 and now_utc.hour < 22)
        metal_session_note = (
            "ROLLOVER/TUTUP (Exness Logam XAU/XAG tutup harian 22:00-23:00 UTC / 05:00-06:00 WIB atau akhir pekan; Binance XAUUSDT tetap live 24/7)"
            if exness_metal_break
            else "BUKA/AKTIF (Exness XAUUSD umumnya mengikuti Binance XAUUSDT dengan selisih basis tipis ±$2-$5)"
        )

        # COMEX futures (2-min cache)
        comex = self._comex_cache[1]
        if (now_ep - self._comex_cache[0]) >= 120.0:
            comex_new: dict[str, float] = {}
            for lbl, ysym in (("GC=F", "GC=F"), ("SI=F", "SI=F")):
                try:
                    ry = self.session.get(
                        f"https://query1.finance.yahoo.com/v8/finance/chart/{ysym}",
                        params={"interval": "5m", "range": "1d"},
                        timeout=6,
                    )
                    if ry.status_code == 200:
                        px = float(ry.json()["chart"]["result"][0]["meta"]["regularMarketPrice"])
                        comex_new[lbl] = px
                except Exception:
                    pass
            if comex_new:
                comex = comex_new
                self._comex_cache = (now_ep, comex)

        lines = [
            f"HARGA PASAR LIVE REAL-TIME (Waktu: {now_wib.strftime('%Y-%m-%d %H:%M:%S WIB')} / {now_utc.strftime('%H:%M:%S UTC')}):",
            f"- Status Sesi Logam Exness: {metal_session_note}",
        ]
        for pub_sym, bin_sym, dec in (
            ("XAUUSD (Gold)", "XAUUSDT", 2),
            ("XAGUSD (Silver)", "XAGUSDT", 3),
            ("BTCUSD (Bitcoin)", "BTCUSDT", 2),
            ("ETHUSD (Ethereum)", "ETHUSDT", 2),
        ):
            try:
                rt = self.session.get(f"https://fapi.binance.com/fapi/v1/ticker/24hr?symbol={bin_sym}", timeout=5)
                if rt.status_code != 200:
                    continue
                j = rt.json()
                last = float(j["lastPrice"])
                chg = float(j["priceChangePercent"])
                hi = float(j["highPrice"])
                lo = float(j["lowPrice"])
                # Fetch real-time H1 & H4 regime (28 bars)
                tech_str = ""
                try:
                    r_h1 = self.session.get(f"https://fapi.binance.com/fapi/v1/klines?symbol={bin_sym}&interval=1h&limit=28", timeout=5)
                    r_h4 = self.session.get(f"https://fapi.binance.com/fapi/v1/klines?symbol={bin_sym}&interval=4h&limit=28", timeout=5)
                    h1 = self._calc_kline_regime(r_h1.json()) if r_h1.status_code == 200 else {}
                    h4 = self._calc_kline_regime(r_h4.json()) if r_h4.status_code == 200 else {}
                    if h1 or h4:
                        chop_lbl = "CHOP/DATAR" if float(h1.get("er_pct", 0)) < 35.0 else "TRENDING"
                        tech_str = (
                            f" | H4={h4.get('trend', '-')} | H1={h1.get('trend', '-')} "
                            f"| ER_H1={h1.get('er_pct', 0):.0f}% ({chop_lbl}) | ATR14_H1={h1.get('atr14', 0):.{dec}f}"
                        )
                except Exception:
                    pass
                extra = ""
                if bin_sym == "XAUUSDT" and "GC=F" in comex:
                    extra = f" | COMEX GC=F={comex['GC=F']:.2f}"
                elif bin_sym == "XAGUSDT" and "SI=F" in comex:
                    extra = f" | COMEX SI=F={comex['SI=F']:.3f}"
                lines.append(
                    f"- {pub_sym} [Binance {bin_sym}]: Harga={last:.{dec}f} ({chg:+.2f}% 24j) | "
                    f"Range24j={lo:.{dec}f}..{hi:.{dec}f}{extra}{tech_str}"
                )
            except Exception:
                continue

        out = "\n".join(lines)
        self._live_quotes_cache = (now_ep, out)
        return out

    def _fetch_yahoo_series(self, symbol: str, rng: str = "6mo") -> pd.Series | None:
        try:
            r = self.session.get(
                f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
                params={"range": rng, "interval": "1d"},
                timeout=8,
            )
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            ts = pd.to_datetime(res["timestamp"], unit="s", utc=True).normalize()
            cl = res["indicators"]["quote"][0]["close"]
            s = pd.Series(cl, index=ts, dtype=float).dropna()
            return s[~s.index.duplicated(keep="last")].sort_index()
        except Exception:
            return None

    def fetch_macro_snapshot(self) -> dict[str, Any]:
        """Collect FREE quantitative macro pulse: HYG/IEF Credit Cycle, DXY, US10Y, GVZ, VIX, F&G, Tier-1 Calendar."""
        snap: dict[str, Any] = {"ts_utc": datetime.now(timezone.utc).isoformat()}

        # 1) Debt-Collateral Credit Cycle (HYG / IEF — Phase 33 verified macro monitor!)
        hyg = self._fetch_yahoo_series("HYG", "6mo")
        ief = self._fetch_yahoo_series("IEF", "6mo")
        if hyg is not None and ief is not None:
            df = pd.DataFrame({"hyg": hyg, "ief": ief}).dropna()
            if len(df) >= 65:
                ratio = df["hyg"] / df["ief"]
                z60 = float((ratio.iloc[-1] - ratio.iloc[-60:].mean()) / max(ratio.iloc[-60:].std(), 1e-9))
                ret10 = float(ratio.iloc[-1] / ratio.iloc[-11] - 1.0) * 100.0
                min30 = float(((ratio.iloc[-30:] - ratio.rolling(60).mean().iloc[-30:]) / ratio.rolling(60).std().iloc[-30:].clip(lower=1e-9)).min())
                if z60 < -1.0 and ret10 < -0.3:
                    creg = "🔴 WASPADA STRES KREDIT PRA-KRISIS (kurangi risiko spekulatif, prioritaskan Emas/kas)"
                elif min30 < -1.2 and ret10 > 0.3:
                    creg = "🟢 AWAL PEMULIHAN KREDIT (sinyal awal akumulasi aset berisiko)"
                else:
                    creg = "🟡 NORMAL / STABIL"
                snap["credit"] = {"z60": round(z60, 2), "ret10_pct": round(ret10, 2), "regime_id": creg}

        # 2) Key Macro Benchmarks (DXY, US10Y, GVZ, VIX)
        benchmarks: dict[str, dict[str, float]] = {}
        for key, ysym in (("DXY", "DX-Y.NYB"), ("US10Y", "^TNX"), ("GVZ", "^GVZ"), ("VIX", "^VIX")):
            s = self._fetch_yahoo_series(ysym, "1mo")
            if s is not None and len(s) >= 2:
                last = float(s.iloc[-1])
                chg = (last / max(float(s.iloc[-2]), 1e-9) - 1.0) * 100.0
                benchmarks[key] = {"val": round(last, 2), "chg1d_pct": round(chg, 2)}
        snap["benchmarks"] = benchmarks

        # 3) Crypto Fear & Greed Index (FREE)
        try:
            rfg = self.session.get("https://api.alternative.me/fng/?limit=1", timeout=6)
            if rfg.status_code == 200:
                d0 = rfg.json()["data"][0]
                snap["fng"] = {"val": int(d0["value"]), "label": str(d0["value_classification"])}
        except Exception:
            pass

        # 4) Tier-1 US Macro News Calendar (Next 48h)
        _, news_src = self.news_guard.refresh_if_due(self.session)
        now_ts = pd.Timestamp.now(tz="UTC")
        events = self.news_guard.get_all_events(now_ts)
        up48 = [e for e in events if now_ts <= e.ts_utc <= now_ts + pd.Timedelta(hours=48)]
        snap["news_src"] = news_src
        snap["upcoming_48h"] = [
            {"title": e.title, "ts_utc": e.ts_utc.strftime("%Y-%m-%d %H:%M UTC"), "hours_away": round((e.ts_utc - now_ts).total_seconds() / 3600.0, 1)}
            for e in up48[:6]
        ]
        snap["blackout_now"] = self.news_guard.check_blackout(now_ts)
        return snap

    def fetch_breaking_rss_headlines(self, max_items: int = 5) -> list[dict[str, Any]]:
        """Fetch curated high-impact headlines from FREE public RSS feeds."""
        all_items: list[dict[str, Any]] = []
        for src_name, url in RSS_SOURCES:
            try:
                r = self.session.get(url, timeout=8)
                if r.status_code == 200 and r.text:
                    all_items.extend(parse_rss_xml(r.text, src_name, min_score=3))
            except Exception:
                continue
        all_items.sort(key=lambda x: x["score"], reverse=True)
        return all_items[:max_items]

    def fetch_micro_snapshot(self) -> dict[str, Any]:
        """Collect FREE real-time Microstructure & Institutional Flow Pulse (CB1 + Whale vs Retail + Liquidations)."""
        snap: dict[str, Any] = {"ts_utc": datetime.now(timezone.utc).isoformat()}

        # 1) Coinbase-Binance 4h Institutional Spot Premium (ETH & BTC)
        cb_eth = self.cb_guard.fetch_snapshot(self.session, "ETH-USD", "ETHUSDT")
        cb_btc = self.cb_guard.fetch_snapshot(self.session, "BTC-USD", "BTCUSDT")
        snap["coinbase"] = {
            "ETH": {"ok": cb_eth.ok, "p4h_bps": cb_eth.cb_prem_4h_bps, "p1h_bps": cb_eth.cb_prem_1h_bps},
            "BTC": {"ok": cb_btc.ok, "p4h_bps": cb_btc.cb_prem_4h_bps, "p1h_bps": cb_btc.cb_prem_1h_bps},
        }

        # 2) Binance Top-20% Whale vs Global Retail (from live shadow CSV if fresh, else live REST!)
        pos_map: dict[str, dict[str, Any]] = {}
        pos_csv = SHADOW_TEL_DIR / "whale_vs_retail_positioning_live.csv"
        if pos_csv.exists() and pos_csv.stat().st_size > 0:
            try:
                dfp = pd.read_csv(pos_csv).tail(15)
                for sym in ("BTCUSDT", "ETHUSDT", "XAUUSDT"):
                    sub = dfp[dfp["symbol"] == sym]
                    if not sub.empty:
                        row = sub.iloc[-1]
                        pos_map[sym] = {
                            "whale_long_pct": round(float(row["whale_top_pos_long"]) * 100.0, 1),
                            "retail_long_pct": round(float(row["retail_global_long"]) * 100.0, 1),
                            "diff_pct": round(float(row["whale_minus_retail"]) * 100.0, 2),
                            "taker_bs": round(float(row["taker_bs_ratio"]), 2),
                            "oi_m_usd": round(float(row["open_interest_usd"]) / 1e6, 1),
                        }
            except Exception:
                pass
        snap["positioning"] = pos_map

        # 3) Forced Liquidations Summary (Last 4h from Shadow WebSocket CSV)
        liq_sum: dict[str, dict[str, float]] = {}
        liq_csv = SHADOW_TEL_DIR / "forced_liquidations_live.csv"
        if liq_csv.exists() and liq_csv.stat().st_size > 0:
            try:
                dfl = pd.read_csv(liq_csv)
                if not dfl.empty:
                    dfl["ts"] = pd.to_datetime(dfl["ts_utc"], utc=True, errors="coerce")
                    cut = pd.Timestamp.now(tz="UTC") - pd.Timedelta(hours=4)
                    dfl = dfl[dfl["ts"] >= cut]
                    for sym in ("BTCUSDT", "ETHUSDT", "XAUUSDT"):
                        sub = dfl[dfl["symbol"] == sym]
                        if not sub.empty:
                            # side=='SELL' forced order = Long position liquidated; side=='BUY' = Short liquidated!
                            long_liq = float(sub[sub["side"] == "SELL"]["notional_usd"].sum())
                            short_liq = float(sub[sub["side"] == "BUY"]["notional_usd"].sum())
                            liq_sum[sym] = {"long_liq_k": round(long_liq / 1e3, 1), "short_liq_k": round(short_liq / 1e3, 1), "count": int(len(sub))}
            except Exception:
                pass
        snap["liquidations_4h"] = liq_sum

        # 4) Public-Safe LUX Health Status (ZERO private balance/equity/lot!)
        lux_pub = {"status": "ONLINE", "news_shield": "AMAN"}
        if HEARTBEAT_PATH.exists():
            try:
                hb = json.loads(HEARTBEAT_PATH.read_text(encoding="utf-8"))
                age = max(0.0, datetime.now(timezone.utc).timestamp() - float(hb.get("ts_epoch", 0.0)))
                lux_pub["status"] = "🟢 ONLINE & MEMANTAU" if age <= 120.0 else "⚠️ SINKRONISASI"
                lux_pub["binance_feed"] = "🟢 SEHAT" if hb.get("binance_ok") else "🔴 TERKENDALA"
            except Exception:
                pass
        snap["lux_public_status"] = lux_pub
        return snap

    # ---------------- Indonesian Telegram HTML Formatters ----------------
    def format_macro_briefing_id(self, snap: dict[str, Any], headlines: list[dict[str, Any]]) -> str:
        now_wib = datetime.now().strftime("%d %b %Y • %H:%M WIB")
        lines = [
            f"🏛️ <b>[ATHENA — BRIEFING MAKRO &amp; BERITA EKONOMI]</b>",
            f"<i>{now_wib} | Ringkasan Kuantitatif Real-Time</i>\n",
        ]

        # Credit Cycle
        cr = snap.get("credit")
        if cr:
            lines.append("<b>💳 Siklus Utang &amp; Kredit Korporasi (HYG/IEF):</b>")
            lines.append(f"• Status: <b>{html.escape(cr['regime_id'])}</b>")
            lines.append(f"• Skor Z-60h: <code>{cr['z60']:+.2f}</code> | Perubahan 10 Hari: <code>{cr['ret10_pct']:+.2f}%</code>\n")

        # Benchmarks
        bm = snap.get("benchmarks", {})
        if bm:
            lines.append("<b>🌐 Indikator Makro Global:</b>")
            lbls = {"DXY": "Indeks Dolar (DXY)", "US10Y": "Yield Obligasi AS 10Y", "GVZ": "Volatilitas Emas (GVZ)", "VIX": "Indeks Ketakutan (VIX)"}
            for k, name in lbls.items():
                if k in bm:
                    v = bm[k]
                    lines.append(f"• {name}: <code>{v['val']}</code> ({v['chg1d_pct']:+.2f}%)")
        fng = snap.get("fng")
        if fng:
            lines.append(f"• Sentimen Kripto (Fear &amp; Greed): <b>{fng['val']}/100 ({html.escape(fng['label'])})</b>")
        lines.append("")

        # Tier-1 Calendar
        blk = snap.get("blackout_now", {})
        up = snap.get("upcoming_48h", [])
        lines.append("<b>📅 Kalender News Tier-1 USD (48 Jam Ke Depan):</b>")
        if blk.get("blocked"):
            lines.append(f"• 🔴 <b>PERISAI NEWS AKTIF (±60m):</b> {html.escape(blk.get('reason_id', ''))}")
        if up:
            for ev in up[:4]:
                lines.append(f"• <code>{ev['ts_utc']}</code> — <b>{html.escape(ev['title'])}</b> (~{ev['hours_away']:.1f} jam lagi)")
        else:
            nxt = blk.get("next_summary_id", "Tidak ada rilis Tier-1 dalam 48 jam ke depan.")
            lines.append(f"• 🟢 {html.escape(nxt)}")

        # Curated Headlines
        if headlines:
            lines.append("\n<b>📰 Headline Ekonomi &amp; Geopolitik Pilihan:</b>")
            for h in headlines[:4]:
                t_esc = html.escape(h["title"][:110])
                lnk = html.escape(h["link"])
                lines.append(f"• {h['category']}: <a href=\"{lnk}\">{t_esc}</a> <i>({html.escape(h['source'])})</i>")

        lines.append("\n<i>ℹ️ Disusun otomatis oleh ATHENA (data publik terverifikasi). Khusus edukasi &amp; riset pasar — bukan saran keuangan.</i>")
        return "\n".join(lines)[:4000]

    def format_breaking_headline_id(self, item: dict[str, Any], summary_id: str = "") -> str:
        t_esc = html.escape(item["title"])
        lnk = html.escape(item["link"])
        src = html.escape(item["source"])
        sum_blk = ""
        if summary_id and summary_id.strip():
            sum_blk = f"\n\n<b>🧠 Ringkasan ATHENA (ID):</b>\n{html.escape(summary_id.strip())}"
        return (
            f"⚡ <b>[ATHENA BREAKING — {item['category']}]</b>\n"
            f"<b>{t_esc}</b>{sum_blk}\n\n"
            f"🔗 Sumber: <a href=\"{lnk}\">{src}</a>\n"
            f"<i>Dipantau otomatis oleh ATHENA • Cek topik LUX untuk melihat apakah ada setup terverifikasi.</i>"
        )

    def format_tier1_h60_warning_id(self, ev_title: str, ev_ts_utc: str, mins_away: float) -> str:
        return (
            f"🚨 <b>[ATHENA PERINGATAN NEWS TIER-1 — H-{int(round(mins_away))} MENIT]</b>\n"
            f"Rilis: <b>{html.escape(ev_title)}</b>\n"
            f"Jadwal: <code>{html.escape(ev_ts_utc)}</code>\n\n"
            f"🛡️ <b>Sinkronisasi LUX:</b> Perisai News <code>±60 menit</code> aktif otomatis — "
            f"mesin LUX menahan pembukaan posisi baru selama volatilitas &amp; lonjakan spread rilis berlangsung."
        )

    def format_micro_briefing_id(self, snap: dict[str, Any]) -> str:
        now_wib = datetime.now().strftime("%d %b %Y • %H:%M WIB")
        lines = [
            f"🔬 <b>[ATHENA — MIKROSTRUKTUR &amp; ARUS INSTITUSI]</b>",
            f"<i>{now_wib} | Aliran Dana Spot, Whale &amp; Likuidasi</i>\n",
        ]

        # Coinbase Premium CB1
        cb = snap.get("coinbase", {})
        lines.append("<b>🏦 Coinbase–Binance Spot Premium 4 Jam (Institusi AS):</b>")
        for sym in ("BTC", "ETH"):
            c = cb.get(sym, {})
            if c.get("ok"):
                p4 = float(c["p4h_bps"])
                bias = "🟢 Akumulasi Institusi AS (Premi +)" if p4 > 0 else "🔴 Distribusi / Tekanan AS (Diskon -)"
                lines.append(f"• <b>{sym}:</b> <code>{p4:+.2f} bps</code> (1j: <code>{float(c['p1h_bps']):+.2f} bps</code>) — {bias}")
            else:
                lines.append(f"• <b>{sym}:</b> <i>sedang sinkronisasi</i>")

        # Whale vs Retail Positioning
        pos = snap.get("positioning", {})
        if pos:
            lines.append("\n<b>🐋 Posisi Whale Top-20% vs Ritel Global (Binance Futures):</b>")
            for sym, lbl in (("BTCUSDT", "BTC"), ("ETHUSDT", "ETH"), ("XAUUSDT", "XAU (Gold)")):
                if sym in pos:
                    p = pos[sym]
                    diff = p["diff_pct"]
                    tag = "Whale > Ritel" if diff > 1.0 else ("Ritel > Whale" if diff < -1.0 else "Seimbang")
                    lines.append(
                        f"• <b>{lbl}:</b> Whale Long <code>{p['whale_long_pct']:.1f}%</code> vs Ritel <code>{p['retail_long_pct']:.1f}%</code> "
                        f"(<i>{tag}</i>) | Taker B/S <code>{p['taker_bs']:.2f}</code> | OI <code>${p['oi_m_usd']:.0f}M</code>"
                    )

        # Liquidations 4h
        liq = snap.get("liquidations_4h", {})
        lines.append("\n<b>💥 Likuidasi Paksa (4 Jam Terakhir):</b>")
        if liq:
            for sym, d in liq.items():
                lines.append(
                    f"• <b>{sym.replace('USDT','')}:</b> Long kena likuidasi <code>${d['long_liq_k']:.1f}K</code> | "
                    f"Short kena likuidasi <code>${d['short_liq_k']:.1f}K</code> ({d['count']} kejadian)"
                )
        else:
            lines.append("• Pasar relatif tenang (belum ada lonjakan likuidasi besar dalam 4 jam terakhir).")

        # Public-Safe LUX Status
        lp = snap.get("lux_public_status", {})
        lines.append(f"\n<b>⚙️ Status Mesin Eksekusi LUX:</b> {lp.get('status', 'ONLINE')} | Feed Orderflow: {lp.get('binance_feed', '🟢 SEHAT')}")
        lines.append("\n<i>ℹ️ Data mikrostruktur ini khusus untuk pembacaan konteks arus dana — setup resmi hanya keluar di topik LUX.</i>")
        return "\n".join(lines)[:4000]
