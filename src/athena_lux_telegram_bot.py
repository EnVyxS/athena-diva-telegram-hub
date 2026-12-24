r"""
ATHENA × LUX (DIVA Ecosystem) — Private Forum-Topics Telegram Bot & Gatekeeper Daemon
=====================================================================================
100% Zero-LLM, $0 API cost, ultra-lightweight (~25–35 MB RAM), completely isolated from
LIVE `P32_C5` trading daemon!

STRICT TOPIC SEPARATION (1 Private Supergroup in Forum/Topics Mode):
  * Topic `macro` (`📰 ATHENA — Berita & Makro`)       : Daily Macro Briefings, Tier-1 H-60m Warnings, Breaking RSS
  * Topic `micro` (`🔬 ATHENA — Mikro & Arus Institusi`): Coinbase CB1, Whale-vs-Retail, OI, 4h Liquidations
  * Topic `lux`   (`🎯 LUX — Setup & Hasil`)            : Strictly Sanitized Read-Only P32_C5 Setups & R-Results
  * Topic `diva`  (`💬 DIVA — AI Chat (Standby)`)       : Reserved slot for future Cloud LLM interactive Q&A

REQUIRED `.env` KEYS (separate from personal LUX monitoring bot!):
  * `ATHENA_BOT_TOKEN`      : New bot token from @BotFather (Admin in your Private Forum Group)
  * `TELEGRAM_OWNER_ID`     : Already present in `.env` (exclusively unlocks `/admin` panel!)
  * `ATHENA_GROUP_CHAT_ID`  : Optional (negative `-100...` supergroup ID; can also be bound via `/bind_group`!)
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timedelta, timezone
import html
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any

os.environ["TEMP"] = r".\.cache\tmp"
os.environ["TMP"] = r".\.cache\tmp"

import pandas as pd
import requests

ROOT = Path(r".")
sys.path.insert(0, str(ROOT / "tools" / "claude_p15_binance"))
sys.path.insert(0, str(ROOT / "tools" / "athena_diva_bot"))

from access_store import AccessStore, utc_now
from athena_intel_engine import AthenaIntelEngine
from binance_live_guard import load_env_file
from diva_ai_engine import CloudLLMRouter, DivaPriorityQueueManager, DivaSessionStore, DivaTicket
from lux_sanitized_publisher import (
    DEFAULT_LUX_DB,
    build_lux_analyst_context_readonly,
    fetch_lux_positions_readonly,
    format_lux_public_close_id,
    format_lux_public_setup_id,
    format_lux_weekly_scorecard_id,
)

BOT_DATA_DIR = ROOT / "results" / "athena_diva_bot"
BOT_DATA_DIR.mkdir(parents=True, exist_ok=True)
BOT_DB_PATH = BOT_DATA_DIR / "athena_diva.db"
BOT_LOG_PATH = BOT_DATA_DIR / "athena_bot_events.jsonl"

TOPIC_SLOT_TO_CONFIG_KEY = {
    "macro": "topic_macro_id",
    "micro": "topic_micro_id",
    "lux":   "topic_lux_id",
    "diva":  "topic_diva_id",
}

DEFAULT_TOPICS_META = [
    ("topic_macro_id", "📰 ATHENA — Berita & Makro",        0x6FB9F0),
    ("topic_micro_id", "🔬 ATHENA — Mikro & Arus Institusi", 0xFFD67E),
    ("topic_lux_id",   "🎯 LUX — Setup & Hasil",             0x8EEE98),
    ("topic_diva_id",  "💬 DIVA — AI Chat (Segera Hadir)",   0xCB86DB),
]


class TelegramBotClient:
    """Lightweight resilient HTTPS wrapper for Telegram Bot API (zero external heavy frameworks)."""

    def __init__(self, token: str) -> None:
        self._token = str(token or "").strip()
        self._base = f"https://api.telegram.org/bot{self._token}" if self._token else ""
        self.session = requests.Session()

    def call(self, method: str, payload: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
        if not self._base:
            return {"ok": False, "error": "NO_BOT_TOKEN"}
        try:
            r = self.session.post(f"{self._base}/{method}", json=payload or {}, timeout=timeout)
            return r.json() if r.headers.get("content-type", "").startswith("application/json") else {"ok": False, "status": r.status_code}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:160]}

    def send_message(
        self,
        chat_id: int,
        html_text: str,
        message_thread_id: int | None = None,
        reply_markup: dict[str, Any] | None = None,
        protect_content: bool = False,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": int(chat_id),
            "text": html_text[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if message_thread_id and int(message_thread_id) > 0:
            body["message_thread_id"] = int(message_thread_id)
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        if protect_content:
            body["protect_content"] = True
        return self.call("sendMessage", body)

    def answer_callback(self, callback_query_id: str, text: str = "") -> dict[str, Any]:
        return self.call("answerCallbackQuery", {"callback_query_id": callback_query_id, "text": text[:180]})

    def create_join_request_invite(self, chat_id: int, name: str, expire_minutes: int = 10) -> tuple[bool, str, datetime]:
        exp_dt = utc_now() + timedelta(minutes=expire_minutes)
        res = self.call("createChatInviteLink", {
            "chat_id": int(chat_id),
            "name": name[:32],
            "expire_date": int(exp_dt.timestamp()),
            "creates_join_request": True,  # Anti-share: bot verifies exact user_id before approving!
        })
        if res.get("ok") and isinstance(res.get("result"), dict):
            return True, str(res["result"].get("invite_link", "")), exp_dt
        return False, str(res.get("description") or res.get("error") or "Gagal membuat link undangan"), exp_dt

    def approve_join(self, chat_id: int, user_id: int) -> dict[str, Any]:
        return self.call("approveChatJoinRequest", {"chat_id": int(chat_id), "user_id": int(user_id)})

    def decline_join(self, chat_id: int, user_id: int) -> dict[str, Any]:
        return self.call("declineChatJoinRequest", {"chat_id": int(chat_id), "user_id": int(user_id)})

    def kick_member(self, chat_id: int, user_id: int) -> dict[str, Any]:
        # Ban + immediate unban removes user cleanly while allowing future re-invite if they redeem a new code!
        r1 = self.call("banChatMember", {"chat_id": int(chat_id), "user_id": int(user_id)})
        self.call("unbanChatMember", {"chat_id": int(chat_id), "user_id": int(user_id), "only_if_banned": True})
        return r1

    def create_forum_topic(self, chat_id: int, name: str, icon_color: int) -> tuple[bool, int, str]:
        res = self.call("createForumTopic", {"chat_id": int(chat_id), "name": name[:128], "icon_color": int(icon_color)})
        if res.get("ok") and isinstance(res.get("result"), dict):
            return True, int(res["result"]["message_thread_id"]), "OK"
        return False, 0, str(res.get("description") or res.get("error") or "Error")

    def close_forum_topic(self, chat_id: int, message_thread_id: int) -> dict[str, Any]:
        return self.call("closeForumTopic", {"chat_id": int(chat_id), "message_thread_id": int(message_thread_id)})

    def reopen_forum_topic(self, chat_id: int, message_thread_id: int) -> dict[str, Any]:
        return self.call("reopenForumTopic", {"chat_id": int(chat_id), "message_thread_id": int(message_thread_id)})

    def delete_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        return self.call("deleteMessage", {"chat_id": int(chat_id), "message_id": int(message_id)})

    def delete_messages_bulk(self, chat_id: int, message_ids: list[int]) -> int:
        """
        Batch-delete up to 100 DM messages per Telegram API call (`deleteMessages`, Bot API 7.0+).
        Gracefully falls back to single `deleteMessage` if a chunk contains an already-deleted ID.
        Returns approximate count of messages deleted.
        """
        uniq = sorted({int(m) for m in message_ids if int(m) > 0}, reverse=True)
        if not uniq:
            return 0
        deleted = 0
        for i in range(0, len(uniq), 100):
            chunk = uniq[i:i + 100]
            res = self.call("deleteMessages", {"chat_id": int(chat_id), "message_ids": chunk}, timeout=20.0)
            if res.get("ok"):
                deleted += len(chunk)
            else:
                for mid in chunk:
                    r1 = self.delete_message(chat_id, mid)
                    if r1.get("ok"):
                        deleted += 1
        return deleted

    def download_file_bytes(self, file_id: str, max_bytes: int = 3_000_000) -> tuple[bytes | None, str]:
        """Download a Telegram photo strictly into RAM (NEVER written to disk!)."""
        if not self._token or not file_id:
            return None, "NO_TOKEN_OR_FILE_ID"
        info = self.call("getFile", {"file_id": str(file_id)}, timeout=15.0)
        if not info.get("ok") or not isinstance(info.get("result"), dict):
            return None, str(info.get("description") or "GETFILE_FAILED")
        fpath = str(info["result"].get("file_path", "")).strip()
        fsize = int(info["result"].get("file_size", 0) or 0)
        if not fpath:
            return None, "EMPTY_FILE_PATH"
        if fsize > max_bytes:
            return None, "FILE_TOO_LARGE"
        url = f"https://api.telegram.org/file/bot{self._token}/{fpath}"
        try:
            r = self.session.get(url, timeout=20.0)
            if r.status_code != 200:
                return None, f"HTTP_{r.status_code}"
            raw = r.content
            if len(raw) > max_bytes:
                return None, "FILE_TOO_LARGE"
            mime = "image/png" if fpath.lower().endswith(".png") else ("image/webp" if fpath.lower().endswith(".webp") else "image/jpeg")
            return raw, mime
        except Exception as exc:
            return None, str(exc)[:100]


class AthenaLuxBotController:
    """Core command, admin-panel, gatekeeper & strictly-separated topic publisher controller."""

    def __init__(
        self,
        store: AccessStore,
        athena: AthenaIntelEngine,
        tg: TelegramBotClient,
        owner_id: int,
        lux_db_path: Path = DEFAULT_LUX_DB,
        diva_queue: DivaPriorityQueueManager | None = None,
        authorized_bot_ids: set[int] | None = None,
    ) -> None:
        self.store = store
        self.athena = athena
        self.tg = tg
        self.owner_id = int(owner_id)
        self.lux_db_path = Path(lux_db_path)
        self.diva_queue = diva_queue
        # Only authorized bots (ATHENA + LUX) may post in locked topics #3, #4, #5!
        self.authorized_bot_ids: set[int] = set(authorized_bot_ids or set())
        self._cached_athena_ctx: str = ""
        self._cached_athena_ep: float = 0.0

    def get_shared_athena_context(self) -> str:
        """
        Shared 20-min live ATHENA Macro/Micro/Headlines + strictly sanitized Read-Only LUX P32_C5 context
        injected into DIVA AI Analyst so answers are grounded in REAL data (never hallucinated!).
        """
        now_ep = time.time()
        if (not self._cached_athena_ctx) or (now_ep - self._cached_athena_ep) >= 1200.0:
            try:
                ms = self.athena.fetch_macro_snapshot()
                mi = self.athena.fetch_micro_snapshot()
                hls = self.athena.fetch_breaking_rss_headlines(max_items=3)
                hl_txt = "; ".join(f"[{h.get('source', '')}] {h.get('title', '')[:90]}" for h in hls) or "Belum ada headline mendesak"
                self._cached_athena_ctx = (
                    "DATA REAL-TIME ATHENA:\n"
                    f"- Credit HYG/IEF: {ms.get('credit')}\n"
                    f"- Benchmarks Global: {ms.get('benchmarks')}\n"
                    f"- Fear&Greed Kripto: {ms.get('fng')} | NewsShield Tier-1: {ms.get('blackout_now', {}).get('reason_id')}\n"
                    f"- Headline RSS Terbaru: {hl_txt}\n"
                    f"- Coinbase Spot Premium (CB1): {mi.get('coinbase')}\n"
                    f"- Arus Institusi (Whale vs Ritel / OI / Funding): {mi.get('positioning')}\n"
                    f"- Likuidasi 4 Jam: {mi.get('liquidations')}"
                )
                self._cached_athena_ep = now_ep
            except Exception:
                pass
        lux_ctx = build_lux_analyst_context_readonly(self.lux_db_path)
        live_px = ""
        try:
            if hasattr(self.athena, "fetch_live_market_quotes_text"):
                live_px = self.athena.fetch_live_market_quotes_text(ttl_sec=15.0)
        except Exception:
            pass
        return f"{live_px}\n\n{self._cached_athena_ctx}\n\n{lux_ctx}".strip()

    def _extract_photo_b64(self, msg: dict[str, Any]) -> tuple[str | None, str]:
        """Extract & base64-encode a Telegram chart photo strictly in RAM (zero disk writes!)."""
        photos = msg.get("photo")
        if not isinstance(photos, list) or not photos:
            return None, "image/jpeg"
        # Pick highest-res photo <= 2.5 MB (usually photo[-1], fallback photo[-2])
        chosen = photos[-1]
        for cand in reversed(photos):
            if int(cand.get("file_size", 0) or 0) <= 2_500_000:
                chosen = cand
                break
        fid = str(chosen.get("file_id", "")).strip()
        if not fid or not hasattr(self.tg, "download_file_bytes"):
            return None, "image/jpeg"
        raw, mime_or_err = self.tg.download_file_bytes(fid, max_bytes=2_800_000)
        if not raw:
            return None, mime_or_err
        return base64.b64encode(raw).decode("ascii"), mime_or_err

    @staticmethod
    def _md_to_telegram_html(text: str) -> str:
        """Convert standard LLM Markdown (**bold**, ### headers, `code`, tables, accidental LaTeX) cleanly to safe Telegram HTML."""
        raw = str(text or "")
        # Clean accidental LaTeX syntax to crisp Unicode for Telegram mobile readability
        raw = re.sub(r"\\\[|\\\]", "", raw)
        raw = re.sub(r"\\text\{([^}]*)\}", r"\1", raw)
        raw = re.sub(r"\\mathbf\{([^}]*)\}", r"**\1**", raw)
        for lx, uni in (("\\times", "×"), ("\\ge", "≥"), ("\\le", "≤"), ("\\pm", "±"), ("\\approx", "≈"), ("\\%", "%")):
            raw = raw.replace(lx, uni)
        raw = re.sub(r"\$([^$\n]{1,40})\$", r"\1", raw)
        s = html.escape(raw)
        s = re.sub(r"(?m)^\s*[-]{3,}\s*$", "", s)
        s = re.sub(r"(?m)^\|[\s:\-|]+\|\s*$", "", s)
        s = re.sub(r"(?m)^\|(.+)\|\s*$", lambda m: "• " + " — ".join(c.strip() for c in m.group(1).split("|") if c.strip()), s)
        s = re.sub(r"(?m)^#{1,4}\s+(.+)$", r"<b>\1</b>", s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", s)
        s = re.sub(r"(?m)^[*-]\s+", "• ", s)
        return s[:3600]

    def _send_msg(
        self,
        chat_id: int,
        html_text: str,
        message_thread_id: int | None = None,
        reply_markup: dict[str, Any] | None = None,
        protect_content: bool = False,
    ) -> dict[str, Any]:
        """Backward-compatible wrapper supporting protect_content=True on live TelegramBotClient & legacy mock bots."""
        if protect_content and isinstance(self.tg, TelegramBotClient):
            return self.tg.send_message(
                chat_id, html_text, message_thread_id=message_thread_id,
                reply_markup=reply_markup, protect_content=True,
            )
        return self.tg.send_message(chat_id, html_text, message_thread_id=message_thread_id, reply_markup=reply_markup)

    def _send_dm_tracked(
        self,
        user_id: int,
        chat_id: int,
        html_text: str,
        reply_markup: dict[str, Any] | None = None,
        protect_content: bool = False,
        track: bool = True,
    ) -> tuple[dict[str, Any], int]:
        res = self._send_msg(chat_id, html_text, reply_markup=reply_markup, protect_content=protect_content)
        mid = int((res.get("result") or {}).get("message_id", 0) or 0) if isinstance(res, dict) else 0
        if track and mid > 0 and self.diva_queue is not None:
            self.diva_queue.sessions.record_chat_message_id(user_id, chat_id, mid)
        return res, mid

    def diva_menu_keyboard(self, is_owner: bool = False) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "🥇 Analisa Gold Live", "callback_data": "diva:ask:gold"},
                    {"text": "₿ Analisa BTC & CB1", "callback_data": "diva:ask:btc"},
                ],
                [
                    {"text": "🌐 Makro & News Hari Ini", "callback_data": "diva:ask:macro"},
                    {"text": "📸 Panduan Kirim Chart", "callback_data": "diva:help:chart"},
                ],
                [
                    {"text": "🧹 Reset Sesi AI", "callback_data": "diva:reset"},
                    {"text": "🗑️ Hapus Chat & Reset", "callback_data": "diva:clear_chat"},
                ],
            ]
        }

    def clear_user_diva_chat_and_session(
        self,
        user_id: int,
        chat_id: int,
        is_owner: bool = False,
        extra_msg_ids: list[int] | None = None,
    ) -> dict[str, int]:
        """
        Reset AI session memory in SQLite (works for Owner on request AND Members!)
        AND bulk-delete all tracked DM chat bubbles (<48h) in 1 shot via Telegram `deleteMessages`!
        """
        del_turns = 0
        del_bubbles = 0
        mids: list[int] = list(extra_msg_ids or [])
        if self.diva_queue is not None:
            del_turns = self.diva_queue.sessions.clear_history(user_id)
            mids.extend(self.diva_queue.sessions.pop_recent_chat_message_ids(user_id, chat_id))
        if mids:
            if hasattr(self.tg, "delete_messages_bulk"):
                del_bubbles = int(self.tg.delete_messages_bulk(chat_id, mids))
            else:
                for mid in set(mids):
                    if int(mid) > 0:
                        self.tg.delete_message(chat_id, int(mid))
                        del_bubbles += 1
        role_lbl = "👑 Sesi Owner" if is_owner else "Sesi Anda"
        self._send_dm_tracked(
            user_id,
            chat_id,
            f"🧹 <b>{role_lbl} Berhasil Direset &amp; Dibersihkan!</b>\n"
            f"• Memori konteks AI dihapus: <code>{del_turns}</code> pesan\n"
            f"• Gelembung chat DM (&lt;48 jam) dihapus sekaligus: <code>{del_bubbles}</code> pesan\n\n"
            f"<i>ℹ️ Catatan Telegram: Bot API hanya dapat menghapus pesan berusia &lt;48 jam. "
            f"Untuk menghapus chat lebih lama dari 48 jam sekaligus, klik ikon titik tiga (⋮) ➜ Clear History di DM ini.</i>",
            reply_markup=self.diva_menu_keyboard(is_owner),
            track=True,
        )
        return {"deleted_turns": del_turns, "deleted_bubbles": del_bubbles}

    def send_diva_ticket_reply(self, tk: DivaTicket, reply_text: str, provider: str) -> None:
        # Clean up temporary waiting-ticket bubble automatically so DM stays uncluttered!
        if getattr(tk, "ack_msg_id", 0) > 0:
            try:
                self.tg.delete_message(tk.chat_id, tk.ack_msg_id)
            except Exception:
                pass
        tag = f"👑 Tiket Owner #{tk.ticket_no}" if tk.is_owner else f"🎫 Tiket #{tk.ticket_no}"
        safe_body = reply_text if ("<b>" in reply_text and "**" not in reply_text) else self._md_to_telegram_html(reply_text)
        retention = "Permanen • /reset_diva" if tk.is_owner else "Auto-hapus 24j"
        # Protect non-owner member replies against unauthorized forwarding/leaks; Owner stays unrestricted!
        prot = not tk.is_owner
        res, _ = self._send_dm_tracked(
            tk.user_id,
            tk.chat_id,
            f"🤖 <b>[DIVA ANALYST — {tag}]</b>\n\n{safe_body}\n\n"
            f"<i>🔒 Sesi privat ({retention}) • Engine: {html.escape(provider)} • /menu • /clear_chat</i>",
            protect_content=prot,
            track=True,
        )
        # Fallback to plain escaped text if Telegram ever rejects complex HTML
        if not res.get("ok"):
            self._send_dm_tracked(
                tk.user_id,
                tk.chat_id,
                f"🤖 <b>[DIVA ANALYST — {tag}]</b>\n\n{html.escape(str(reply_text)[:3400])}\n\n"
                f"<i>🔒 Sesi privat ({retention}) • Engine: {html.escape(provider)}</i>",
                protect_content=prot,
                track=True,
            )

    def admin_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [
                    {"text": "🎟️ Std 7h", "callback_data": "adm:gen:7"},
                    {"text": "🎟️ Std 30h", "callback_data": "adm:gen:30"},
                    {"text": "💎 VIP 30h", "callback_data": "adm:gen_vip:30"},
                    {"text": "♾️ Perm", "callback_data": "adm:gen:0"},
                ],
                [
                    {"text": "📋 Kode Aktif", "callback_data": "adm:codes"},
                    {"text": "👥 Daftar Member", "callback_data": "adm:members"},
                    {"text": "📊 Status Sistem", "callback_data": "adm:status"},
                ],
                [
                    {"text": "📰 ATHENA Makro", "callback_data": "adm:pub_macro"},
                    {"text": "🔬 ATHENA Mikro", "callback_data": "adm:pub_micro"},
                    {"text": "📅 Rekap LUX", "callback_data": "adm:pub_weekly"},
                ],
                [
                    {"text": "🧹 Reset Sesi Owner", "callback_data": "adm:reset_owner"},
                    {"text": "🗑️ Purge Sesi Member", "callback_data": "adm:purge_members"},
                ],
                [
                    {"text": "🛠️ Auto-Buat 4 Topic Grup", "callback_data": "adm:setup_topics"},
                ],
            ]
        }

    def publish_to_topic(self, slot: str, html_text: str) -> dict[str, Any]:
        """
        Strictly route message ONLY to its designated target — supporting BOTH:
          1. Dual Private Channels (`athena_channel_id` for macro/micro vs `lux_channel_id` for LUX setups)
          2. Single Private Forum Group (`group_chat_id` + strictly separate `topic_*_id`)
        Enables `protect_content=True` on locked ATHENA/LUX topics to prevent unauthorized forwarding!
        """
        cfg_key = TOPIC_SLOT_TO_CONFIG_KEY.get(slot)
        if not cfg_key:
            return {"ok": False, "error": f"Unknown slot: {slot}"}
        tmap = self.store.get_topic_map()
        prot = slot in ("macro", "micro", "lux")
        # Mode 1: Private Forum Group with explicit topic thread ID configured
        gid = tmap.get("group_chat_id", 0)
        tid = tmap.get(cfg_key, 0)
        if gid != 0 and tid > 0:
            res = self._send_msg(gid, html_text, message_thread_id=tid, protect_content=prot)
            if (not res.get("ok")) and "TOPIC_CLOSED" in str(res.get("description", "")).upper():
                self.tg.reopen_forum_topic(gid, tid)
                res = self._send_msg(gid, html_text, message_thread_id=tid, protect_content=prot)
                self.tg.close_forum_topic(gid, tid)
            return res
        # Mode 2: Dedicated Dual Private Channels (strictly separated channels!)
        if slot in ("macro", "micro") and tmap.get("athena_channel_id", 0) != 0:
            return self._send_msg(tmap["athena_channel_id"], html_text, protect_content=prot)
        if slot == "lux" and tmap.get("lux_channel_id", 0) != 0:
            return self._send_msg(tmap["lux_channel_id"], html_text, protect_content=prot)
        return {"ok": False, "error": f"TARGET_NOT_CONFIGURED ({slot})"}

    # ---------------- Update Dispatcher (Messages, Callbacks, Join Requests) ----------------
    def handle_update(self, upd: dict[str, Any]) -> None:
        if "chat_join_request" in upd:
            self._handle_join_request(upd["chat_join_request"])
        elif "callback_query" in upd:
            self._handle_callback(upd["callback_query"])
        elif "message" in upd:
            self._handle_message(upd["message"])

    def _handle_join_request(self, req: dict[str, Any]) -> None:
        chat_id = int(req["chat"]["id"])
        usr = req.get("from", {})
        uid = int(usr.get("id", 0))
        uname = str(usr.get("username", "") or usr.get("first_name", ""))
        inv_link = str(req.get("invite_link", {}).get("invite_link", ""))

        ok, reason = self.store.verify_join_request(uid, invite_link=inv_link, owner_id=self.owner_id)
        if ok:
            self.tg.approve_join(chat_id, uid)
            self.tg.send_message(
                uid,
                "✅ <b>Selamat Datang di Ekosistem ATHENA × LUX!</b>\n"
                "Permintaan bergabung Anda sudah disetujui otomatis.\n\n"
                "• <b>📰 ATHENA — Berita &amp; Makro:</b> Briefing ekonomi global, kalender Tier-1 &amp; headline penting.\n"
                "• <b>🔬 ATHENA — Mikro &amp; Arus Institusi:</b> Coinbase Spot Premium, Whale vs Ritel &amp; Likuidasi.\n"
                "• <b>🎯 LUX — Setup &amp; Hasil:</b> Khusus sinyal kuantitatif terverifikasi &amp; hasil transparan berbasis R.",
            )
            if self.owner_id and uid != self.owner_id:
                self.tg.send_message(self.owner_id, f"✅ <b>[MEMBER BARU MASUK]</b> <code>{uid}</code> ({html.escape(uname)}) disetujui otomatis.")
        else:
            self.tg.decline_join(chat_id, uid)
            if self.owner_id:
                self.tg.send_message(
                    self.owner_id,
                    f"🛡️ <b>[AKSES ILEGAL DITOLAK OTOMATIS]</b>\n"
                    f"User <code>{uid}</code> ({html.escape(uname)}) mencoba masuk tanpa kode redeem valid (alasan: <code>{reason}</code>).",
                )

    def _handle_message(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat", {})
        chat_id = int(chat.get("id", 0))
        chat_type = str(chat.get("type", ""))
        usr = msg.get("from", {})
        uid = int(usr.get("id", 0))
        uname = str(usr.get("username", "") or "")
        fname = str(usr.get("first_name", "") or "")
        text = str(msg.get("text") or msg.get("caption") or "").strip()
        has_photo = bool(isinstance(msg.get("photo"), list) and len(msg["photo"]) > 0)

        # Allow Owner to bind the Private Forum Group directly by typing `/bind_group` inside that group!
        if text.startswith("/bind_group") and uid == self.owner_id and chat_type in ("supergroup", "group"):
            self.store.set_config("group_chat_id", chat_id)
            self.tg.send_message(
                self.owner_id,
                f"✅ <b>Private Forum Group terhubung!</b>\n"
                f"Chat ID: <code>{chat_id}</code> ({html.escape(str(chat.get('title', '')))})\n"
                f"Sekarang buka /admin dan klik <b>🛠️ Auto-Buat 4 Topic Grup</b>.",
            )
            return

        # STRICT LOCKED-TOPIC AUTO-DELETE GUARD & TOPIC #6 PRIVACY SHIELD (Inside Bound Forum Group!)
        if chat_type in ("supergroup", "group"):
            tmap = self.store.get_topic_map()
            if chat_id == tmap.get("group_chat_id", 0):
                thread_id = int(msg.get("message_thread_id") or 0)
                msg_id = int(msg.get("message_id") or 0)
                locked_tids = {
                    tmap.get("topic_macro_id", 0),
                    tmap.get("topic_micro_id", 0),
                    tmap.get("topic_lux_id", 0),
                } - {0}
                # 1) Locked topics (#3 Makro, #4 Mikro, #5 LUX): EVEN OWNER text/photos/media get auto-deleted!
                #    ONLY authorized ATHENA & LUX bots may keep messages there!
                if thread_id in locked_tids and uid not in self.authorized_bot_ids:
                    if msg_id > 0:
                        self.tg.delete_message(chat_id, msg_id)
                    return
                # 2) Topic #6 (DIVA AI Chat): Privacy Shield — delete member's question/chart from public group
                #    so NO other user sees what they asked, and route their ticket privately into DM!
                diva_tid = tmap.get("topic_diva_id", 0)
                if diva_tid > 0 and thread_id == diva_tid and uid not in self.authorized_bot_ids:
                    if msg_id > 0:
                        self.tg.delete_message(chat_id, msg_id)
                    is_own = (uid == self.owner_id)
                    mem = self.store.get_member(uid)
                    if (is_own or (mem and mem["status"] == "ACTIVE")) and self.diva_queue is not None and (has_photo or (text and not text.startswith("/"))):
                        img_b64, img_mime = self._extract_photo_b64(msg) if has_photo else (None, "image/jpeg")
                        q_body = text or "Analisa gambar chart ini secara objektif berdasarkan data ATHENA & kaidah LUX."
                        tier = "VIP" if is_own else str(mem["tier"])
                        lim = 9999 if is_own else int(mem.get("diva_daily_quota", 15))
                        _, ack, _ = self.diva_queue.submit_ticket(
                            uid, uid, q_body, tier=tier, is_owner=is_own, daily_limit=lim,
                            image_b64=img_b64, image_mime=img_mime,
                        )
                        self.tg.send_message(uid, f"🔒 <i>Pesan/chart Anda di grup dihapus demi privasi &amp; diproses di DM privat ini.</i>\n{ack}")
                    return
            return

        if not text and not has_photo:
            return

        incoming_mid = int(msg.get("message_id") or 0)
        mem_dm = self.store.get_member(uid)
        is_own_dm = (uid == self.owner_id)
        is_authorized_dm = is_own_dm or bool(mem_dm and mem_dm["status"] == "ACTIVE")
        if chat_type == "private" and is_authorized_dm and incoming_mid > 0 and self.diva_queue is not None:
            self.diva_queue.sessions.record_chat_message_id(uid, chat_id, incoming_mid)

        # Private DM Chart Photo Analysis (Owner & Active Members ONLY — Strangers = 100% SILENT!)
        if has_photo and not text.startswith("/"):
            if not is_authorized_dm:
                return  # Complete silence for strangers (do NOT even download photo!)
            if self.diva_queue is not None:
                img_b64, img_mime = self._extract_photo_b64(msg)
                if not img_b64:
                    self._send_dm_tracked(uid, chat_id, f"⚠️ Gambar chart gagal diunduh ({html.escape(str(img_mime))}). Coba kirim ulang sebagai foto standar (&lt; 2,5 MB).")
                    return
                q_body = text or "Analisa gambar chart ini secara objektif berdasarkan struktur harga, konteks ATHENA, dan kaidah LUX."
                tier = "VIP" if is_own_dm else str(mem_dm["tier"])
                lim = 9999 if is_own_dm else int(mem_dm.get("diva_daily_quota", 15))
                _, ack, tk = self.diva_queue.submit_ticket(
                    uid, chat_id, q_body, tier=tier, is_owner=is_own_dm, daily_limit=lim,
                    image_b64=img_b64, image_mime=img_mime,
                )
                _, ack_mid = self._send_dm_tracked(uid, chat_id, ack)
                if tk is not None and ack_mid > 0:
                    tk.ack_msg_id = ack_mid
            return

        parts = text.split()
        cmd = parts[0].lower().split("@")[0]

        if cmd == "/start":
            # Support 1-click deep-link redeem ONLY if a real DIVA- code is attached!
            if len(parts) >= 2 and parts[1].strip().upper().startswith("DIVA-"):
                parts = ["/redeem", parts[1].strip().upper()]
                cmd = "/redeem"
            elif len(parts) >= 2 and parts[1].strip().lower() == "diva_chat":
                if is_authorized_dm:
                    self._send_dm_tracked(
                        uid,
                        chat_id,
                        "🤖 <b>Sesi Privat DIVA AI Analyst Siap!</b>\n"
                        "Ketik langsung pertanyaan Anda, kirim <b>screenshot chart</b>, atau pilih tombol cepat di bawah:\n"
                        "• 🔒 <b>100% Privat:</b> Sesi terisolasi per akun — member lain tidak bisa melihat diskusi ini.\n"
                        "• 🎫 <b>Antrean Tiket:</b>"
                        + (" 👑 <b>Owner VIP Fast-Lane aktif (#1) &amp; memori permanen!</b>" if is_own_dm else " Rapi &amp; ringan (auto-hapus 24 jam).")
                        + "\n• Ketik <code>/clear_chat</code> untuk reset sesi &amp; hapus seluruh gelembung chat (&lt;48j) sekaligus.",
                        reply_markup=self.diva_menu_keyboard(is_own_dm),
                    )
                return  # Stranger clicking deep-link -> COMPLETE SILENCE!
            else:
                if is_own_dm:
                    self._send_dm_tracked(
                        uid,
                        chat_id,
                        "👑 <b>Halo Owner — ATHENA × LUX × DIVA Aktif.</b>\n"
                        "Ketik /admin untuk panel kontrol, /menu untuk tombol cepat DIVA, atau ketik/kirim chart langsung untuk analisa prioritas #1.",
                        reply_markup=self.diva_menu_keyboard(True),
                    )
                    return
                if mem_dm and mem_dm["status"] in ("ACTIVE", "PENDING_JOIN"):
                    exp = mem_dm["expires_utc"][:10] + " UTC" if mem_dm["expires_utc"] else "Permanen"
                    self._send_dm_tracked(
                        uid,
                        chat_id,
                        f"✅ <b>Akses Member Aktif</b> (Tier: <code>{mem_dm['tier']}</code> | s/d <code>{exp}</code>).\n"
                        f"Ketik pertanyaan, kirim gambar chart, atau pilih menu cepat DIVA AI di bawah:",
                        reply_markup=self.diva_menu_keyboard(False),
                    )
                # Stranger / non-member clicking START: COMPLETE SILENCE (0 replies, identical to LUX!)
                return

        if cmd == "/redeem":
            if len(parts) < 2:
                if uid == self.owner_id:
                    self.tg.send_message(chat_id, "Format: <code>/redeem DIVA-30D-XXXXXX</code>")
                return
            managed_cids = self.store.get_managed_chat_ids()
            if not managed_cids:
                if uid == self.owner_id:
                    self.tg.send_message(chat_id, "⚠️ Grup/Channel privat belum dihubungkan.")
                return
            code = parts[1].strip().upper()
            ok, msg_id, mem = self.store.redeem_code_for_user(code, uid, uname, fname)
            if not ok or mem is None:
                # Invalid / guessed / already-used code from non-owner -> COMPLETE SILENCE (anti-probing!)
                if uid == self.owner_id:
                    self.tg.send_message(chat_id, f"❌ {msg_id}")
                return
            tmap = self.store.get_topic_map()
            inv_lines = []
            for cid in managed_cids:
                lbl = (
                    "Forum Grup ATHENA × LUX" if cid == tmap.get("group_chat_id")
                    else ("Channel ATHENA (Berita Makro/Mikro)" if cid == tmap.get("athena_channel_id")
                          else "Channel LUX (Setup & Hasil)")
                )
                ok_inv, link_or_err, exp_dt = self.tg.create_join_request_invite(cid, name=f"U{uid}_{code[-6:]}", expire_minutes=10)
                if ok_inv:
                    self.store.attach_invite_link(code, link_or_err, exp_dt)
                    inv_lines.append(f"• <b>{lbl}:</b> {link_or_err}")
                else:
                    inv_lines.append(f"• ⚠️ {lbl}: gagal ({html.escape(link_or_err)})")
            exp_txt = "Permanen" if not mem["expires_utc"] else mem["expires_utc"][:10] + " UTC"
            self.tg.send_message(
                chat_id,
                f"✅ <b>Kode Redeem Diterima!</b>\n"
                f"Tier: <b>{mem['tier']}</b> | Berlaku s/d: <code>{exp_txt}</code>\n\n"
                f"🔗 <b>Link Pribadi Anda (berlaku 10 menit, dikunci khusus ke akun Anda):</b>\n" + "\n".join(inv_lines) + "\n\n"
                f"<i>🔒 Anti-Share Aktif: Link ini hanya disetujui untuk akun Telegram Anda sendiri.</i>",
            )
            if self.owner_id:
                self.tg.send_message(
                    self.owner_id,
                    f"🎟️ <b>[KODE DITEBUS]</b> <code>{code}</code> oleh <code>{uid}</code> ({html.escape(uname or fname)}) | Berlaku s/d: <code>{exp_txt}</code>",
                )
            return

        if cmd == "/status":
            if uid == self.owner_id:
                self.tg.send_message(chat_id, "👑 Anda adalah <b>Owner</b> (akses permanen tak terbatas). Ketik /admin untuk panel kontrol.")
                return
            mem = self.store.get_member(uid)
            if not mem or mem["status"] not in ("ACTIVE", "PENDING_JOIN"):
                return  # Complete silence for strangers!
            exp = mem["expires_utc"][:10] + " UTC" if mem["expires_utc"] else "Permanen"
            self.tg.send_message(
                chat_id,
                f"📋 <b>Status Keanggotaan Anda:</b>\n"
                f"• Status: <b>{mem['status']}</b> | Tier: <code>{mem['tier']}</code>\n"
                f"• Berlaku s/d: <code>{exp}</code>",
            )
            return

        if cmd == "/menu":
            if not is_authorized_dm:
                return  # Complete silence for strangers!
            self._send_dm_tracked(
                uid,
                chat_id,
                "⚡ <b>[MENU CEPAT DIVA AI ANALYST]</b>\n"
                "Pilih analisa instan di bawah, ketik pertanyaan bebas, pakai <code>/deep ...</code> untuk penalaran berat, "
                "atau kirim langsung screenshot chart Gold/BTC/ETH/XAG:",
                reply_markup=self.diva_menu_keyboard(is_own_dm),
            )
            return

        if cmd == "/reset_diva":
            if not is_authorized_dm:
                return
            del_n = self.diva_queue.sessions.clear_history(uid) if self.diva_queue is not None else 0
            who = "Owner" if is_own_dm else "Anda"
            self._send_dm_tracked(
                uid,
                chat_id,
                f"🧹 <b>Memori sesi AI {who} berhasil direset</b> (<code>{del_n}</code> pesan dihapus dari konteks; mulai percakapan baru).\n"
                f"<i>Ingin sekaligus menghapus gelembung chat di layar DM? Ketik <code>/clear_chat</code> atau klik tombol di bawah.</i>",
                reply_markup=self.diva_menu_keyboard(is_own_dm),
            )
            return

        if cmd in ("/clear_chat", "/hapus_chat"):
            if not is_authorized_dm:
                return
            self.clear_user_diva_chat_and_session(uid, chat_id, is_owner=is_own_dm, extra_msg_ids=[incoming_mid] if incoming_mid > 0 else [])
            return

        if cmd in ("/diva", "/deep", "/berat"):
            if not is_authorized_dm:
                return  # Complete silence for strangers!
            force_deep = cmd in ("/deep", "/berat")
            q_txt = text[len(parts[0]):].strip()
            img_b64, img_mime = self._extract_photo_b64(msg) if has_photo else (None, "image/jpeg")
            if not q_txt and not img_b64:
                provs = ", ".join(self.diva_queue.llm_router.configured_providers()) if self.diva_queue else "STANDBY"
                self._send_dm_tracked(
                    uid,
                    chat_id,
                    f"🤖 <b>DIVA AI Analyst — Sesi Privat Anda</b>\n"
                    f"Engine Aktif: <code>{html.escape(provs or 'BELUM ADA API KEY')}</code>\n"
                    f"• Kirim pertanyaan teks atau <b>kirim gambar chart (Gold/BTC/ETH/XAG)</b> langsung di DM ini.\n"
                    f"• Gunakan <code>/deep pertanyaan</code> untuk penalaran berat (NVIDIA Nemotron).\n"
                    f"• Gunakan <code>/reset_diva</code> (reset memori) atau <code>/clear_chat</code> (reset + hapus chat sekaligus).",
                    reply_markup=self.diva_menu_keyboard(is_own_dm),
                )
                return
            if self.diva_queue is not None:
                q_final = q_txt or "Analisa gambar chart ini secara mendalam berdasarkan data ATHENA & kaidah LUX."
                tier = "VIP" if is_own_dm else str(mem_dm["tier"])
                lim = 9999 if is_own_dm else int(mem_dm.get("diva_daily_quota", 15))
                _, ack, tk = self.diva_queue.submit_ticket(
                    uid, chat_id, q_final, tier=tier, is_owner=is_own_dm, daily_limit=lim,
                    image_b64=img_b64, image_mime=img_mime, force_deep=force_deep,
                )
                _, ack_mid = self._send_dm_tracked(uid, chat_id, ack)
                if tk is not None and ack_mid > 0:
                    tk.ack_msg_id = ack_mid
            return

        # ---------------- Strict Owner-Only Commands ----------------
        if cmd in ("/admin", "/revoke", "/revokecode", "/bind_athena", "/bind_lux", "/broadcast"):
            if uid != self.owner_id:
                return  # Complete silence for non-owners (zero confirmation bot is listening!)
            if cmd == "/admin":
                tmap = self.store.get_topic_map()
                self.tg.send_message(
                    chat_id,
                    f"👑 <b>[PANEL OWNER — ATHENA × LUX × DIVA]</b>\n"
                    f"• Forum Grup: <code>{tmap['group_chat_id'] or 'Belum di-bind (/bind_group di grup)'}</code>\n"
                    f"• Topics: Makro=<code>{tmap['topic_macro_id']}</code> | Mikro=<code>{tmap['topic_micro_id']}</code> | LUX=<code>{tmap['topic_lux_id']}</code> | DIVA=<code>{tmap['topic_diva_id']}</code>\n"
                    f"• Anti-Forward: <b>AKTIF</b> (<code>protect_content=True</code> di Topik #3/#4/#5 &amp; DM Member)\n\n"
                    f"Perintah cepat Owner:\n"
                    f"• <code>/broadcast Pesan pengumuman...</code> — kirim pengumuman ke General Grup &amp; seluruh member aktif\n"
                    f"• <code>/clear_chat</code> / <code>/reset_diva</code> — bersihkan chat &amp; memori sesi Owner kapan saja\n"
                    f"• <code>/revoke USER_ID</code> | <code>/revokecode KODE</code> — cabut akses / batalkan kode",
                    reply_markup=self.admin_keyboard(),
                )
            elif cmd == "/broadcast":
                b_txt = text[len(parts[0]):].strip()
                if not b_txt:
                    self.tg.send_message(chat_id, "Format: <code>/broadcast Pengumuman resmi di sini...</code>")
                    return
                formatted = f"📢 <b>[PENGUMUMAN RESMI — ATHENA × LUX]</b>\n\n{html.escape(b_txt)}"
                sent_targets = 0
                gid = self.store.get_topic_map().get("group_chat_id", 0)
                if gid != 0:
                    if self.tg.send_message(gid, formatted).get("ok"):
                        sent_targets += 1
                for m in self.store.list_members(only_active=True, limit=200):
                    if int(m["user_id"]) != self.owner_id:
                        if self.tg.send_message(int(m["user_id"]), formatted).get("ok"):
                            sent_targets += 1
                self.tg.send_message(chat_id, f"✅ Broadcast terkirim ke <code>{sent_targets}</code> tujuan (General Grup + Member Aktif).")
            elif cmd == "/bind_athena" and len(parts) >= 2:
                self.store.set_config("athena_channel_id", parts[1].strip())
                self.tg.send_message(chat_id, f"✅ Channel ATHENA (Berita Makro/Mikro) diset ke <code>{html.escape(parts[1].strip())}</code>.")
            elif cmd == "/bind_lux" and len(parts) >= 2:
                self.store.set_config("lux_channel_id", parts[1].strip())
                self.tg.send_message(chat_id, f"✅ Channel LUX (Setup &amp; Hasil) diset ke <code>{html.escape(parts[1].strip())}</code>.")
            elif cmd == "/revoke" and len(parts) >= 2:
                try:
                    target_uid = int(parts[1])
                except ValueError:
                    self.tg.send_message(chat_id, "Format salah. Gunakan angka USER_ID: <code>/revoke 123456789</code>")
                    return
                ok_r = self.store.revoke_member(target_uid)
                for cid in self.store.get_managed_chat_ids():
                    self.tg.kick_member(cid, target_uid)
                self.tg.send_message(chat_id, f"🚫 Akses member <code>{target_uid}</code> dicabut (DB={ok_r}) &amp; dikeluarkan dari semua grup/channel.")
            elif cmd == "/revokecode" and len(parts) >= 2:
                c = parts[1].strip().upper()
                ok_c = self.store.revoke_code(c)
                self.tg.send_message(chat_id, f"{'✅' if ok_c else '❌'} Pembatalan kode <code>{c}</code>: {'berhasil' if ok_c else 'tidak ditemukan / sudah terpakai'}.")
            return

        # Natural-language Private DM Chat with DIVA AI (ONLY for Owner & Active Members; strangers = SILENT!)
        if not text.startswith("/"):
            if not is_authorized_dm:
                return  # Complete silence for strangers!
            if self.diva_queue is not None:
                tier = "VIP" if is_own_dm else str(mem_dm["tier"])
                lim = 9999 if is_own_dm else int(mem_dm.get("diva_daily_quota", 15))
                _, ack, tk = self.diva_queue.submit_ticket(uid, chat_id, text, tier=tier, is_owner=is_own_dm, daily_limit=lim)
                _, ack_mid = self._send_dm_tracked(uid, chat_id, ack)
                if tk is not None and ack_mid > 0:
                    tk.ack_msg_id = ack_mid
            return

    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb.get("id", ""))
        uid = int(cb.get("from", {}).get("id", 0))
        chat_id = int(cb.get("message", {}).get("chat", {}).get("id", uid))
        cb_mid = int(cb.get("message", {}).get("message_id", 0) or 0)
        data = str(cb.get("data", ""))

        # ---------------- DIVA Quick-Menu Callbacks (Owner & ACTIVE Members ONLY; Strangers = SILENT!) ----------------
        if data.startswith("diva:"):
            is_own = (uid == self.owner_id)
            mem = self.store.get_member(uid)
            if (not is_own) and (not mem or mem["status"] != "ACTIVE"):
                return  # Complete silence for strangers!
            if data == "diva:reset":
                del_n = self.diva_queue.sessions.clear_history(uid) if self.diva_queue is not None else 0
                self.tg.answer_callback(cb_id, f"Memori AI direset ({del_n} pesan)")
                self._send_dm_tracked(
                    uid, chat_id,
                    f"🧹 <b>Memori sesi AI Anda sudah direset</b> (<code>{del_n}</code> pesan dihapus; konteks baru siap).",
                    reply_markup=self.diva_menu_keyboard(is_own),
                )
                return
            if data == "diva:clear_chat":
                self.tg.answer_callback(cb_id, "Menghapus chat & reset sesi...")
                self.clear_user_diva_chat_and_session(uid, chat_id, is_owner=is_own, extra_msg_ids=[cb_mid] if cb_mid > 0 else [])
                return
            if data == "diva:help:chart":
                self.tg.answer_callback(cb_id, "Panduan kirim chart")
                self._send_dm_tracked(
                    uid, chat_id,
                    "📸 <b>Panduan Analisa Chart DIVA Vision:</b>\n"
                    "1. Kirim langsung <b>screenshot/foto chart</b> (XAUUSD, XAGUSD, BTCUSD, ETHUSD) ke DM ini.\n"
                    "2. Pastikan <b>nama pair, timeframe, dan angka sumbu harga</b> terlihat jelas (tidak terpotong/buram).\n"
                    "3. Boleh tambahkan caption pertanyaan (atau <code>/deep</code> untuk bedah struktur lebih dalam).\n"
                    "<i>🔒 Foto diproses 100% di RAM lalu langsung dihapus — tidak disimpan ke disk.</i>",
                    reply_markup=self.diva_menu_keyboard(is_own),
                )
                return
            quick_prompts = {
                "diva:ask:gold": "Berikan ringkasan analisa live XAUUSD (Gold) saat ini: harga live, tren H4/H1, chop ER, konteks makro ATHENA, dan disiplin filter LUX.",
                "diva:ask:btc": "Berikan ringkasan analisa live BTCUSD & ETHUSD saat ini: harga live, Coinbase Premium CB1, posisi Whale vs Ritel, tren H4/H1, dan filter LUX.",
                "diva:ask:macro": "Ringkas kondisi makro global & berita terbaru hari ini (HYG/IEF credit, DXY, US10Y, Fear & Greed, jadwal News Tier-1) dan dampaknya ke Gold & Kripto.",
            }
            if data in quick_prompts and self.diva_queue is not None:
                self.tg.answer_callback(cb_id, "Memproses analisa DIVA...")
                tier = "VIP" if is_own else str(mem["tier"])
                lim = 9999 if is_own else int(mem.get("diva_daily_quota", 15))
                _, ack, tk = self.diva_queue.submit_ticket(uid, chat_id, quick_prompts[data], tier=tier, is_owner=is_own, daily_limit=lim)
                _, ack_mid = self._send_dm_tracked(uid, chat_id, ack)
                if tk is not None and ack_mid > 0:
                    tk.ack_msg_id = ack_mid
                return
            return

        if uid != self.owner_id:
            return  # Complete silence for non-owner admin callback probes!

        if data.startswith("adm:gen:") or data.startswith("adm:gen_vip:"):
            is_vip_code = data.startswith("adm:gen_vip:")
            days = int(data.split(":")[2])
            tier_lbl = "VIP" if is_vip_code else "STANDARD"
            rec = self.store.generate_redeem_code(duration_days=days, tier=tier_lbl)
            lbl = "Permanen" if days == 0 else f"{days} Hari"
            quota_note = "50 chat DIVA/hari + Antrean Prioritas VIP" if is_vip_code else "15 chat DIVA/hari"
            self.tg.answer_callback(cb_id, f"Kode {tier_lbl} {lbl} dibuat!")
            self.tg.send_message(
                chat_id,
                f"🎟️ <b>Kode Redeem Baru ({tier_lbl} • {lbl})</b>\n"
                f"Kode: <code>{rec['code']}</code>\n"
                f"Benefit: <i>{quota_note}</i>\n"
                f"🔗 Link 1-Klik untuk calon member:\n"
                f"<code>https://t.me/YourAthenaDivaBot?start={rec['code']}</code>\n"
                f"<i>(Atau kirim manual: <code>/redeem {rec['code']}</code>)</i>",
            )
        elif data == "adm:codes":
            codes = self.store.list_active_codes(limit=20)
            self.tg.answer_callback(cb_id, f"{len(codes)} kode aktif")
            if not codes:
                self.tg.send_message(chat_id, "📋 Tidak ada kode redeem aktif saat ini.")
            else:
                lines = ["📋 <b>Daftar Kode Redeem Aktif:</b>"]
                for c in codes:
                    dur = "Permanen" if c["duration_days"] == 0 else f"{c['duration_days']}h"
                    lines.append(f"• <code>{c['code']}</code> ({dur} | {c['tier']})")
                lines.append("\n<i>Batalkan kode: /revokecode KODE</i>")
                self.tg.send_message(chat_id, "\n".join(lines))
        elif data == "adm:members":
            mems = self.store.list_members(only_active=True, limit=30)
            self.tg.answer_callback(cb_id, f"{len(mems)} member aktif")
            if not mems:
                self.tg.send_message(chat_id, "👥 Belum ada member aktif.")
            else:
                lines = ["👥 <b>Daftar Member Aktif:</b>"]
                for m in mems:
                    exp = m["expires_utc"][:10] if m["expires_utc"] else "Permanen"
                    un = f"@{m['username']}" if m["username"] else m["full_name"]
                    lines.append(f"• <code>{m['user_id']}</code> ({html.escape(un)}) — {m['status']} | s/d <code>{exp}</code>")
                lines.append("\n<i>Cabut akses: /revoke USER_ID</i>")
                self.tg.send_message(chat_id, "\n".join(lines))
        elif data == "adm:setup_topics":
            gid = self.store.get_topic_map().get("group_chat_id", 0)
            if gid == 0:
                self.tg.answer_callback(cb_id, "Bind grup dulu!")
                self.tg.send_message(chat_id, "⚠️ Masukkan bot sebagai Admin (Manage Topics + Invite Users + Ban Users) ke Private Forum Group Anda, lalu ketik <code>/bind_group</code> di dalam grup tersebut.")
                return
            self.tg.answer_callback(cb_id, "Membuat 4 topic...")
            results = []
            for cfg_k, tname, col in DEFAULT_TOPICS_META:
                existing = int(self.store.get_config(cfg_k, "0") or 0)
                if existing > 0:
                    results.append(f"• {tname}: sudah ada (ID <code>{existing}</code>)")
                    continue
                ok_t, tid, err_t = self.tg.create_forum_topic(gid, tname, col)
                if ok_t:
                    self.store.set_config(cfg_k, tid)
                    results.append(f"• ✅ {tname}: ID <code>{tid}</code>")
                else:
                    results.append(f"• ❌ {tname}: gagal ({html.escape(err_t)})")
            self.tg.send_message(chat_id, "🛠️ <b>Hasil Auto-Setup 4 Topic Grup:</b>\n" + "\n".join(results))
        elif data == "adm:pub_macro":
            self.tg.answer_callback(cb_id, "Mengambil data makro...")
            msg = self.run_macro_briefing(force=True)
            self.tg.send_message(chat_id, f"📰 <b>Status Kirim ATHENA Makro:</b> {html.escape(msg)}")
        elif data == "adm:pub_micro":
            self.tg.answer_callback(cb_id, "Mengambil data mikro...")
            msg = self.run_micro_briefing(force=True)
            self.tg.send_message(chat_id, f"🔬 <b>Status Kirim ATHENA Mikro:</b> {html.escape(msg)}")
        elif data == "adm:pub_weekly":
            self.tg.answer_callback(cb_id, "Mengirim Rekap Mingguan LUX...")
            msg = self.run_weekly_lux_scorecard(force=True)
            self.tg.send_message(chat_id, f"📅 <b>Status Kirim Rekap LUX:</b> {html.escape(msg)}")
        elif data == "adm:reset_owner":
            self.tg.answer_callback(cb_id, "Mereset sesi & chat Owner...")
            self.clear_user_diva_chat_and_session(self.owner_id, chat_id, is_owner=True)
        elif data == "adm:purge_members":
            self.tg.answer_callback(cb_id, "Membersihkan semua sesi member...")
            res_p = self.diva_queue.sessions.purge_all_member_sessions_now(self.owner_id) if self.diva_queue else {"deleted_messages": 0}
            self.tg.send_message(
                chat_id,
                f"🗑️ <b>Seluruh memori sesi member telah dibersihkan</b> (<code>{res_p['deleted_messages']}</code> pesan dihapus + VACUUM; sesi Owner tetap utuh).",
            )
        elif data == "adm:status":
            self.tg.answer_callback(cb_id, "Cek status...")
            _, lstats = fetch_lux_positions_readonly(self.lux_db_path)
            mems = self.store.list_members(only_active=True)
            codes = self.store.list_active_codes()
            provs = ", ".join(self.diva_queue.llm_router.configured_providers()) if self.diva_queue else ""
            sstat = self.diva_queue.sessions.get_storage_stats(self.owner_id) if self.diva_queue else {"owner_messages": 0, "member_messages": 0, "db_size_kb": 0.0}
            self.tg.send_message(
                chat_id,
                f"📊 <b>[STATUS SISTEM ATHENA × LUX × DIVA]</b>\n"
                f"• Member Aktif: <code>{len(mems)}</code> | Kode Belum Dipakai: <code>{len(codes)}</code>\n"
                f"• Rekam Publik LUX P32_C5: <code>{lstats['open_count']}</code> aktif / <code>{lstats['closed_count']}</code> selesai "
                f"(<b>{lstats['sum_r']:+.2f}R</b> | PF <b>{lstats['pf_r']:.2f}</b>)\n"
                f"• Engine DIVA AI: <code>{html.escape(provs or 'STANDBY (menunggu API key)')}</code>\n"
                f"• Penyimpanan Sesi DIVA: <code>{sstat['db_size_kb']} KB</code> "
                f"(Owner: <code>{sstat['owner_messages']}</code> permanen | Member: <code>{sstat['member_messages']}</code> auto-hapus 24j)",
            )

    # ---------------- Scheduled & Read-Only Publishing Jobs ----------------
    def run_macro_briefing(self, force: bool = False, slot_key: str = "") -> str:
        if slot_key and (not force) and self.store.is_published(slot_key):
            return "Sudah terkirim sebelumnya (skip duplikat)"
        snap = self.athena.fetch_macro_snapshot()
        headlines = self.athena.fetch_breaking_rss_headlines(max_items=4)
        txt = self.athena.format_macro_briefing_id(snap, headlines)
        res = self.publish_to_topic("macro", txt)
        if res.get("ok"):
            if slot_key:
                self.store.mark_published(slot_key, "sched_macro")
            return "Terkirim ke Topic Makro ✅"
        err = str(res.get("error") or res.get("description") or "Unknown")
        if (not force) and self.owner_id:
            self.tg.send_message(self.owner_id, f"⚠️ <b>[ATHENA ALERT]</b> Gagal kirim Briefing Makro terjadwal: <code>{html.escape(err)}</code>")
        return f"Gagal ({err})"

    def run_micro_briefing(self, force: bool = False, slot_key: str = "") -> str:
        if slot_key and (not force) and self.store.is_published(slot_key):
            return "Sudah terkirim sebelumnya (skip duplikat)"
        snap = self.athena.fetch_micro_snapshot()
        txt = self.athena.format_micro_briefing_id(snap)
        res = self.publish_to_topic("micro", txt)
        if res.get("ok"):
            if slot_key:
                self.store.mark_published(slot_key, "sched_micro")
            return "Terkirim ke Topic Mikro ✅"
        err = str(res.get("error") or res.get("description") or "Unknown")
        if (not force) and self.owner_id:
            self.tg.send_message(self.owner_id, f"⚠️ <b>[ATHENA ALERT]</b> Gagal kirim Briefing Mikro terjadwal: <code>{html.escape(err)}</code>")
        return f"Gagal ({err})"

    def run_weekly_lux_scorecard(self, force: bool = False, slot_key: str = "") -> str:
        if slot_key and (not force) and self.store.is_published(slot_key):
            return "Sudah terkirim sebelumnya (skip duplikat)"
        txt = format_lux_weekly_scorecard_id(self.lux_db_path)
        res = self.publish_to_topic("lux", txt)
        if res.get("ok"):
            if slot_key:
                self.store.mark_published(slot_key, "sched_weekly_lux")
            return "Terkirim ke Topic LUX ✅"
        err = str(res.get("error") or res.get("description") or "Unknown")
        return f"Gagal ({err})"

    def poll_breaking_news_and_tier1_h60(self) -> int:
        sent = 0
        # 1) H-60m Tier-1 Macro Alert (strictly synchronized with LUX News Shield!)
        now_ts = pd.Timestamp.now(tz="UTC")
        self.athena.news_guard.refresh_if_due(self.athena.session)
        for ev in self.athena.news_guard.get_all_events(now_ts):
            mins = (ev.ts_utc - now_ts).total_seconds() / 60.0
            if 5.0 <= mins <= 62.0:
                ikey = f"tier1_h60_{ev.ts_utc.strftime('%Y%m%d%H%M')}_{ev.title[:24]}"
                if not self.store.is_published(ikey):
                    txt = self.athena.format_tier1_h60_warning_id(ev.title, ev.ts_utc.strftime("%Y-%m-%d %H:%M UTC"), mins)
                    if self.publish_to_topic("macro", txt).get("ok"):
                        self.store.mark_published(ikey, "tier1_h60")
                        sent += 1

        # 2) Breaking High-Impact RSS Headlines (score >= 4, max 2 per poll; auto-translated & summarized in Bahasa Indonesia!)
        for item in self.athena.fetch_breaking_rss_headlines(max_items=6):
            if item["score"] < 4 or sent >= 2:
                continue
            if not self.store.is_published(item["item_key"]):
                sum_id = ""
                if self.diva_queue is not None:
                    try:
                        sum_id = self.diva_queue.llm_router.summarize_breaking_news_id(
                            item["title"], source=item.get("source", ""), category=item.get("category", "")
                        )
                    except Exception:
                        sum_id = ""
                txt = self.athena.format_breaking_headline_id(item, summary_id=sum_id)
                if self.publish_to_topic("macro", txt).get("ok"):
                    self.store.mark_published(item["item_key"], "rss_breaking")
                    sent += 1
        return sent

    def poll_lux_sanitized_relay(self) -> int:
        """Strictly Read-Only poll of LIVE P32_C5 position_history.db -> publishes sanitized setups/closes ONLY to Topic `lux`!"""
        positions, pub_stats = fetch_lux_positions_readonly(self.lux_db_path)
        sent = 0
        for p in positions:
            pid = int(p["position_id"])
            open_key = f"lux_open_{pid}"
            if not self.store.is_published(open_key):
                txt_open = format_lux_public_setup_id(p)
                if self.publish_to_topic("lux", txt_open).get("ok"):
                    self.store.mark_published(open_key, "lux_open")
                    sent += 1
            if str(p.get("status", "")).startswith("CLOSED") or p.get("status") == "ORPHAN_RECOVERED":
                close_key = f"lux_close_{pid}"
                if not self.store.is_published(close_key):
                    txt_cl = format_lux_public_close_id(p, pub_stats)
                    if self.publish_to_topic("lux", txt_cl).get("ok"):
                        self.store.mark_published(close_key, "lux_close")
                        sent += 1
        return sent

    def sweep_expired_members(self, now_dt: datetime | None = None) -> int:
        now = now_dt or utc_now()
        # 1) Proactive H-3 & H-1 Expiry Renewal Reminders (boosts retention without manual tracking!)
        for m in self.store.list_members(only_active=True, limit=200):
            exp_s = str(m.get("expires_utc") or "")
            if not exp_s:
                continue
            try:
                exp_dt = datetime.fromisoformat(exp_s)
            except ValueError:
                continue
            rem_hours = (exp_dt - now).total_seconds() / 3600.0
            uid = int(m["user_id"])
            exp_day = exp_s[:10]
            for tag, lo_h, hi_h, label_id in (
                ("h3", 24.0, 72.0, "3 hari lagi"),
                ("h1", 0.5, 24.0, "kurang dari 24 jam"),
            ):
                rkey = f"exp_rem_{tag}_{uid}_{exp_day}"
                if lo_h < rem_hours <= hi_h and not self.store.is_published(rkey):
                    res_r = self.tg.send_message(
                        uid,
                        f"⏰ <b>Pengingat Masa Aktif ATHENA × LUX</b>\n"
                        f"Akses Anda (Tier: <code>{m['tier']}</code>) akan berakhir dalam <b>{label_id}</b> (<code>{exp_day} UTC</code>).\n"
                        f"Hubungi Owner lebih awal untuk perpanjangan kode redeem agar akses Anda tidak terputus.",
                    )
                    if res_r.get("ok"):
                        self.store.mark_published(rkey, f"exp_reminder_{tag}")
                        if self.owner_id:
                            un = f"@{m['username']}" if m.get("username") else m.get("full_name", "")
                            self.tg.send_message(
                                self.owner_id,
                                f"🔔 <b>[PENGINGAT PERPANJANGAN {tag.upper()}]</b> Member <code>{uid}</code> ({html.escape(str(un))}) berakhir <code>{exp_day}</code>.",
                            )

        # 2) Expire & remove overdue members cleanly
        expired = self.store.find_and_mark_expired_members(now_dt=now)
        managed = self.store.get_managed_chat_ids()
        for m in expired:
            uid = int(m["user_id"])
            for cid in managed:
                self.tg.kick_member(cid, uid)
            self.tg.send_message(uid, "⏳ Masa berlaku akses ATHENA × LUX Anda telah berakhir. Hubungi Owner untuk kode redeem baru.")
        return len(expired)


# ==============================================================================
# DRY-RUN VERIFICATION & LIVE POLLING LOOP
# ==============================================================================
def run_dry_run_preview() -> Path:
    """Fetch REAL free ATHENA Macro/Micro/RSS feeds + verify LUX sanitization + AccessStore without needing Bot Token!"""
    print("=== ATHENA × LUX DRY-RUN LIVE FEED & SANITIZATION PREVIEW ===", flush=True)
    athena = AthenaIntelEngine(BOT_DATA_DIR / "dry_run_cache")
    macro_snap = athena.fetch_macro_snapshot()
    headlines = athena.fetch_breaking_rss_headlines(max_items=4)
    micro_snap = athena.fetch_micro_snapshot()
    _, lstats = fetch_lux_positions_readonly(DEFAULT_LUX_DB)

    txt_macro = athena.format_macro_briefing_id(macro_snap, headlines)
    txt_micro = athena.format_micro_briefing_id(micro_snap)
    sample_open = format_lux_public_setup_id({
        "symbol": "XAUUSDc", "horizon": "M30", "side": 1, "entry_fill_px": 3615.50,
        "initial_sl": 3598.20, "initial_tp": 3719.30, "forecast_p_tp": 0.485,
        "forecast_ev_r": 0.36, "forecast_summary": "Arah: Lanjut Naik | H4=+0.72 ER=0.41",
        "entry_reason": "Momentum M30 & tren H4 sepakat naik | Didukung arus order Binance LIVE",
    })

    prev_path = BOT_DATA_DIR / "dry_run_preview.md"
    prev_path.write_text(
        "# ATHENA × LUX — Dry-Run Preview (100% Live Free Feeds, Zero LLM)\n\n"
        "## Topic #1: ATHENA — Berita & Makro\n\n" + txt_macro + "\n\n---\n\n"
        "## Topic #2: ATHENA — Mikro & Arus Institusi\n\n" + txt_micro + "\n\n---\n\n"
        "## Topic #3: LUX — Setup & Hasil (Contoh Tersanitasi)\n\n" + sample_open + "\n",
        encoding="utf-8",
    )
    print(f"  [OK] Macro Credit: {macro_snap.get('credit')} | Benchmarks: {list(macro_snap.get('benchmarks', {}).keys())} | Headlines: {len(headlines)}", flush=True)
    print(f"  [OK] Micro Coinbase: {micro_snap.get('coinbase')} | Positioning: {list(micro_snap.get('positioning', {}).keys())}", flush=True)
    print(f"  [OK] Read-Only LUX DB stats: {lstats}", flush=True)
    print(f"  [OK] Preview saved -> {prev_path}", flush=True)
    return prev_path


def run_bot_daemon() -> None:
    env = load_env_file(ROOT / ".env")
    token = env.get("ATHENA_BOT_TOKEN", "").strip()
    owner_id = int(env.get("TELEGRAM_OWNER_ID", "0") or 0)
    if not token:
        raise RuntimeError(
            "ATHENA_BOT_TOKEN belum diisi di .env! Buat bot gratis di @BotFather, tambahkan ATHENA_BOT_TOKEN=... ke .env, lalu jalankan ulang."
        )

    store = AccessStore(BOT_DB_PATH)
    # Sync optional env topic / dual-channel overrides if provided
    for env_k, cfg_k in [
        ("ATHENA_GROUP_CHAT_ID", "group_chat_id"),
        ("ATHENA_TOPIC_MACRO_ID", "topic_macro_id"),
        ("ATHENA_TOPIC_MICRO_ID", "topic_micro_id"),
        ("ATHENA_TOPIC_LUX_ID", "topic_lux_id"),
        ("ATHENA_TOPIC_DIVA_ID", "topic_diva_id"),
        ("ATHENA_NEWS_CHANNEL_ID", "athena_channel_id"),
        ("ATHENA_LUX_CHANNEL_ID", "lux_channel_id"),
    ]:
        if env.get(env_k, "").strip():
            store.set_config(cfg_k, env[env_k].strip())

    athena = AthenaIntelEngine(BOT_DATA_DIR / "intel_cache")
    tg = TelegramBotClient(token)
    me = tg.call("getMe")
    bot_uid = int(me.get("result", {}).get("id", 0) or 0)
    # Detect LUX personal bot ID too so both ATHENA & LUX bots are whitelisted in locked topics!
    auth_bots: set[int] = {bot_uid} if bot_uid > 0 else set()
    lux_tok = env.get("TELEGRAM_BOT_TOKEN", "").strip()
    if lux_tok and ":" in lux_tok:
        try:
            auth_bots.add(int(lux_tok.split(":", 1)[0]))
        except ValueError:
            pass

    diva_sessions = DivaSessionStore(BOT_DATA_DIR / "diva_sessions.db")
    llm_router = CloudLLMRouter(env)
    ctrl_holder: list[AthenaLuxBotController] = []
    diva_queue = DivaPriorityQueueManager(
        sessions=diva_sessions,
        llm_router=llm_router,
        on_reply=lambda tk, rep, prov: ctrl_holder[0].send_diva_ticket_reply(tk, rep, prov) if ctrl_holder else None,
        context_provider=lambda: ctrl_holder[0].get_shared_athena_context() if ctrl_holder else "",
    )
    ctrl = AthenaLuxBotController(store, athena, tg, owner_id=owner_id, diva_queue=diva_queue, authorized_bot_ids=auth_bots)
    ctrl_holder.append(ctrl)
    # Initial 24-hour member session cleanup on startup (Owner strictly exempt!)
    purge_init = diva_sessions.purge_expired_member_sessions(owner_id=owner_id, max_age_hours=24.0)
    diva_queue.start()

    print(
        f"[{datetime.now().strftime('%H:%M:%S WIB')}] [ATHENA_LUX_BOT] Online sebagai @{me.get('result', {}).get('username', '?')} | "
        f"Owner={owner_id} | AuthBots={sorted(auth_bots)} | LLM={llm_router.configured_providers() or ['STANDBY']} | "
        f"Purge24hInit={purge_init}",
        flush=True,
    )

    offset = 0
    last_lux_ep = 0.0
    last_rss_ep = 0.0
    last_exp_ep = 0.0
    last_purge_ep = time.time()
    last_macro_slot = ""
    last_micro_slot = ""

    while True:
        try:
            # 1) Long-poll Telegram updates (10s timeout -> responsive & ultra-low CPU!)
            upds = tg.call(
                "getUpdates",
                {"offset": offset, "timeout": 10, "allowed_updates": ["message", "callback_query", "chat_join_request"]},
                timeout=16.0,
            )
            if upds.get("ok"):
                for u in upds.get("result", []):
                    offset = max(offset, int(u["update_id"]) + 1)
                    try:
                        ctrl.handle_update(u)
                    except Exception as exc_u:
                        print(f"[UPD_ERR] {exc_u}", flush=True)

            now_ep = time.time()
            now_dt = utc_now()

            # 2) Read-Only LUX sanitized relay every 15s (Topic #3)
            if now_ep - last_lux_ep >= 15.0:
                last_lux_ep = now_ep
                ctrl.poll_lux_sanitized_relay()

            # 3) Breaking RSS + Tier-1 H-60m alert every 10m (Topic #1)
            if now_ep - last_rss_ep >= 600.0:
                last_rss_ep = now_ep
                ctrl.poll_breaking_news_and_tier1_h60()

            # 4) Scheduled ATHENA Macro Briefings (00:30 UTC / 07:30 WIB & 12:00 UTC / 19:00 WIB -> Topic #3)
            #    Persisted in SQLite `published_items` so restarts NEVER double-post!
            macro_key = f"sched_macro_{now_dt.strftime('%Y%m%d')}_{'AM' if now_dt.hour < 12 else 'PM'}"
            if ((now_dt.hour == 0 and now_dt.minute >= 30) or (now_dt.hour == 12)) and not store.is_published(macro_key):
                res_m = ctrl.run_macro_briefing(slot_key=macro_key)
                print(f"[{datetime.now().strftime('%H:%M:%S WIB')}] [ATHENA_SCHED] {macro_key} -> {res_m}", flush=True)

            # 5) Scheduled ATHENA Micro Briefings every 4 hours (00:05, 04:05, 08:05, ... UTC -> Topic #4)
            micro_key = f"sched_micro_{now_dt.strftime('%Y%m%d')}_{now_dt.hour // 4}"
            if (now_dt.hour % 4 == 0 and now_dt.minute >= 5) and not store.is_published(micro_key):
                res_mi = ctrl.run_micro_briefing(slot_key=micro_key)
                print(f"[{datetime.now().strftime('%H:%M:%S WIB')}] [ATHENA_SCHED] {micro_key} -> {res_mi}", flush=True)

            # 5b) Scheduled Weekly Transparent LUX Scorecard (Sunday 01:00 UTC / 08:00 WIB -> Topic #5)
            wk_key = f"sched_weekly_lux_{now_dt.strftime('%G_W%V')}"
            if now_dt.weekday() == 6 and now_dt.hour == 1 and not store.is_published(wk_key):
                res_wk = ctrl.run_weekly_lux_scorecard(slot_key=wk_key)
                print(f"[{datetime.now().strftime('%H:%M:%S WIB')}] [ATHENA_SCHED] {wk_key} -> {res_wk}", flush=True)

            # 6) Membership Expiry Auto-Sweep every 15m
            if now_ep - last_exp_ep >= 900.0:
                last_exp_ep = now_ep
                ctrl.sweep_expired_members()

            # 7) 24-Hour Automated Member Session Auto-Purge every 30m (Owner STRICTLY exempt!)
            if now_ep - last_purge_ep >= 1800.0:
                last_purge_ep = now_ep
                res_p = diva_sessions.purge_expired_member_sessions(owner_id=owner_id, max_age_hours=24.0)
                if res_p["deleted_messages"] > 0:
                    print(f"[{datetime.now().strftime('%H:%M:%S WIB')}] [DIVA_PURGE_24H] {res_p}", flush=True)

        except Exception as exc:
            print(f"[LOOP_WARN] {exc}", flush=True)
            time.sleep(5.0)


def main() -> None:
    ap = argparse.ArgumentParser(description="ATHENA × LUX Private Forum-Topics Telegram Bot")
    ap.add_argument("--dry-run", action="store_true", help="Run live free-feed preview without requiring Bot Token")
    args = ap.parse_args()
    if args.dry_run:
        run_dry_run_preview()
    else:
        run_bot_daemon()


if __name__ == "__main__":
    main()
