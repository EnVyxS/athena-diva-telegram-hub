r"""
LUX — Logical Unit Execution: Strictly Read-Only, Sanitized Public Setup & Result Publisher
===========================================================================================
Zero-downtime, zero-interference bridge from LIVE `P32_C5` (`position_history.db`) to
Telegram Forum Topic #3 (`LUX — Setup & Hasil`):

STRICT PRIVACY & SAFETY GUARANTEES (Enforced & Unit-Tested):
  1. Opens `results/live_p32_champion/position_history.db` ONLY via SQLite Read-Only URI
     (`file:...?mode=ro`) — physically CANNOT write, lock, or interfere with LIVE trading!
  2. Strips broker account suffixes (`XAUUSDc` -> `XAUUSD`, `BTCUSDc` -> `BTCUSD`).
  3. NEVER exposes personal account login, balance, equity, lot volume, planned risk USD,
     realized PnL USD/USC, swap USD, D0 budget, or private MT5 ticket number!
  4. Publishes ONLY public quantitative setup parameters: Pair, Direction, Horizon/Engine,
     Entry Price, Stop Loss, Reference Target (RR), Broker TP Cap (6R), Forecast Probability,
     Entry Rationale, and on close: Exit Reason (Bahasa Indonesia), Hold Duration, Realized R,
     MFE/MAE in R, and Cumulative Public R/PF Scoreboard + Educational Disclaimer.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any
from urllib.parse import quote

ROOT = Path(r".")
sys.path.insert(0, str(ROOT / "tools" / "claude_p27_live_champion"))

from indonesian_telegram_formatter import translate_exit_reason_id

DEFAULT_LUX_DB = ROOT / "results" / "live_p32_champion" / "position_history.db"
DEFAULT_LUX_HEARTBEAT = ROOT / "results" / "live_p32_champion" / "daemon_heartbeat.json"


def sanitize_public_symbol(raw_symbol: str) -> str:
    """Convert broker-specific symbols (`XAUUSDc`, `BTCUSDm`) to clean universal ticker (`XAUUSD`)."""
    s = str(raw_symbol or "").strip()
    if len(s) >= 7 and s[-1] in ("c", "m"):
        return s[:-1].upper()
    return s.replace(".raw", "").upper()


def _connect_readonly(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.exists():
        return None
    uri = f"file:{quote(str(db_path.resolve()), safe=':/\\')}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    conn.row_factory = sqlite3.Row
    return conn


def fetch_lux_positions_readonly(
    db_path: Path = DEFAULT_LUX_DB,
    engine_tag: str = "LIVE_P32",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read LIVE_P32 positions & public R-only cumulative stats without writing a single byte to LUX DB!"""
    conn = _connect_readonly(db_path)
    if conn is None:
        return [], {"open_count": 0, "closed_count": 0, "win_rate_pct": 0.0, "sum_r": 0.0, "pf_r": 0.0}
    try:
        rows = conn.execute(
            "SELECT * FROM positions WHERE engine_tag=? ORDER BY open_time_utc ASC;",
            (engine_tag,),
        ).fetchall()
        all_pos = [dict(r) for r in rows]
    finally:
        conn.close()

    closed = [p for p in all_pos if str(p.get("status", "")).startswith("CLOSED") or p.get("status") == "ORPHAN_RECOVERED"]
    n_cl = len(closed)
    wins = sum(1 for p in closed if float(p.get("realized_r", 0.0)) > 0.0)
    sum_r = sum(float(p.get("realized_r", 0.0)) for p in closed)
    gp_r = sum(float(p.get("realized_r", 0.0)) for p in closed if float(p.get("realized_r", 0.0)) > 0.0)
    gl_r = sum(abs(float(p.get("realized_r", 0.0))) for p in closed if float(p.get("realized_r", 0.0)) <= 0.0)
    pf_r = (gp_r / gl_r) if gl_r > 1e-9 else (99.0 if gp_r > 0.0 else 0.0)
    stats = {
        "open_count": sum(1 for p in all_pos if p.get("status") == "OPEN"),
        "closed_count": n_cl,
        "win_rate_pct": round(100.0 * wins / n_cl, 1) if n_cl else 0.0,
        "sum_r": round(sum_r, 2),
        "pf_r": round(pf_r, 2),
    }
    return all_pos, stats


def format_lux_public_setup_id(pos: dict[str, Any]) -> str:
    """Format strictly sanitized public setup alert for Telegram Topic #3 (`LUX — Setup & Hasil`)."""
    sym = sanitize_public_symbol(pos.get("symbol", ""))
    hor = str(pos.get("horizon", "M30")).upper()
    side = int(pos.get("side", 1))
    icon = "🟢" if side == 1 else "🔴"
    side_lbl = "BELI (BUY)" if side == 1 else "JUAL (SELL)"

    entry = float(pos.get("entry_fill_px", 0.0))
    sl = float(pos.get("initial_sl", 0.0))
    tp_cap = float(pos.get("initial_tp", 0.0))
    sl_d = abs(entry - sl)
    tp_ref = entry + side * (2.0 * sl_d)
    p_tp = float(pos.get("forecast_p_tp", 0.0)) * 100.0
    ev_r = float(pos.get("forecast_ev_r", 0.0))
    fc = str(pos.get("forecast_summary", "") or "-")
    reasons_raw = str(pos.get("entry_reason", "") or "").split(" | ")
    reasons_fmt = "\n".join(f"• {html.escape(r.strip())}" for r in reasons_raw if r.strip()) or "• Terverifikasi mesin kuantitatif LUX P32_C5."

    dec = 2 if sym in ("BTCUSD", "ETHUSD", "XAUUSD") else 3
    return (
        f"{icon} <b>[LUX — SETUP TERVERIFIKASI: {sym} {side_lbl}]</b>\n"
        f"Timeframe: <code>{hor}</code> | Sistem: <code>LUX P32_C5 Quantitative</code>\n\n"
        f"<b>📌 Parameter Setup (Berbasis 1R):</b>\n"
        f"• Harga Referensi Entry: <code>{entry:.{dec}f}</code>\n"
        f"• Batas Invalidasi (SL): <code>{sl:.{dec}f}</code> (Risiko <code>1,0R</code>)\n"
        f"• Target Referensi (2R): <code>{tp_ref:.{dec}f}</code> | Cap TP Maks (6R): <code>{tp_cap:.{dec}f}</code>\n"
        f"• Manajemen Posisi: <i>Trailing Chandelier adaptif + Signal Decay (tanpa BEP/SL+ prematur)</i>\n\n"
        f"<b>🔮 Proyeksi Probabilitas Internal:</b>\n"
        f"• Estimasi P(TP): <b>{p_tp:.1f}%</b> | Expected Value: <b>{ev_r:+.2f}R</b>\n"
        f"• Ringkasan: <code>{html.escape(fc)}</code>\n\n"
        f"<b>📋 Dasar Sinyal Kuantitatif:</b>\n{reasons_fmt}\n\n"
        f"<i>⚠️ Disclaimer: Output otomatis riset kuantitatif LUX khusus edukasi &amp; referensi analisis. "
        f"Bukan ajakan beli/jual dan bukan jaminan profit. Selalu sesuaikan risiko dengan modal masing-masing.</i>"
    )[:4000]


def format_lux_public_close_id(pos: dict[str, Any], public_stats: dict[str, Any]) -> str:
    """Format strictly sanitized public close update (R-multiple ONLY — ZERO private USD/lot/ticket!)."""
    sym = sanitize_public_symbol(pos.get("symbol", ""))
    hor = str(pos.get("horizon", "M30")).upper()
    side = int(pos.get("side", 1))
    side_lbl = "BELI" if side == 1 else "JUAL"
    r_val = float(pos.get("realized_r", 0.0))
    icon = "✅" if r_val >= 0.0 else "🛑"
    rsn_id = translate_exit_reason_id(str(pos.get("exit_reason", "")))
    dec = 2 if sym in ("BTCUSD", "ETHUSD", "XAUUSD") else 3

    return (
        f"{icon} <b>[LUX — HASIL PENUTUPAN: {sym} {side_lbl} ({hor})]</b>\n"
        f"Alasan Tutup: <b>{html.escape(rsn_id)}</b>\n"
        f"Harga: <code>{float(pos.get('entry_fill_px', 0.0)):.{dec}f}</code> ➜ <code>{float(pos.get('exit_price', 0.0)):.{dec}f}</code> "
        f"(Durasi: <code>{float(pos.get('hold_min', 0.0)):.0f} menit</code>)\n"
        f"Hasil (Berbasis Risiko 1R): <b>{r_val:+.2f}R</b>\n"
        f"Puncak / Tarikan Maks (MFE/MAE): <code>{float(pos.get('mfe_r', 0.0)):+.2f}R</code> / <code>{float(pos.get('mae_r', 0.0)):+.2f}R</code>\n\n"
        f"<b>📊 Rekam Jejak Publik LUX P32_C5 (Berbasis R):</b>\n"
        f"• Total Selesai: <code>{public_stats['closed_count']}</code> setup | Win Rate: <b>{public_stats['win_rate_pct']:.1f}%</b>\n"
        f"• Akumulasi R: <b>{public_stats['sum_r']:+.2f}R</b> | Profit Factor (R): <b>{public_stats['pf_r']:.2f}</b>\n\n"
        f"<i>ℹ️ Seluruh hasil dicatat transparan (menang maupun kalah) secara otomatis dari mesin LUX.</i>"
    )[:4000]


def build_lux_analyst_context_readonly(
    db_path: Path = DEFAULT_LUX_DB,
    heartbeat_path: Path = DEFAULT_LUX_HEARTBEAT,
    engine_tag: str = "LIVE_P32",
) -> str:
    """
    Build a strictly sanitized, read-only LUX quantitative context block for DIVA AI Analyst.
    NEVER exposes private balance, equity USD/USC, lot volume, MT5 ticket, PID, or broker suffixes!
    """
    positions, stats = fetch_lux_positions_readonly(db_path=db_path, engine_tag=engine_tag)
    hb_flags = "Feed status tidak terbaca"
    try:
        if Path(heartbeat_path).exists():
            hb = json.loads(Path(heartbeat_path).read_text(encoding="utf-8"))
            hb_flags = (
                f"OpenSetupAktif={int(hb.get('open_live', 0))} | "
                f"Binance={'OK' if hb.get('binance_ok') else 'GANGGUAN'} | "
                f"CoinbaseCB1={'OK' if hb.get('cb_ok') else 'GANGGUAN'} | "
                f"NewsShield={'AMAN' if hb.get('news_ok') else 'BLACKOUT/WASPADA'} | "
                f"LiqWS={str(hb.get('liq_ws', '-'))}"
            )
    except Exception:
        pass

    recent_lines: list[str] = []
    for p in positions[-5:]:
        sym = sanitize_public_symbol(p.get("symbol", ""))
        hor = str(p.get("horizon", "")).upper()
        side_s = "BUY" if int(p.get("side", 1)) == 1 else "SELL"
        st = str(p.get("status", ""))
        r_val = float(p.get("realized_r", 0.0))
        ent = float(p.get("entry_fill_px", 0.0))
        sl = float(p.get("initial_sl", 0.0))
        rsn = str(p.get("entry_reason", ""))[:90]
        if st == "OPEN":
            recent_lines.append(f"  - AKTIF: {sym} {side_s} ({hor}) Entry={ent:.2f} SL={sl:.2f} | {rsn}")
        else:
            ex_rsn = translate_exit_reason_id(str(p.get("exit_reason", "")))
            recent_lines.append(f"  - SELESAI: {sym} {side_s} ({hor}) Hasil={r_val:+.2f}R ({ex_rsn})")

    recent_block = "\n".join(recent_lines) if recent_lines else "  - Belum ada posisi tercatat pada sesi P32_C5 berjalan."
    return (
        "METODOLOGI LUX P32_C5:\n"
        "- Aset & TF: XAUUSD (M3/M5/H1 + HTF H1/H4, ER>=35%, VWAP-Z, CVD), XAGUSD (M30 + H4), "
        "BTCUSD (M30 & H4 + W1 + Coinbase CB1), ETHUSD (M30 + H4/W1 + CB1).\n"
        "- Disiplin Risiko: Tier-1 News Blackout ±60m, Trailing Chandelier adaptif + Signal Decay (tanpa BEP prematur), risiko 1R.\n"
        f"- Status Mesin LUX Real-Time: {hb_flags}\n"
        f"- Rekam Publik LUX (Berbasis R): Open={stats.get('open_count', 0)} | Closed={stats.get('closed_count', 0)} | "
        f"WR={stats.get('win_rate_pct', 0.0):.1f}% | Akumulasi={stats.get('sum_r', 0.0):+.2f}R | PF(R)={stats.get('pf_r', 0.0):.2f}\n"
        f"- Riwayat Setup Publik Terbaru:\n{recent_block}"
    )


def format_lux_weekly_scorecard_id(
    db_path: Path = DEFAULT_LUX_DB,
    engine_tag: str = "LIVE_P32",
) -> str:
    """Strictly read-only, sanitized R-only Weekly Transparent Scorecard for Topic #5 LUX."""
    from datetime import datetime, timedelta, timezone

    now_utc = datetime.now(timezone.utc)
    now_wib = now_utc + timedelta(hours=7)
    week_ago = now_utc - timedelta(days=7)
    positions, all_stats = fetch_lux_positions_readonly(db_path=db_path, engine_tag=engine_tag)

    wk_closed = []
    for p in positions:
        st = str(p.get("status", ""))
        if not (st.startswith("CLOSED") or st == "ORPHAN_RECOVERED"):
            continue
        ts_raw = str(p.get("close_time_utc") or p.get("open_time_utc") or "")
        try:
            if ts_raw and datetime.fromisoformat(ts_raw.replace("Z", "+00:00")) >= week_ago:
                wk_closed.append(p)
        except ValueError:
            continue

    n_wk = len(wk_closed)
    wins_wk = sum(1 for p in wk_closed if float(p.get("realized_r", 0.0)) > 0.0)
    sum_r_wk = sum(float(p.get("realized_r", 0.0)) for p in wk_closed)
    wr_wk = (100.0 * wins_wk / n_wk) if n_wk else 0.0

    wk_lines = []
    for p in wk_closed[-6:]:
        sym = sanitize_public_symbol(p.get("symbol", ""))
        hor = str(p.get("horizon", "")).upper()
        side_s = "BUY" if int(p.get("side", 1)) == 1 else "SELL"
        rv = float(p.get("realized_r", 0.0))
        ic = "✅" if rv >= 0 else "🛑"
        wk_lines.append(f"• {ic} <b>{sym} {side_s} ({hor}):</b> <code>{rv:+.2f}R</code>")
    detail_blk = "\n".join(wk_lines) if wk_lines else "• <i>Pekan selektif — mesin menahan entry karena filter chop/tren/news tidak terpenuhi (0 setup dipaksakan).</i>"

    return (
        f"📅 <b>[LUX — REKAP MINGGUAN TRANSPARAN (P32_C5)]</b>\n"
        f"<i>Per {now_wib.strftime('%d %b %Y • %H:%M WIB')} | Seluruh angka berbasis 1R (tanpa saldo pribadi)</i>\n\n"
        f"<b>📊 Kinerja 7 Hari Terakhir:</b>\n"
        f"• Setup Selesai: <code>{n_wk}</code> | Win Rate: <b>{wr_wk:.1f}%</b> | Hasil Pekan Ini: <b>{sum_r_wk:+.2f}R</b>\n"
        f"{detail_blk}\n\n"
        f"<b>🏆 Rekam Jejak Kumulatif Publik LUX P32_C5:</b>\n"
        f"• Posisi Aktif: <code>{all_stats.get('open_count', 0)}</code> | Total Selesai: <code>{all_stats.get('closed_count', 0)}</code>\n"
        f"• Win Rate Total: <b>{all_stats.get('win_rate_pct', 0.0):.1f}%</b> | Akumulasi: <b>{all_stats.get('sum_r', 0.0):+.2f}R</b> | PF (R): <b>{all_stats.get('pf_r', 0.0):.2f}</b>\n\n"
        f"<i>ℹ️ Transparansi penuh: minggu sepi, menang, maupun drawdown dicatat apa adanya dari sistem LUX. "
        f"Edukasi &amp; riset kuantitatif — bukan jaminan profit masa depan.</i>"
    )[:4000]
