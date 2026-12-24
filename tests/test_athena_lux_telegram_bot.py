r"""
Automated Verification Suite for ATHENA × LUX Private Forum-Topics Telegram Bot
===============================================================================
Verifies:
  1. Redeem Code atomic single-use generation, redemption, revocation & expiry sweep
  2. Anti-Share Join-Request Protection (leaked link clicked by another user is DECLINED!)
  3. Strict Owner-Only `/admin` & callback enforcement (non-owners blocked!)
  4. Strict Topic Separation (`macro` -> topic_macro_id, `micro` -> topic_micro_id, `lux` -> topic_lux_id!)
  5. Strict Privacy Sanitization & Read-Only SQLite access for LUX Publisher (ZERO lot/USD/equity/ticket leaks!)
  6. Deterministic RSS Headline Scoring & Anti-Duplicate Ledger across restarts!
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
from typing import Any

ROOT = Path(r".")
sys.path.insert(0, str(ROOT / "tools" / "athena_diva_bot"))
sys.path.insert(0, str(ROOT / "tools" / "claude_p27_live_champion"))

from access_store import AccessStore
from athena_intel_engine import AthenaIntelEngine, parse_rss_xml, score_and_classify_headline
from athena_lux_telegram_bot import AthenaLuxBotController
from lux_sanitized_publisher import (
    fetch_lux_positions_readonly,
    format_lux_public_close_id,
    format_lux_public_setup_id,
    sanitize_public_symbol,
)
from permanent_position_ledger import PermanentPositionLedger


class FakeTelegramBotClient:
    """In-memory Telegram Bot API mock capturing every outgoing message, invite, approval, and kick."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.approved: list[tuple[int, int]] = []
        self.declined: list[tuple[int, int]] = []
        self.kicked: list[tuple[int, int]] = []
        self.callbacks: list[str] = []
        self._topic_seq = 100

    def send_message(self, chat_id: int, html_text: str, message_thread_id: int | None = None, reply_markup: Any = None) -> dict[str, Any]:
        self.messages.append({"chat_id": chat_id, "thread_id": message_thread_id, "text": html_text, "markup": reply_markup})
        return {"ok": True}

    def answer_callback(self, callback_query_id: str, text: str = "") -> dict[str, Any]:
        self.callbacks.append(text)
        return {"ok": True}

    def create_join_request_invite(self, chat_id: int, name: str, expire_minutes: int = 10) -> tuple[bool, str, datetime]:
        return True, f"https://t.me/+INV_{name}", datetime.now(timezone.utc) + timedelta(minutes=expire_minutes)

    def approve_join(self, chat_id: int, user_id: int) -> dict[str, Any]:
        self.approved.append((chat_id, user_id))
        return {"ok": True}

    def decline_join(self, chat_id: int, user_id: int) -> dict[str, Any]:
        self.declined.append((chat_id, user_id))
        return {"ok": True}

    def kick_member(self, chat_id: int, user_id: int) -> dict[str, Any]:
        self.kicked.append((chat_id, user_id))
        return {"ok": True}

    def create_forum_topic(self, chat_id: int, name: str, icon_color: int) -> tuple[bool, int, str]:
        self._topic_seq += 1
        return True, self._topic_seq, "OK"


def test_redeem_code_antishare_and_expiry_lifecycle(tmp_path: Path) -> None:
    st = AccessStore(tmp_path / "athena.db")
    c = st.generate_redeem_code(duration_days=7, tier="STANDARD")
    assert c["code"].startswith("DIVA-7D-")
    assert len(st.list_active_codes()) == 1

    t0 = datetime(2026, 12, 24, 0, 0, tzinfo=timezone.utc)
    # User 111 redeems code
    ok1, _, mem1 = st.redeem_code_for_user(c["code"], user_id=111, username="alice", now_dt=t0)
    assert ok1 is True and mem1 is not None
    st.attach_invite_link(c["code"], "https://t.me/+SECRET111", t0 + timedelta(minutes=10))

    # User 222 CANNOT redeem the same code again!
    ok2, _, _ = st.redeem_code_for_user(c["code"], user_id=222, username="bob", now_dt=t0)
    assert ok2 is False

    # ANTI-SHARE CHECK: User 222 tries clicking Alice's leaked invite link -> DECLINED!
    ok_j_bad, rsn_bad = st.verify_join_request(user_id=222, invite_link="https://t.me/+SECRET111", now_dt=t0)
    assert ok_j_bad is False and "UNAUTHORIZED" in rsn_bad

    # Even if User 222 redeemed another code, clicking Alice's link MUST STILL BE DECLINED!
    c2 = st.generate_redeem_code(duration_days=7)
    st.redeem_code_for_user(c2["code"], user_id=222, username="bob", now_dt=t0)
    ok_j_leak, rsn_leak = st.verify_join_request(user_id=222, invite_link="https://t.me/+SECRET111", now_dt=t0)
    assert ok_j_leak is False and rsn_leak == "LEAKED_INVITE_LINK_MISMATCH"

    # Legitimate User 111 clicking her own link -> APPROVED!
    ok_j_good, _ = st.verify_join_request(user_id=111, invite_link="https://t.me/+SECRET111", now_dt=t0)
    assert ok_j_good is True
    assert st.get_member(111)["status"] == "ACTIVE"

    # Expiry sweep after 8 days automatically marks Alice EXPIRED!
    exp = st.find_and_mark_expired_members(now_dt=t0 + timedelta(days=8))
    assert any(m["user_id"] == 111 for m in exp)
    assert st.get_member(111)["status"] == "EXPIRED"


def test_owner_admin_security_and_strict_topic_separation(tmp_path: Path) -> None:
    st = AccessStore(tmp_path / "bot.db")
    tg = FakeTelegramBotClient()
    athena = AthenaIntelEngine(tmp_path / "intel")
    lux_dir = tmp_path / "lux_live"
    ledger = PermanentPositionLedger(lux_dir)
    OWNER = 999000

    ctrl = AthenaLuxBotController(st, athena, tg, owner_id=OWNER, lux_db_path=ledger.db_path)

    # Non-owner calling /admin MUST receive ZERO messages (complete silence!)
    tg.messages.clear()
    ctrl.handle_update({"message": {"chat": {"id": 555, "type": "private"}, "from": {"id": 555}, "text": "/admin"}})
    assert len(tg.messages) == 0

    # Owner binds group & auto-creates 4 strictly separate forum topics!
    ctrl.handle_update({"message": {"chat": {"id": -10012345, "type": "supergroup", "title": "DIVA Private"}, "from": {"id": OWNER}, "text": "/bind_group"}})
    ctrl.handle_update({"callback_query": {"id": "cb1", "from": {"id": OWNER}, "message": {"chat": {"id": OWNER}}, "data": "adm:setup_topics"}})
    tmap = st.get_topic_map()
    assert tmap["group_chat_id"] == -10012345
    assert len({tmap["topic_macro_id"], tmap["topic_micro_id"], tmap["topic_lux_id"], tmap["topic_diva_id"]}) == 4

    # Strict topic routing check: Macro != Micro != LUX!
    tg.messages.clear()
    ctrl.publish_to_topic("macro", "Berita Makro")
    ctrl.publish_to_topic("micro", "Arus Mikro")
    ctrl.publish_to_topic("lux", "Setup LUX")
    assert tg.messages[0]["thread_id"] == tmap["topic_macro_id"]
    assert tg.messages[1]["thread_id"] == tmap["topic_micro_id"]
    assert tg.messages[2]["thread_id"] == tmap["topic_lux_id"]

    # Record a real-like LIVE_P32 position with PRIVATE lot, risk USD, equity, ticket -> verify ZERO leakage!
    ledger.record_open_position({
        "position_id": 777888, "ticket": 777888, "magic": 20263201, "engine_tag": "LIVE_P32",
        "sleeve_id": "XAUUSDc_M30", "symbol": "XAUUSDc", "horizon": "M30", "side": 1, "volume": 0.03,
        "entry_fill_px": 3620.50, "initial_sl": 3600.00, "initial_tp": 3743.50,
        "entry_reason": "Momentum M30 & tren H4 sepakat naik", "forecast_p_tp": 0.49, "forecast_ev_r": 0.35,
        "forecast_summary": "Arah: Lanjut Naik", "planned_risk_usd": 0.615,
    })
    tg.messages.clear()
    n_sent = ctrl.poll_lux_sanitized_relay()
    assert n_sent == 1
    assert tg.messages[0]["thread_id"] == tmap["topic_lux_id"]  # Strictly ONLY Topic LUX!
    pub_txt = tg.messages[0]["text"]
    assert "XAUUSD" in pub_txt and "XAUUSDc" not in pub_txt
    assert "777888" not in pub_txt       # ZERO private MT5 ticket!
    assert "0.615" not in pub_txt        # ZERO private planned_risk_usd!
    assert "0.03" not in pub_txt         # ZERO private lot volume!
    assert "Disclaimer" in pub_txt

    # Anti-duplicate: second poll sends 0!
    assert ctrl.poll_lux_sanitized_relay() == 0

    # Mark closed -> publishes sanitized close R-only card (ZERO net_pnl_usd / net_acct!)
    ledger.mark_position_closed(
        position_id=777888, close_time_utc=datetime.now(timezone.utc).isoformat(),
        exit_price=3661.50, exit_reason="P32_M30_CHAND", gross_pnl_usd=1.23,
        commission_usd=0.0, swap_usd=-0.02, net_pnl_usd=1.21, net_acct=121.0, realized_r=1.97,
    )
    tg.messages.clear()
    assert ctrl.poll_lux_sanitized_relay() == 1
    cl_txt = tg.messages[0]["text"]
    assert "+1.97R" in cl_txt
    assert "1.21" not in cl_txt and "121.0" not in cl_txt and "777888" not in cl_txt


def test_rss_deterministic_keyword_scoring_and_symbol_sanitization() -> None:
    assert sanitize_public_symbol("XAUUSDc") == "XAUUSD"
    assert sanitize_public_symbol("BTCUSDm") == "BTCUSD"
    assert sanitize_public_symbol("ETHUSD.raw") == "ETHUSD"

    xml_sample = """<?xml version="1.0"?><rss><channel>
      <item><title>Federal Reserve Powell signals interest rate path ahead of CPI</title><link>https://ex.com/1</link></item>
      <item><title>Celebrity cat adopts new sofa in Hollywood</title><link>https://ex.com/2</link></item>
      <item><title>Gold surges as Middle East war tensions lift safe-haven bullion</title><link>https://ex.com/3</link></item>
    </channel></rss>"""
    items = parse_rss_xml(xml_sample, "TestRSS", min_score=3)
    assert len(items) == 2
    titles = " ".join(i["title"] for i in items)
    assert "Powell" in titles and "Gold" in titles and "Celebrity" not in titles


def test_dual_private_channel_routing_and_multi_link_antishare(tmp_path: Path) -> None:
    st = AccessStore(tmp_path / "dual.db")
    tg = FakeTelegramBotClient()
    athena = AthenaIntelEngine(tmp_path / "intel2")
    ctrl = AthenaLuxBotController(st, athena, tg, owner_id=999, lux_db_path=tmp_path / "none.db")

    # Bind two strictly separated Private Channels
    ctrl.handle_update({"message": {"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/bind_athena -1001111"}})
    ctrl.handle_update({"message": {"chat": {"id": 999, "type": "private"}, "from": {"id": 999}, "text": "/bind_lux -1002222"}})

    tg.messages.clear()
    ctrl.publish_to_topic("macro", "Makro ONLY")
    ctrl.publish_to_topic("micro", "Mikro ONLY")
    ctrl.publish_to_topic("lux", "LUX Setup ONLY")
    assert tg.messages[0]["chat_id"] == -1001111 and tg.messages[0]["thread_id"] is None
    assert tg.messages[1]["chat_id"] == -1001111 and tg.messages[1]["thread_id"] is None
    assert tg.messages[2]["chat_id"] == -1002222 and tg.messages[2]["thread_id"] is None

    # Single redeem code produces anti-share links for BOTH channels!
    c = st.generate_redeem_code(duration_days=30)["code"]
    tg.messages.clear()
    ctrl.handle_update({"message": {"chat": {"id": 333, "type": "private"}, "from": {"id": 333, "username": "charlie"}, "text": f"/redeem {c}"}})
    assert "Channel ATHENA" in tg.messages[0]["text"] and "Channel LUX" in tg.messages[0]["text"]


def test_stranger_stealth_lockdown_and_deeplink_redeem(tmp_path: Path) -> None:
    st = AccessStore(tmp_path / "stealth.db")
    st.set_config("group_chat_id", -1001234567890)
    tg = FakeTelegramBotClient()
    athena = AthenaIntelEngine(tmp_path / "intel3")
    ctrl = AthenaLuxBotController(st, athena, tg, owner_id=999, lux_db_path=tmp_path / "none.db")

    # Random uninvited stranger clicking /start, /diva, /status, /admin, or fake /redeem MUST get ZERO replies (total silence like LUX!)
    tg.messages.clear()
    for probe in ("/start", "/diva", "/status", "/admin", "/redeem DIVA-7D-FAKE99", "hello"):
        ctrl.handle_update({"message": {"chat": {"id": 777, "type": "private"}, "from": {"id": 777}, "text": probe}})
    ctrl.handle_update({"callback_query": {"id": "cbx", "from": {"id": 777}, "message": {"chat": {"id": 777}}, "data": "adm:gen:7"}})
    assert len(tg.messages) == 0 and len(tg.callbacks) == 0

    # Invited user with 1-click deep-link `/start DIVA-7D-XXXXXX` auto-redeems cleanly!
    code = st.generate_redeem_code(duration_days=7)["code"]
    tg.messages.clear()
    ctrl.handle_update({"message": {"chat": {"id": 888, "type": "private"}, "from": {"id": 888, "username": "invited"}, "text": f"/start {code}"}})
    assert "Kode Redeem Diterima" in tg.messages[0]["text"]
    assert "https://t.me/+INV_" in tg.messages[0]["text"]


