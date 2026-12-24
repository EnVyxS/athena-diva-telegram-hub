r"""
Verification Tests for DIVA Priority Ticket Queue, Owner Preemption,
Per-User Session Isolation, Locked-Topic Auto-Delete (Even Owner!), & Topic #6 Privacy Shield
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(r".")
sys.path.insert(0, str(ROOT / "tools" / "athena_diva_bot"))

from access_store import AccessStore
from athena_intel_engine import AthenaIntelEngine
from athena_lux_telegram_bot import AthenaLuxBotController
from diva_ai_engine import CloudLLMRouter, DivaPriorityQueueManager, DivaSessionStore, DivaTicket
from lux_sanitized_publisher import build_lux_analyst_context_readonly


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.deleted: list[tuple[int, int]] = []
        self.bulk_deleted: list[tuple[int, list[int]]] = []
        self.reopened: list[int] = []
        self.closed: list[int] = []
        self.downloads: list[str] = []
        self._next_mid = 1000

    def send_message(self, chat_id: int, html_text: str, message_thread_id: int | None = None, reply_markup: Any = None, protect_content: bool = False) -> dict[str, Any]:
        self._next_mid += 1
        self.sent.append({"chat_id": chat_id, "thread_id": message_thread_id, "text": html_text, "protect": protect_content, "mid": self._next_mid})
        return {"ok": True, "result": {"message_id": self._next_mid}}

    def answer_callback(self, cb_id: str, text: str = "") -> dict[str, Any]:
        return {"ok": True}

    def delete_message(self, chat_id: int, message_id: int) -> dict[str, Any]:
        self.deleted.append((chat_id, message_id))
        return {"ok": True}

    def delete_messages_bulk(self, chat_id: int, message_ids: list[int]) -> int:
        uniq = sorted({int(m) for m in message_ids if int(m) > 0})
        self.bulk_deleted.append((chat_id, uniq))
        return len(uniq)

    def reopen_forum_topic(self, chat_id: int, tid: int) -> dict[str, Any]:
        self.reopened.append(tid)
        return {"ok": True}

    def close_forum_topic(self, chat_id: int, tid: int) -> dict[str, Any]:
        self.closed.append(tid)
        return {"ok": True}

    def download_file_bytes(self, file_id: str, max_bytes: int = 3_000_000) -> tuple[bytes | None, str]:
        self.downloads.append(file_id)
        return b"\x89PNG\r\n\x1a\nFAKECHART", "image/png"


class FakeLLM(CloudLLMRouter):
    def __init__(self) -> None:
        super().__init__({})
        self.seen_calls: list[tuple[int, str, list[dict[str, str]], bool]] = []

    def generate_reply(
        self,
        history: list[dict[str, str]],
        user_prompt: str,
        athena_context: str = "",
        image_b64: str | None = None,
        image_mime: str = "image/jpeg",
        force_deep: bool = False,
    ) -> tuple[bool, str, str]:
        self.seen_calls.append((len(history), user_prompt, list(history), bool(image_b64)))
        return True, f"Echo:{user_prompt}", "NVIDIA_NIM(Nemotron)"


def test_owner_priority_preemption_and_per_user_session_isolation(tmp_path: Path) -> None:
    sess = DivaSessionStore(tmp_path / "diva.db")
    llm = FakeLLM()
    order: list[tuple[int, str]] = []
    pq = DivaPriorityQueueManager(
        sessions=sess, llm_router=llm,
        on_reply=lambda tk, rep, prov: order.append((tk.user_id, tk.prompt)),
    )

    # 3 regular members queue tickets FIRST (#1, #2, #3), then OWNER submits ticket #4 LAST!
    ok1, ack1, _ = pq.submit_ticket(101, 101, "Pertanyaan Member A", tier="STANDARD", is_owner=False)
    ok2, ack2, _ = pq.submit_ticket(102, 102, "Pertanyaan Member B", tier="STANDARD", is_owner=False)
    ok3, ack3, _ = pq.submit_ticket(103, 103, "Pertanyaan VIP C", tier="VIP", is_owner=False)
    ok_own, ack_own, _ = pq.submit_ticket(999, 999, "Perintah Owner Urgent", tier="VIP", is_owner=True)
    assert all((ok1, ok2, ok3, ok_own))
    assert "menyela" in ack_own

    # Member 101 CANNOT spam a second ticket while ticket #1 is still pending!
    ok_dup, _, _ = pq.submit_ticket(101, 101, "Spam kedua", tier="STANDARD", is_owner=False)
    assert ok_dup is False

    # Process all 4 tickets -> STRICT ORDER MUST BE: Owner (0) -> VIP (5) -> Member A (10,#1) -> Member B (10,#2)!
    for _ in range(4):
        pq.process_one_now(timeout=0.1)
    assert [u for u, _ in order] == [999, 103, 101, 102]

    # STRICT PER-USER SESSION ISOLATION CHECK:
    h_101 = sess.get_history(101)
    h_102 = sess.get_history(102)
    assert len(h_101) == 2 and "Member A" in h_101[0]["content"]
    assert all("Member B" not in m["content"] and "Owner" not in m["content"] for m in h_101)
    assert len(h_102) == 2 and "Member B" in h_102[0]["content"]
    assert all("Member A" not in m["content"] for m in h_102)


def test_locked_topics_auto_delete_even_owner_and_topic6_privacy_shield(tmp_path: Path) -> None:
    st = AccessStore(tmp_path / "acc.db")
    st.set_config("group_chat_id", -1001234567890)
    st.set_config("topic_macro_id", 3)
    st.set_config("topic_micro_id", 4)
    st.set_config("topic_lux_id", 5)
    st.set_config("topic_diva_id", 6)

    # Register active member 201
    c = st.generate_redeem_code(duration_days=30)["code"]
    st.redeem_code_for_user(c, 201, "alice")
    st.verify_join_request(201)

    tg = FakeBot()
    sess = DivaSessionStore(tmp_path / "sess.db")
    llm = FakeLLM()
    pq = DivaPriorityQueueManager(sess, llm, on_reply=lambda tk, rep, prov: tg.send_message(tk.chat_id, rep))
    ctrl = AthenaLuxBotController(
        st, AthenaIntelEngine(tmp_path / "in"), tg, owner_id=999,
        lux_db_path=tmp_path / "no.db", diva_queue=pq, authorized_bot_ids={111222333, 888888},
    )

    # 1) EVEN OWNER sending chat into Locked Topic #3 (Makro), #4 (Mikro), #5 (LUX) -> IMMEDIATELY DELETED!
    for mid, tid in [(10, 3), (11, 4), (12, 5)]:
        ctrl.handle_update({"message": {"chat": {"id": -1001234567890, "type": "supergroup"}, "message_thread_id": tid, "message_id": mid, "from": {"id": 999}, "text": "test owner"}})
    assert tg.deleted == [(-1001234567890, 10), (-1001234567890, 11), (-1001234567890, 12)]

    # 2) Authorized ATHENA/LUX bot message in Topic #5 -> NOT deleted!
    tg.deleted.clear()
    ctrl.handle_update({"message": {"chat": {"id": -1001234567890, "type": "supergroup"}, "message_thread_id": 5, "message_id": 13, "from": {"id": 111222333}, "text": "Setup LUX"}})
    assert tg.deleted == []

    # 3) Owner/Member chatting in General (no thread_id / thread_id=1) -> NOT deleted!
    ctrl.handle_update({"message": {"chat": {"id": -1001234567890, "type": "supergroup"}, "message_id": 14, "from": {"id": 999}, "text": "Halo di General"}})
    assert tg.deleted == []

    # 4) Active member 201 typing question in Topic #6 (DIVA AI Chat) -> DELETED from group for privacy & queued to Private DM!
    tg.deleted.clear(); tg.sent.clear()
    ctrl.handle_update({"message": {"chat": {"id": -1001234567890, "type": "supergroup"}, "message_thread_id": 6, "message_id": 15, "from": {"id": 201}, "text": "Analisa emas malam ini?"}})
    assert tg.deleted == [(-1001234567890, 15)]
    assert len(tg.sent) == 1 and tg.sent[0]["chat_id"] == 201 and "Tiket DIVA #1" in tg.sent[0]["text"]


def test_24h_member_auto_purge_preserves_owner_forever(tmp_path: Path) -> None:
    sess = DivaSessionStore(tmp_path / "diva_purge.db")
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
    old_72h = (now - timedelta(hours=72)).isoformat()
    old_25h = (now - timedelta(hours=25)).isoformat()
    fresh_2h = (now - timedelta(hours=2)).isoformat()

    # Owner message 72 hours old MUST NEVER be deleted!
    sess.append_turn(999, "user", "Catatan riset permanen owner", is_owner=True, ts_utc=old_72h)
    sess.append_turn(999, "assistant", "Siap owner", is_owner=True, ts_utc=old_72h)
    # Member 201 message 25 hours old MUST be purged!
    sess.append_turn(201, "user", "Chat lama member >24j", is_owner=False, ts_utc=old_25h)
    # Member 202 message 2 hours old MUST stay until 24h!
    sess.append_turn(202, "user", "Chat baru member 2j", is_owner=False, ts_utc=fresh_2h)

    res = sess.purge_expired_member_sessions(owner_id=999, max_age_hours=24.0, now_dt=now)
    assert res["deleted_messages"] == 1
    assert len(sess.get_history(999)) == 2  # Owner 100% preserved!
    assert len(sess.get_history(201)) == 0  # Member >24h purged!
    assert len(sess.get_history(202)) == 1  # Member <24h kept!


def test_smart_hybrid_routing_and_multimodal_chart_vision_zero_disk(tmp_path: Path) -> None:
    # 1) Verify Smart Hybrid route classification
    assert CloudLLMRouter.classify_query_route("Apa fungsi Efficiency Ratio di LUX?", has_image=False) == "FAST_STD"
    assert CloudLLMRouter.classify_query_route("Berita terbaru CPI hari ini gimana?", has_image=False) == "LIVE_WEB"
    assert CloudLLMRouter.classify_query_route("/deep Bandingkan korelasi XAUUSD dan BTCUSD serta skenario risiko makro", has_image=False) == "HEAVY_DEEP"
    assert CloudLLMRouter.classify_query_route("Cek chart gold ini", has_image=True) == "VISION_STD"
    assert CloudLLMRouter.classify_query_route("/deep Analisa mendalam chart gold ini", has_image=True) == "VISION_DEEP"

    # 2) Verify actual provider call order: HEAVY_DEEP -> Nemotron first -> Gemini fallback!
    called: list[str] = []

    class SpyRouter(CloudLLMRouter):
        def fetch_live_web_news(self, prompt: str, max_items: int = 5) -> str:
            return ""

        def _call_openai_compat(self, url, api_key, model, messages, extra_headers=None, timeout_sec=45.0):
            called.append(f"OR:{model}")
            return False, "HTTP 429"

        def _call_gemini(self, sys_full, history, user_prompt, image_b64=None, image_mime="image/jpeg", use_search=False, model_override=None):
            called.append(f"GEMINI:{model_override}")
            return True, "Analisis valid dari Gemini"

    r = SpyRouter({"GEMINI_API_KEY": "g_fake", "OPENROUTER_API_KEY": "or_fake"})
    ok, txt, prov = r.generate_reply([], "Jelaskan analisa mendalam skenario korelasi gold dan btc")
    assert ok and "Gemini" in prov
    assert called[0].startswith("OR:nvidia/nemotron-3.5-super-vl") and called[-1].startswith("GEMINI:")

    # 3) Verify Chart Photo DM flow: Active Member works (RAM-only, never stored as base64 in SQLite), Stranger = SILENT!
    st = AccessStore(tmp_path / "acc2.db")
    st.set_config("group_chat_id", -1001234567890)
    st.set_config("topic_macro_id", 3)
    c = st.generate_redeem_code(duration_days=7)["code"]
    st.redeem_code_for_user(c, 201, "bob")
    st.verify_join_request(201)

    tg = FakeBot()
    sess = DivaSessionStore(tmp_path / "s2.db")
    llm = FakeLLM()
    pq = DivaPriorityQueueManager(sess, llm, on_reply=lambda tk, rep, prov: tg.send_message(tk.chat_id, rep))
    ctrl = AthenaLuxBotController(st, AthenaIntelEngine(tmp_path / "in2"), tg, owner_id=999, lux_db_path=tmp_path / "no.db", diva_queue=pq, authorized_bot_ids={111222333})

    # Stranger sends photo -> ZERO downloads & ZERO replies!
    ctrl.handle_update({"message": {"chat": {"id": 777, "type": "private"}, "from": {"id": 777}, "photo": [{"file_id": "STRANGER_IMG"}], "caption": "analisa gold"}})
    assert tg.downloads == [] and tg.sent == []

    # Owner sends photo in locked topic #3 -> AUTO-DELETED!
    ctrl.handle_update({"message": {"chat": {"id": -1001234567890, "type": "supergroup"}, "message_thread_id": 3, "message_id": 55, "from": {"id": 999}, "photo": [{"file_id": "OWN_LOCK"}]}})
    assert tg.deleted == [(-1001234567890, 55)]

    # Active member 201 sends Gold chart photo in Private DM -> downloaded in RAM, analyzed with Vision, base64 wiped from RAM & SQLite!
    ctrl.handle_update({"message": {"chat": {"id": 201, "type": "private"}, "from": {"id": 201}, "photo": [{"file_id": "GOLD_CHART_1", "file_size": 120000}], "caption": "analisa chart gold m5 ini"}})
    assert tg.downloads == ["GOLD_CHART_1"]
    tk = pq.process_one_now(timeout=0.1)
    assert tk is not None and tk.image_b64 is None  # RAM freed!
    assert llm.seen_calls[-1][3] is True  # Vision received image!
    hist_201 = sess.get_history(201)
    assert "[Mengirim gambar chart]" in hist_201[0]["content"]
    assert "FAKECHART" not in hist_201[0]["content"]  # Never dumped raw image bytes to DB!


def test_lux_analyst_context_sanitizes_private_equity(tmp_path: Path) -> None:
    hb = tmp_path / "hb.json"
    hb.write_text(json.dumps({"pid": 2252, "equity_usd": 7.415, "open_live": 0, "binance_ok": True, "cb_ok": True, "news_ok": True, "liq_ws": "STREAMING"}), encoding="utf-8")
    ctx = build_lux_analyst_context_readonly(db_path=tmp_path / "missing.db", heartbeat_path=hb)
    assert "METODOLOGI LUX P32_C5" in ctx and "Binance=OK" in ctx
    assert "7.415" not in ctx and "2252" not in ctx


def test_gemini_thought_parts_stripped_cleanly(monkeypatch) -> None:
    r = CloudLLMRouter({"GEMINI_API_KEY": "fake_key"})

    class _FakeResp:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "candidates": [{
                    "content": {
                        "parts": [
                            {"thought": True, "text": "internal chain of thought should never leak"},
                            {"text": "thought\nHarga XAUUSD real-time adalah $3,628.03."},
                        ]
                    }
                }]
            }

    monkeypatch.setattr(r.session, "post", lambda *a, **kw: _FakeResp())
    ok, txt = r._call_gemini("sys", [], "harga gold?")
    assert ok is True
    assert "internal chain" not in txt
    assert not txt.lower().startswith("thought")
    assert "3,628.03" in txt


def test_owner_reset_bulk_clear_chat_vip_broadcast_and_h3_reminders(tmp_path: Path) -> None:
    st = AccessStore(tmp_path / "comm.db")
    st.set_config("group_chat_id", -1001234567890)
    st.set_config("topic_macro_id", 3)
    st.set_config("topic_micro_id", 4)
    st.set_config("topic_lux_id", 5)

    # Register an active VIP member expiring in 48 hours (triggers H-3 reminder!)
    now = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
    c_vip = st.generate_redeem_code(duration_days=2, tier="VIP")["code"]
    ok_r, _, mem = st.redeem_code_for_user(c_vip, 301, "vip_user", now_dt=now)
    assert ok_r and mem is not None and mem["diva_daily_quota"] == 50
    st.verify_join_request(301, now_dt=now)

    tg = FakeBot()
    sess = DivaSessionStore(tmp_path / "sess_comm.db")
    llm = FakeLLM()
    ctrl_box: list[AthenaLuxBotController] = []
    pq = DivaPriorityQueueManager(
        sess, llm,
        on_reply=lambda tk, rep, prov: ctrl_box[0].send_diva_ticket_reply(tk, rep, prov),
    )
    ctrl = AthenaLuxBotController(st, AthenaIntelEngine(tmp_path / "in_comm"), tg, owner_id=999, lux_db_path=tmp_path / "no.db", diva_queue=pq, authorized_bot_ids={111222333})
    ctrl_box.append(ctrl)

    # 1) Owner sends 2 DM questions -> processed -> waiting ack bubbles deleted & reply bubbles tracked!
    ctrl.handle_update({"message": {"chat": {"id": 999, "type": "private"}, "message_id": 501, "from": {"id": 999}, "text": "Analisa emas"}})
    pq.process_one_now(timeout=0.1)
    ctrl.handle_update({"message": {"chat": {"id": 999, "type": "private"}, "message_id": 502, "from": {"id": 999}, "text": "Analisa btc"}})
    pq.process_one_now(timeout=0.1)
    assert len(sess.get_history(999)) == 4
    assert len(tg.deleted) == 2  # Both temporary ack bubbles auto-deleted!

    # 2) Owner runs /clear_chat -> wipes Owner's SQLite memory AND bulk-deletes all tracked DM bubbles in 1 call!
    ctrl.handle_update({"message": {"chat": {"id": 999, "type": "private"}, "message_id": 503, "from": {"id": 999}, "text": "/clear_chat"}})
    assert len(sess.get_history(999)) == 0  # Owner CAN explicitly reset their own session anytime!
    assert len(tg.bulk_deleted) == 1
    assert 501 in tg.bulk_deleted[0][1] and 502 in tg.bulk_deleted[0][1] and 503 in tg.bulk_deleted[0][1]

    # 3) Stranger calling /menu, /clear_chat, diva:ask:gold, or /broadcast -> 100% SILENT!
    tg.sent.clear()
    for txt in ("/menu", "/clear_chat", "/broadcast halo"):
        ctrl.handle_update({"message": {"chat": {"id": 888, "type": "private"}, "message_id": 600, "from": {"id": 888}, "text": txt}})
    ctrl.handle_update({"callback_query": {"id": "cb1", "from": {"id": 888}, "data": "diva:ask:gold", "message": {"chat": {"id": 888}, "message_id": 601}}})
    assert tg.sent == []

    # 4) Owner clicks adm:gen_vip:30 -> creates VIP code!
    ctrl.handle_update({"callback_query": {"id": "cb2", "from": {"id": 999}, "data": "adm:gen_vip:30", "message": {"chat": {"id": 999}, "message_id": 602}}})
    assert any("VIP • 30 Hari" in m["text"] for m in tg.sent)

    # 5) Owner runs /broadcast -> delivers to Group General AND Active Member 301!
    tg.sent.clear()
    ctrl.handle_update({"message": {"chat": {"id": 999, "type": "private"}, "message_id": 603, "from": {"id": 999}, "text": "/broadcast Libur Natal market tutup."}})
    cids = [m["chat_id"] for m in tg.sent]
    assert -1001234567890 in cids and 301 in cids

    # 6) H-3 Expiry Reminder fires ONCE (48h before expiry) and does NOT duplicate on second sweep!
    tg.sent.clear()
    ctrl.sweep_expired_members(now_dt=now)
    assert any(m["chat_id"] == 301 and "3 hari lagi" in m["text"] for m in tg.sent)
    tg.sent.clear()
    ctrl.sweep_expired_members(now_dt=now + timedelta(minutes=15))
    assert not any(m["chat_id"] == 301 for m in tg.sent)

    # 7) Owner adm:purge_members wipes member 301 history while keeping Owner's permanent history intact!
    sess.append_turn(999, "user", "Owner note", is_owner=True)
    sess.append_turn(301, "user", "Member note", is_owner=False)
    ctrl.handle_update({"callback_query": {"id": "cb3", "from": {"id": 999}, "data": "adm:purge_members", "message": {"chat": {"id": 999}, "message_id": 604}}})
    assert len(sess.get_history(301)) == 0
    assert len(sess.get_history(999)) == 1

    # 8) Persistent schedule slot prevents duplicate weekly scorecard publish!
    assert "Terkirim" in ctrl.run_weekly_lux_scorecard(slot_key="sched_weekly_lux_2026_W52")
    assert "skip duplikat" in ctrl.run_weekly_lux_scorecard(slot_key="sched_weekly_lux_2026_W52")
