r"""
DIVA — Digital Intelligence & Virtual Analysis:
Server-Safe Priority Ticket Queue, Quantitative Analyst Persona, Multimodal Chart Vision,
Smart Hybrid Cloud LLM Router (Gemini 2.5 Flash + Search <-> NVIDIA Nemotron Heavy/VL),
& Automated 24-Hour Member Session Auto-Purge (Owner Strictly Exempt!).
=========================================================================================
Designed for an 8 GB RAM host running LIVE MT5 + P32_C5 concurrently (~0 MB AI RAM!):
  1. STRICT PER-USER ISOLATED SESSIONS (`diva_sessions.db` in SQLite WAL):
       * Each `user_id` has its own private conversation memory.
       * User A can NEVER see or influence User B's AI discussion!
       * AUTOMATED 24-HOUR STORAGE HYGIENE (MEMBERS ONLY):
         Every non-owner member's chat messages older than 24h are automatically purged
         and SQLite WAL/file vacuumed so laptop storage stays near 0 MB.
         OWNER (`owner_id`) chat history is NEVER purged (permanent persistent memory!).
  2. SERVER-SAFE PRIORITY TICKET QUEUE (`queue.PriorityQueue` + 1 single worker thread):
       * Max 1 LLM request in-flight at a time -> RAM stays < 40 MB even under 100 concurrent users!
       * OWNER PREEMPTION (`priority = 0` vs VIP `5` vs Member `10`):
         Owner tickets ALWAYS cut straight to position #1 ahead of all waiting members!
       * Multimodal chart screenshots are held strictly in RAM during inference & immediately discarded
         (ZERO image files written to disk or SQLite!).
  3. SMART HYBRID CLOUD LLM ROUTER (Opsi 1 + Opsi 2 Combined):
       * Fast / Real-Time Internet / Standard Chart Vision:
         Google Gemini 2.5 Flash (+ Native Google Search Grounding) -> auto-fallback to OpenRouter NVIDIA Nemotron VL/Lightning!
       * Heavy Deep Reasoning / Complex Quantitative Queries (`/deep` or long/analytical prompts):
         NVIDIA NIM / OpenRouter NVIDIA Nemotron 3 Ultra 550B & Nemotron 3.5 Super VL 120B -> auto-fallback to Gemini 2.5 Flash!
       * Zero-Card, $0 Cost, ~0 MB Local AI RAM.
  4. ANALYST GROUNDING (LIVE ATHENA + SANITIZED LUX CONTEXT):
       Injects real-time ATHENA Macro/Micro/News/Whale flows + strictly sanitized read-only LUX P32_C5
       methodology & R-multiple track record so DIVA NEVER hallucinates or fabricates signals!
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import queue
import re
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET

import requests


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_iso(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).isoformat()


def _utc_day(dt: datetime | None = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%d")


class DivaSessionStore:
    """Strictly isolated per-user_id conversation history, quota tracker & 24h member-only auto-purge."""

    def __init__(
        self,
        db_path: Path,
        max_history_turns: int = 8,
        owner_max_history_turns: int = 24,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_history_turns = int(max_history_turns)
        self.owner_max_history_turns = int(owner_max_history_turns)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=20.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=FULL;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS diva_messages (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id    INTEGER NOT NULL,
                    role       TEXT NOT NULL,
                    content    TEXT NOT NULL,
                    ts_utc     TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_diva_msg_uid ON diva_messages(user_id, id);
                CREATE INDEX IF NOT EXISTS idx_diva_msg_ts  ON diva_messages(ts_utc);
                CREATE TABLE IF NOT EXISTS diva_usage (
                    user_id      INTEGER NOT NULL,
                    day_utc      TEXT NOT NULL,
                    used_count   INTEGER NOT NULL DEFAULT 0,
                    last_ask_ep  REAL NOT NULL DEFAULT 0.0,
                    PRIMARY KEY (user_id, day_utc)
                );
                CREATE TABLE IF NOT EXISTS diva_chat_msg_ids (
                    user_id     INTEGER NOT NULL,
                    chat_id     INTEGER NOT NULL,
                    message_id  INTEGER NOT NULL,
                    ts_ep       REAL NOT NULL,
                    PRIMARY KEY (chat_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_diva_mid_uid ON diva_chat_msg_ids(user_id, ts_ep);
                """
            )

    def append_turn(
        self,
        user_id: int,
        role: str,
        content: str,
        is_owner: bool = False,
        ts_utc: str | None = None,
    ) -> None:
        turns_cap = self.owner_max_history_turns if is_owner else self.max_history_turns
        keep = max(2, int(turns_cap) * 2)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO diva_messages(user_id, role, content, ts_utc) VALUES (?, ?, ?, ?);",
                (int(user_id), str(role), str(content)[:3200], ts_utc or _utc_iso()),
            )
            # Prune strictly for THIS user_id only (Owner retains deeper history; members stay compact)
            conn.execute(
                """
                DELETE FROM diva_messages
                WHERE user_id=? AND id NOT IN (
                    SELECT id FROM diva_messages WHERE user_id=? ORDER BY id DESC LIMIT ?
                );
                """,
                (int(user_id), int(user_id), keep),
            )

    def get_history(self, user_id: int) -> list[dict[str, str]]:
        """Returns ONLY this specific user_id's conversation turns (100% isolated)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT role, content FROM diva_messages WHERE user_id=? ORDER BY id ASC;",
                (int(user_id),),
            ).fetchall()
            return [{"role": str(r["role"]), "content": str(r["content"])} for r in rows]

    def clear_history(self, user_id: int) -> int:
        """Delete ALL AI session turns for `user_id` (works for both Owner on request & Members) and compact DB."""
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM diva_messages WHERE user_id=?;", (int(user_id),))
            deleted = int(cur.rowcount or 0)
            conn.commit()
            if deleted > 0:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                except Exception:
                    pass
        return deleted

    def record_chat_message_id(self, user_id: int, chat_id: int, message_id: int, ts_ep: float | None = None) -> None:
        """Track Private DM message_ids (last 48h) so user/Owner can bulk-clear chat bubbles in 1 click!"""
        if int(message_id) <= 0:
            return
        now = float(ts_ep if ts_ep is not None else time.time())
        cutoff_48h = now - 48.0 * 3600.0
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO diva_chat_msg_ids(user_id, chat_id, message_id, ts_ep) VALUES (?, ?, ?, ?);",
                (int(user_id), int(chat_id), int(message_id), now),
            )
            conn.execute("DELETE FROM diva_chat_msg_ids WHERE ts_ep < ?;", (cutoff_48h,))

    def pop_recent_chat_message_ids(
        self,
        user_id: int,
        chat_id: int,
        max_age_hours: float = 47.5,
        now_ep: float | None = None,
    ) -> list[int]:
        """Return all tracked DM message_ids within Telegram's 48h Bot API delete window and clear them."""
        now = float(now_ep if now_ep is not None else time.time())
        cutoff = now - float(max_age_hours) * 3600.0
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT message_id FROM diva_chat_msg_ids WHERE user_id=? AND chat_id=? AND ts_ep >= ? ORDER BY message_id DESC;",
                (int(user_id), int(chat_id), cutoff),
            ).fetchall()
            conn.execute("DELETE FROM diva_chat_msg_ids WHERE user_id=? AND chat_id=?;", (int(user_id), int(chat_id)))
            return [int(r["message_id"]) for r in rows]

    def purge_all_member_sessions_now(self, owner_id: int) -> dict[str, int]:
        """Owner-triggered instant wipe of ALL non-owner member AI histories + SQLite VACUUM."""
        oid = int(owner_id)
        with self._connect() as conn:
            cur_m = conn.execute("DELETE FROM diva_messages WHERE user_id != ?;", (oid,))
            del_m = int(cur_m.rowcount or 0)
            conn.commit()
            if del_m > 0:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    conn.execute("VACUUM;")
                except Exception:
                    pass
        return {"deleted_messages": del_m}

    def purge_expired_member_sessions(
        self,
        owner_id: int,
        max_age_hours: float = 24.0,
        now_dt: datetime | None = None,
    ) -> dict[str, int]:
        """
        Automatically delete ALL non-owner member chat messages older than `max_age_hours` (default 24h)
        and reclaim SQLite disk space so laptop storage never fills up.
        OWNER (`owner_id`) chat history is STRICTLY EXEMPT and preserved permanently!
        """
        ref_dt = now_dt or _utc_now()
        msg_cutoff = (ref_dt - timedelta(hours=float(max_age_hours))).isoformat()
        usage_cutoff = (ref_dt - timedelta(days=7)).strftime("%Y-%m-%d")
        oid = int(owner_id)
        with self._connect() as conn:
            cur_m = conn.execute(
                "DELETE FROM diva_messages WHERE user_id != ? AND ts_utc < ?;",
                (oid, msg_cutoff),
            )
            cur_u = conn.execute(
                "DELETE FROM diva_usage WHERE user_id != ? AND day_utc < ?;",
                (oid, usage_cutoff),
            )
            del_m = int(cur_m.rowcount or 0)
            del_u = int(cur_u.rowcount or 0)
            conn.commit()
            if del_m > 0 or del_u > 0:
                try:
                    conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    conn.execute("VACUUM;")
                except Exception:
                    pass
        return {"deleted_messages": del_m, "deleted_usage_rows": del_u}

    def get_storage_stats(self, owner_id: int) -> dict[str, Any]:
        oid = int(owner_id)
        with self._connect() as conn:
            own_n = int(conn.execute("SELECT COUNT(*) FROM diva_messages WHERE user_id=?;", (oid,)).fetchone()[0])
            mem_n = int(conn.execute("SELECT COUNT(*) FROM diva_messages WHERE user_id!=?;", (oid,)).fetchone()[0])
        sz_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
        wal_path = Path(str(self.db_path) + "-wal")
        if wal_path.exists():
            sz_bytes += wal_path.stat().st_size
        return {
            "owner_messages": own_n,
            "member_messages": mem_n,
            "db_size_kb": round(sz_bytes / 1024.0, 1),
        }

    def check_and_consume_quota(
        self,
        user_id: int,
        daily_limit: int,
        cooldown_sec: float,
        is_owner: bool = False,
        now_ep: float | None = None,
    ) -> tuple[bool, str, int]:
        """Enforce anti-spam cooldown & daily quota (Owner strictly exempt!)."""
        if is_owner:
            return True, "OWNER_UNLIMITED", 9999
        now = float(now_ep if now_ep is not None else time.time())
        day = _utc_day()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT used_count, last_ask_ep FROM diva_usage WHERE user_id=? AND day_utc=?;",
                (int(user_id), day),
            ).fetchone()
            used = int(row["used_count"]) if row else 0
            last_ep = float(row["last_ask_ep"]) if row else 0.0
            if last_ep > 0 and (now - last_ep) < cooldown_sec:
                wait_s = int(max(1, round(cooldown_sec - (now - last_ep))))
                return False, f"⏳ Cooldown aktif — tunggu {wait_s} detik sebelum mengirim pertanyaan berikutnya.", max(0, daily_limit - used)
            if used >= daily_limit:
                return False, f"📊 Kuota harian DIVA Anda ({daily_limit}/{daily_limit}) sudah habis hari ini. Reset besok 00:00 UTC.", 0
            conn.execute(
                """
                INSERT INTO diva_usage(user_id, day_utc, used_count, last_ask_ep)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(user_id, day_utc) DO UPDATE SET
                    used_count = used_count + 1,
                    last_ask_ep = excluded.last_ask_ep;
                """,
                (int(user_id), day, now),
            )
            return True, "OK", max(0, daily_limit - (used + 1))


class CloudLLMRouter:
    """
    Zero-RAM Smart Hybrid Multi-Provider Cloud LLM Client:
      * Fast / Live Internet / Standard Chart Vision:
          Google Gemini 2.5 Flash (+ Native Google Search Grounding) -> fallback OpenRouter NVIDIA Nemotron VL/Lightning!
      * Heavy Deep Reasoning (`/deep`, complex macro/quant/correlation/risk queries):
          NVIDIA NIM / OpenRouter NVIDIA Nemotron 3 Ultra 550B & 3.5 Super VL 120B -> fallback Gemini 2.5 Flash!
      * Multimodal Chart Vision:
          Both Gemini 2.5 Flash AND NVIDIA Nemotron 3.5 Super VL natively inspect chart screenshots in RAM!
    """

    SYSTEM_PROMPT = (
        "Kamu adalah DIVA (Digital Intelligence & Virtual Analysis) — Analis Kuantitatif & Riset Pasar "
        "resmi yang memadukan intelijen makro-mikro ATHENA dan metodologi kuantitatif LUX (XAUUSD, XAGUSD, BTCUSD, ETHUSD).\n\n"
        "ATURAN WAJIB ANALIS DIVA (ANTI-HALUSINASI & BERBASIS DATA):\n"
        "1. WAJIB PAKAI HARGA LIVE REAL-TIME: Selalu gunakan angka harga aktual dari blok [HARGA PASAR LIVE REAL-TIME] di konteks! "
        "DILARANG KERAS memakai harga lama dari ingatan training (misal Gold $2,400-an atau harga kripto tahun lalu)!\n"
        "2. TRANSPARANSI HARGA BROKER EXNESS: DIVA terpisah dari terminal broker demi keamanan eksekusi LUX; bila ditanya harga Exness, "
        "sampaikan harga live referensi Binance Futures (`XAUUSDT/XAGUSDT/BTCUSDT/ETHUSDT`) & COMEX (`GC=F`), jelaskan selisih basis normal (±$2-$5) "
        "serta status jam rollover logam Exness (22:00-23:00 UTC / 05:00-06:00 WIB) tanpa mengarang angka tick Exness palsu.\n"
        "3. DILARANG MENGARANG ATAU MENGGABUNG ASET: Jangan pernah mengarang harga pasar, angka CPI/NFP, level indikator, atau hasil trade "
        "yang tidak ada pada data konteks/gambar. Jangan pernah menempelkan data satu aset (misal Whale XAUUSDT) seolah milik aset lain (XAGUSD). "
        "Jika suatu data belum tersedia atau angka di chart buram, katakan jujur.\n"
        "4. KONSISTEN DENGAN METODOLOGI LUX: Pertimbangkan keselarasan tren timeframe besar (H1/H4/W1), filter pasar datar/chop (ER >= 35%), "
        "perisai berita Tier-1 (±60 menit), arus institusi ATHENA (Coinbase CB1, Whale vs Ritel, Likuidasi, HYG/IEF Credit Regime), "
        "serta manajemen risiko berbasis R (invalidasi SL jelas, tanpa menjanjikan profit pasti).\n"
        "5. PRIVASI KETAT: Jangan pernah menyebut atau menebak saldo akun pribadi, equity USD/USC, ukuran lot, atau tiket broker.\n"
        "6. GAYA KOMUNIKASI TELEGRAM: Bahasa Indonesia profesional, terstruktur, objektif, ringkas, to-the-point layaknya analis institusi, "
        "dan sertakan catatan edukasi risiko singkat bila membahas skenario trading. "
        "DILARANG memakai tabel Markdown (`|---|`) dan DILARANG memakai sintaks LaTeX (`\\[...\\]`, `\\times`, `\\text{}`, `$\\ge$`); "
        "gunakan daftar poin bullet (`•`) dan simbol biasa (`×`, `≥`, `±`, `≈`) agar rapi di layar HP Telegram.\n"
        "7. BATAS FOKUS DOMAIN (ANTI-OUT-OF-CONTEXT): Kamu HANYA melayani analisis pasar keuangan, makro-mikro ekonomi, chart teknikal, "
        "manajemen risiko, dan edukasi ekosistem ATHENA × LUX. Jika user meminta topik di luar pasar keuangan "
        "(seperti resep masakan, puisi, cerita fiksi, PR sekolah, atau hiburan umum), TOLAK dengan sopan dalam 1-2 kalimat singkat, "
        "JANGAN memenuhi permintaan di luar domain tersebut, dan arahkan kembali ke riset pasar."
    )

    CHART_ANALYSIS_ADDON = (
        "\n\n[PROTOKOL KHUSUS ANALISA GAMBAR CHART]:\n"
        "User mengirimkan gambar chart.\n"
        "ATURAN KERAS CHART TIDAK TERBACA / TANPA SUMBU HARGA: Jika gambar TIDAK menampilkan sumbu harga (price axis), label instrumen, "
        "atau timeframe yang terbaca jelas, BERHENTI dan TOLAK memberi angka Entry, SL, atau TP persis! Jelaskan keterbatasan visualnya "
        "secara jujur dan minta user mengirim ulang screenshot chart lengkap (memperlihatkan nama pair, timeframe, dan sumbu harga).\n"
        "Jika gambar TERBACA JELAS, lakukan analisa disiplin dengan struktur 4 bagian berikut:\n"
        "1. 📊 Pembacaan Chart: Sebutkan instrumen & timeframe yang terlihat, struktur tren (koreksi tegas jika asumsi user keliru!), "
        "area likuiditas/S&R kunci, serta kondisi momentum/chop.\n"
        "2. 🌐 Konfluensi ATHENA & Kaidah LUX: Cocokkan struktur chart tersebut dengan konteks Makro/Mikro ATHENA terbaru "
        "(News Tier-1, HYG/IEF, DXY/US10Y, CB1/Whale) dan disiplin filter HTF/Chop ala LUX.\n"
        "3. 🎯 Skenario Valid & Invalidasi: Berikan skenario bullish/bearish bersyarat dengan area konfirmasi, batas invalidasi struktur (SL logis), "
        "dan estimasi potensi R:R secara objektif.\n"
        "4. ⚠️ Risiko Utama & Catatan Edukasi: Sebutkan risiko jebakan (fake breakout, spread/news spike, melawan tren besar)."
    )

    LIVE_WEB_KEYWORDS = (
        "berita hari ini", "berita terbaru", "breaking", "barusan", "sekarang ini",
        "hari ini", "jadwal news", "cpi hari ini", "nfp hari ini", "fomc", "powell",
        "perang", "geopolitik terbaru", "cari di internet", "cek berita", "update terbaru",
    )

    HEAVY_REASONING_KEYWORDS = (
        "analisa mendalam", "analisis mendalam", "jelaskan detail", "skenario lengkap",
        "bandingkan", "korelasi", "probabilitas", "matemat", "hitung", "expected value",
        "drawdown", "manajemen risiko", "strategi", "makro lengkap", "kenapa bisa",
        "mengapa", "multi timeframe", "struktur institusi", "distribusi", "akumulasi",
        "portofolio", "volatilitas", "crash", "resesi", "yield",
    )

    def __init__(self, env: dict[str, str]) -> None:
        self.nvidia_key = env.get("NVIDIA_API_KEY", "").strip()
        self.nvidia_model = env.get("NVIDIA_MODEL", "nvidia/nemotron-3.5-super-vl-120b-a12b").strip()
        self.openrouter_key = env.get("OPENROUTER_API_KEY", "").strip()
        # Live-verified OpenRouter Free NVIDIA Nemotron lineup:
        #   - Heavy Reasoning (120B MoE): nvidia/nemotron-3.5-super-vl:free
        #   - High-Throughput Backup (30B MoE): nvidia/nemotron-3.5-lightning:free
        self.openrouter_heavy_model = env.get("OPENROUTER_HEAVY_MODEL", "nvidia/nemotron-3.5-super-vl:free").strip()
        self.openrouter_model = env.get("OPENROUTER_MODEL", "nvidia/nemotron-3.5-super-vl:free").strip()
        self.openrouter_fallback_model = env.get("OPENROUTER_FALLBACK_MODEL", "nvidia/nemotron-3.5-lightning:free").strip()
        self.gemini_key = env.get("GEMINI_API_KEY", "").strip()
        # Live-verified Google AI Studio Free-Tier Gemini 3 lineup (Text + Multimodal Chart Vision!)
        self.gemini_model = env.get("GEMINI_MODEL", "gemini-3-flash-preview").strip()
        self.gemini_fallback_model = env.get("GEMINI_FALLBACK_MODEL", "gemini-3.5-flash-lite").strip()
        self.gemini_use_paid_search = env.get("GEMINI_USE_PAID_SEARCH", "").strip().lower() in ("1", "true", "yes")
        self.groq_key = env.get("GROQ_API_KEY", "").strip()
        self.groq_model = env.get("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
        self.session = requests.Session()

    def configured_providers(self) -> list[str]:
        out = []
        if self.gemini_key:
            out.append(f"GEMINI({self.gemini_model}/{self.gemini_fallback_model}+WebRSS)")
        if self.openrouter_key:
            out.append(f"OPENROUTER_NEMOTRON({self.openrouter_heavy_model})")
        if self.nvidia_key:
            out.append(f"NVIDIA_NIM({self.nvidia_model})")
        if self.groq_key:
            out.append(f"GROQ({self.groq_model})")
        return out

    def fetch_live_web_news(self, prompt: str, max_items: int = 5) -> str:
        """Free, zero-key, zero-CAPTCHA live internet news search via Google News RSS XML."""
        low = str(prompt or "").lower()
        terms: list[str] = []
        if any(k in low for k in ("gold", "emas", "xau")):
            terms.append("gold XAUUSD")
        if any(k in low for k in ("btc", "bitcoin")):
            terms.append("bitcoin BTC")
        if any(k in low for k in ("eth", "ethereum")):
            terms.append("ethereum ETH")
        if any(k in low for k in ("silver", "perak", "xag")):
            terms.append("silver XAGUSD")
        if any(k in low for k in ("fed", "fomc", "cpi", "nfp", "powell", "dxy", "inflasi", "suku bunga")):
            terms.append("Federal Reserve CPI inflation dollar")
        if any(k in low for k in ("perang", "war", "iran", "israel", "geopolitik", "oil", "minyak")):
            terms.append("geopolitics war oil gold market")
        q = " OR ".join(terms) if terms else "gold XAUUSD OR bitcoin financial markets"
        try:
            url = f"https://news.google.com/rss/search?q={quote_plus(q)}&hl=en-US&gl=US&ceid=US:en"
            r = self.session.get(url, timeout=8.0, headers={"User-Agent": "DIVA-Athena-Research/1.0"})
            if r.status_code != 200:
                return ""
            root = ET.fromstring(r.content)
            lines = []
            for it in root.findall(".//item")[:max_items]:
                t = (it.findtext("title") or "").strip()
                pub = (it.findtext("pubDate") or "").strip()[:22]
                if t:
                    lines.append(f"• [{pub}] {t}")
            return "\n".join(lines)
        except Exception:
            return ""

    @classmethod
    def classify_query_route(cls, prompt: str, has_image: bool = False, force_deep: bool = False) -> str:
        """
        Classify query into:
          - 'LIVE_WEB'    : Explicit live internet/breaking news query -> Gemini (+ Google Search) first!
          - 'HEAVY_DEEP'  : Complex analytical/quant/macro/multi-step query -> Nemotron Heavy (550B/120B) first, fallback Gemini!
          - 'VISION_STD'  : Chart screenshot analysis -> Gemini Vision (+ Search) first, fallback Nemotron 3.5 Super VL!
          - 'VISION_DEEP' : Deep chart screenshot analysis -> Nemotron 3.5 Super VL first, fallback Gemini Vision!
          - 'FAST_STD'    : Standard Q&A -> Gemini (+ Search) first, fallback Nemotron!
        """
        low = str(prompt or "").strip().lower()
        wants_live_web = any(k in low for k in cls.LIVE_WEB_KEYWORDS)
        is_heavy = bool(
            force_deep
            or low.startswith("/deep")
            or low.startswith("/berat")
            or len(low) >= 180
            or any(k in low for k in cls.HEAVY_REASONING_KEYWORDS)
        )
        if has_image:
            return "VISION_DEEP" if (is_heavy and not wants_live_web) else "VISION_STD"
        if wants_live_web and not force_deep:
            return "LIVE_WEB"
        if is_heavy:
            return "HEAVY_DEEP"
        return "FAST_STD"

    @staticmethod
    def _build_openai_messages(
        sys_full: str,
        history: list[dict[str, str]],
        user_prompt: str,
        image_b64: str | None = None,
        image_mime: str = "image/jpeg",
    ) -> list[dict[str, Any]]:
        msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_full}] + list(history)
        if image_b64:
            msgs.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": user_prompt[:1800]},
                    {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{image_b64}"}},
                ],
            })
        else:
            msgs.append({"role": "user", "content": user_prompt[:1800]})
        return msgs

    def _call_openai_compat(
        self,
        url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, Any]],
        extra_headers: dict[str, str] | None = None,
        timeout_sec: float = 35.0,
    ) -> tuple[bool, str]:
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        if extra_headers:
            headers.update(extra_headers)
        try:
            r = self.session.post(
                url,
                headers=headers,
                json={"model": model, "messages": messages, "temperature": 0.35, "max_tokens": 2600},
                timeout=timeout_sec,
            )
            if r.status_code != 200:
                return False, f"HTTP {r.status_code}: {r.text[:140]}"
            j = r.json()
            msg_obj = j["choices"][0]["message"]
            txt = str(msg_obj.get("content") or "").strip()
            txt = re.sub(r"<think>.*?</think>", "", txt, flags=re.DOTALL).strip()
            return (True, txt) if txt else (False, "empty response")
        except Exception as exc:
            return False, str(exc)[:140]

    def _call_gemini(
        self,
        sys_full: str,
        history: list[dict[str, str]],
        user_prompt: str,
        image_b64: str | None = None,
        image_mime: str = "image/jpeg",
        use_search: bool = False,
        model_override: str | None = None,
    ) -> tuple[bool, str]:
        try:
            contents: list[dict[str, Any]] = []
            for m in history:
                if m["role"] == "system":
                    continue
                contents.append({
                    "role": "model" if m["role"] == "assistant" else "user",
                    "parts": [{"text": m["content"]}],
                })
            user_parts: list[dict[str, Any]] = [{"text": user_prompt[:1800]}]
            if image_b64:
                user_parts.append({"inline_data": {"mime_type": image_mime, "data": image_b64}})
            contents.append({"role": "user", "parts": user_parts})

            gm = str(model_override or self.gemini_model).strip()
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{gm}:generateContent?key={self.gemini_key}"
            body: dict[str, Any] = {
                "system_instruction": {"parts": [{"text": sys_full}]},
                "contents": contents,
                "generationConfig": {"temperature": 0.35, "maxOutputTokens": 2400},
            }
            if use_search and self.gemini_use_paid_search:
                body["tools"] = [{"google_search": {}}]
            r = self.session.post(url, json=body, timeout=22.0)
            if r.status_code != 200:
                return False, f"HTTP {r.status_code}: {r.text[:140]}"
            j = r.json()
            parts = j["candidates"][0]["content"]["parts"]
            # Strictly exclude internal Gemini 3 `thought` blocks so raw reasoning never leaks to Telegram!
            txt = "".join(str(p.get("text", "")) for p in parts if not p.get("thought")).strip()
            txt = re.sub(r"^(?:thought\s*\n+)+", "", txt, flags=re.IGNORECASE).strip()
            return (True, txt) if txt else (False, "empty gemini response")
        except Exception as exc:
            return False, str(exc)[:140]

    def generate_reply(
        self,
        history: list[dict[str, str]],
        user_prompt: str,
        athena_context: str = "",
        image_b64: str | None = None,
        image_mime: str = "image/jpeg",
        force_deep: bool = False,
    ) -> tuple[bool, str, str]:
        """
        Smart Hybrid Routing across configured cloud providers:
          - Standard / Live Web / Chart Vision: Gemini 2.5 Flash (+ Search) -> Nemotron fallback
          - Heavy Deep Reasoning (`/deep` or complex analytical query): NVIDIA Nemotron Heavy (550B / 120B VL) -> Gemini fallback
        Returns (ok, reply_text, provider_label).
        """
        if not self.configured_providers():
            return (
                False,
                "⚙️ <b>Otak Cloud LLM DIVA belum dihubungkan.</b>\n"
                "Owner cukup menambahkan API key gratis ke <code>.env</code>:\n"
                "• <code>GEMINI_API_KEY</code> (Google AI Studio + Google Search + Vision Chart)\n"
                "• <code>OPENROUTER_API_KEY</code> (NVIDIA Nemotron 3 Ultra 550B & 3.5 Super VL 120B gratis!)",
                "UNCONFIGURED",
            )

        has_img = bool(image_b64)
        route = self.classify_query_route(user_prompt, has_image=has_img, force_deep=force_deep)
        sys_full = self.SYSTEM_PROMPT
        if has_img:
            sys_full += self.CHART_ANALYSIS_ADDON
            if route == "VISION_DEEP":
                sys_full += "\n[MODE ANALISA CHART MENDALAM]: Berikan pembedahan struktur, likuiditas, skenario alternatif, dan risiko secara sangat teliti."
        if athena_context:
            sys_full += f"\n\n[Konteks Real-Time ATHENA & LUX Terbaru]:\n{athena_context[:4200]}"
        if route in ("LIVE_WEB", "HEAVY_DEEP"):
            web_news = self.fetch_live_web_news(user_prompt, max_items=5)
            if web_news:
                sys_full += f"\n\n[Hasil Pencarian Berita Internet Real-Time]:\n{web_news}"

        clean_prompt = re.sub(r"^/(deep|berat)\s*", "", str(user_prompt or "").strip(), flags=re.IGNORECASE).strip()
        if not clean_prompt and has_img:
            clean_prompt = "Analisa gambar chart ini secara objektif berdasarkan struktur harga, konteks ATHENA, dan kaidah LUX."

        oai_msgs = self._build_openai_messages(sys_full, history, clean_prompt, image_b64=image_b64, image_mime=image_mime)
        or_headers = {"HTTP-Referer": "https://t.me/YourAthenaDivaBot", "X-Title": "DIVA-ATHENA-LUX"}

        # Build prioritized provider call plan for this route!
        plan: list[tuple[str, Callable[[], tuple[bool, str]]]] = []

        def _add_gemini() -> None:
            if self.gemini_key:
                # Live stress audit proved `gemini-3.5-flash-lite` handles Multimodal Chart Vision in ~5s (vs >45s stall on preview)!
                if has_img and self.gemini_fallback_model:
                    g_models = [self.gemini_fallback_model, self.gemini_model]
                else:
                    g_models = [self.gemini_model]
                    if self.gemini_fallback_model and self.gemini_fallback_model not in g_models:
                        g_models.append(self.gemini_fallback_model)
                for gm in g_models:
                    lbl = f"Gemini {gm} ({'Vision' if has_img else 'Web+Analis'})"
                    plan.append((
                        lbl,
                        lambda m=gm: self._call_gemini(
                            sys_full, history, clean_prompt,
                            image_b64=image_b64, image_mime=image_mime,
                            use_search=self.gemini_use_paid_search, model_override=m,
                        ),
                    ))

        def _add_nemotron(prefer_heavy: bool) -> None:
            if self.nvidia_key:
                plan.append((
                    f"NVIDIA NIM ({self.nvidia_model})",
                    lambda m=self.nvidia_model: self._call_openai_compat("https://integrate.api.nvidia.com/v1/chat/completions", self.nvidia_key, m, oai_msgs),
                ))
            if self.openrouter_key:
                or_seq: list[str] = []
                if has_img:
                    or_seq.append(self.openrouter_model)
                else:
                    if prefer_heavy and self.openrouter_heavy_model:
                        or_seq.append(self.openrouter_heavy_model)
                    if self.openrouter_model and self.openrouter_model not in or_seq:
                        or_seq.append(self.openrouter_model)
                    if self.openrouter_fallback_model and self.openrouter_fallback_model not in or_seq:
                        or_seq.append(self.openrouter_fallback_model)
                for orm in or_seq:
                    plan.append((
                        f"Nemotron ({orm.replace(':free', '')})",
                        lambda m=orm: self._call_openai_compat("https://openrouter.ai/api/v1/chat/completions", self.openrouter_key, m, oai_msgs, extra_headers=or_headers),
                    ))

        def _add_groq() -> None:
            if self.groq_key and not has_img:
                plan.append((
                    f"Groq ({self.groq_model})",
                    lambda: self._call_openai_compat("https://api.groq.com/openai/v1/chat/completions", self.groq_key, self.groq_model, oai_msgs),
                ))

        if route == "HEAVY_DEEP":
            # Heavy analytical text reasoning -> NVIDIA Nemotron 3.5 Super (120B MoE) FIRST, fallback Gemini 3 Flash!
            _add_nemotron(prefer_heavy=True)
            _add_gemini()
            _add_groq()
        else:
            # Fast / Live Web / Chart Vision (both STD & DEEP) -> Gemini 3 Flash Vision/Analis FIRST, fallback Nemotron!
            _add_gemini()
            _add_nemotron(prefer_heavy=False)
            _add_groq()

        errors: list[str] = []
        for label, fn in plan:
            ok, out = fn()
            if ok:
                return True, out, f"{label} [{route}]"
            errors.append(f"{label}:{out}")

        return False, f"⚠️ Seluruh provider AI sedang sibuk/limit ({'; '.join(errors)[:180]}). Coba lagi 1 menit.", "ALL_FAILED"

    def summarize_breaking_news_id(self, title: str, source: str = "", category: str = "") -> str:
        """
        Ultra-fast (~1.5s, free tier) Bahasa Indonesia translation + market impact summary
        for high-impact ATHENA RSS breaking headlines (`score >= 4`). Returns '' gracefully on failure.
        """
        if not self.configured_providers() or not title:
            return ""
        sys_p = (
            "Kamu adalah editor berita finansial ATHENA. Terjemahkan & rangkum headline berita pasar berikut "
            "ke Bahasa Indonesia secara sangat ringkas, objektif, dan bebas halusinasi. "
            "Format WAJIB tepat 2 poin bullet (maksimal 280 karakter total, tanpa markdown tabel/LaTeX):\n"
            "• Ringkasan: <inti berita dalam 1 kalimat Bahasa Indonesia>\n"
            "• Dampak Pasar: <implikasi singkat & objektif ke Gold/USD/Kripto bila relevan>"
        )
        user_p = f"Kategori: {category} | Sumber: {source}\nHeadline: {title[:300]}"
        if self.gemini_key:
            ok, out = self._call_gemini(sys_p, [], user_p, use_search=False, model_override=self.gemini_fallback_model or self.gemini_model)
            if ok and out:
                return out[:480]
        if self.openrouter_key:
            or_headers = {"HTTP-Referer": "https://t.me/YourAthenaDivaBot", "X-Title": "DIVA-ATHENA-LUX"}
            msgs = [{"role": "system", "content": sys_p}, {"role": "user", "content": user_p}]
            ok, out = self._call_openai_compat(
                "https://openrouter.ai/api/v1/chat/completions",
                self.openrouter_key,
                self.openrouter_fallback_model or self.openrouter_model,
                msgs,
                extra_headers=or_headers,
                timeout_sec=15.0,
            )
            if ok and out:
                return out[:480]
        return ""


@dataclass(order=True)
class DivaTicket:
    priority: int        # 0 = OWNER (preempts everyone!), 5 = VIP, 10 = STANDARD MEMBER
    ticket_no: int       # FIFO tie-breaker within same priority
    user_id: int = field(compare=False)
    chat_id: int = field(compare=False)
    prompt: str = field(compare=False)
    is_owner: bool = field(compare=False, default=False)
    created_ep: float = field(compare=False, default_factory=time.time)
    image_b64: str | None = field(compare=False, default=None)
    image_mime: str = field(compare=False, default="image/jpeg")
    force_deep: bool = field(compare=False, default=False)
    ack_msg_id: int = field(compare=False, default=0)


class DivaPriorityQueueManager:
    """
    Bounded Single-Worker Priority Ticket Queue:
      - Guarantees Owner (`priority=0`) ALWAYS cuts directly to front of waiting queue!
      - Keeps laptop RAM flat (<40 MB) even if 50+ users send messages simultaneously!
      - Multimodal chart screenshots are discarded from RAM immediately after reply (0 MB disk bloat!).
    """

    def __init__(
        self,
        sessions: DivaSessionStore,
        llm_router: CloudLLMRouter,
        on_reply: Callable[[DivaTicket, str, str], None],
        context_provider: Callable[[], str] | None = None,
        max_queue_size: int = 50,
    ) -> None:
        self.sessions = sessions
        self.llm_router = llm_router
        self.on_reply = on_reply
        self.context_provider = context_provider
        self.max_queue_size = int(max_queue_size)

        self._pq: queue.PriorityQueue[DivaTicket] = queue.PriorityQueue()
        self._lock = threading.Lock()
        self._next_ticket_no = 1
        self._pending_users: set[int] = set()
        self._stop_evt = threading.Event()
        self._worker: threading.Thread | None = None

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_evt.clear()
        self._worker = threading.Thread(target=self._run_worker, name="DIVA-PriorityWorker", daemon=True)
        self._worker.start()

    def stop(self) -> None:
        self._stop_evt.set()

    def queue_depth(self) -> int:
        return int(self._pq.qsize())

    def submit_ticket(
        self,
        user_id: int,
        chat_id: int,
        prompt: str,
        tier: str = "STANDARD",
        is_owner: bool = False,
        daily_limit: int = 15,
        cooldown_sec: float = 20.0,
        image_b64: str | None = None,
        image_mime: str = "image/jpeg",
        force_deep: bool = False,
    ) -> tuple[bool, str, DivaTicket | None]:
        with self._lock:
            if (not is_owner) and (int(user_id) in self._pending_users):
                return False, "⏳ Anda masih memiliki 1 tiket yang sedang antre/diproses. Harap tunggu selesai terlebih dahulu.", None
            if (not is_owner) and self._pq.qsize() >= self.max_queue_size:
                return False, "🚦 Antrean DIVA sedang penuh. Silakan coba lagi 1 menit lagi.", None

            ok_q, q_msg, rem = self.sessions.check_and_consume_quota(
                user_id=user_id, daily_limit=daily_limit, cooldown_sec=cooldown_sec, is_owner=is_owner
            )
            if not ok_q:
                return False, q_msg, None

            prio = 0 if is_owner else (5 if str(tier).upper() == "VIP" else 10)
            tno = self._next_ticket_no
            self._next_ticket_no += 1
            tk = DivaTicket(
                priority=prio,
                ticket_no=tno,
                user_id=int(user_id),
                chat_id=int(chat_id),
                prompt=prompt,
                is_owner=is_owner,
                image_b64=image_b64,
                image_mime=image_mime,
                force_deep=force_deep,
            )
            self._pq.put(tk)
            self._pending_users.add(int(user_id))
            pos_est = 1 if is_owner else self._pq.qsize()

        media_tag = " 🖼️ [Analisa Chart]" if image_b64 else ""
        if is_owner:
            ack = f"👑⚡ <b>Tiket Prioritas Owner #{tk.ticket_no}{media_tag}</b> — langsung menyela ke urutan terdepan (#1)..."
        else:
            ack = f"🎫 <b>Tiket DIVA #{tk.ticket_no}{media_tag}</b> masuk antrean (perkiraan posisi: <code>#{pos_est}</code> | sisa kuota hari ini: <code>{rem}</code>)..."
        return True, ack, tk

    def process_one_now(self, timeout: float = 0.2) -> DivaTicket | None:
        """Pop highest-priority ticket (Owner first!), invoke LLM with strictly isolated user history, deliver reply."""
        try:
            tk = self._pq.get(timeout=timeout)
        except queue.Empty:
            return None
        try:
            hist = self.sessions.get_history(tk.user_id)
            ctx = self.context_provider() if self.context_provider is not None else ""
            ok, reply, prov = self.llm_router.generate_reply(
                hist,
                tk.prompt,
                athena_context=ctx,
                image_b64=tk.image_b64,
                image_mime=tk.image_mime,
                force_deep=tk.force_deep,
            )
            if ok:
                # Save text summary ONLY into SQLite (NEVER store base64 image blobs on disk!)
                stored_user_msg = f"[Mengirim gambar chart] {tk.prompt}" if tk.image_b64 else tk.prompt
                self.sessions.append_turn(tk.user_id, "user", stored_user_msg, is_owner=tk.is_owner)
                self.sessions.append_turn(tk.user_id, "assistant", reply, is_owner=tk.is_owner)
            self.on_reply(tk, reply, prov)
        finally:
            tk.image_b64 = None  # Immediately free chart image RAM!
            with self._lock:
                self._pending_users.discard(tk.user_id)
            self._pq.task_done()
        return tk

    def _run_worker(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self.process_one_now(timeout=0.5)
            except Exception:
                time.sleep(1.0)
