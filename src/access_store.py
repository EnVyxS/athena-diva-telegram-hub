r"""
ATHENA × LUX (DIVA Ecosystem) — Private Forum Gatekeeper, Redeem Code & Member Store
====================================================================================
100% Zero-LLM, SQLite WAL crash-safe persistence on Drive B:
  * Atomic single-use Redeem Codes (`DIVA-7D-XXXXXX`, `DIVA-30D-XXXXXX`, `DIVA-PERM-XXXXXX`)
  * Anti-Share Join-Request Verification: binds each invite link strictly to the exact
    `user_id` who redeemed the code (leaked links clicked by another user are DECLINED!)
  * Automatic Membership Expiration Tracking & Owner Revoke/Kick support
  * Topic Thread ID Registry (strictly separates ATHENA Makro, ATHENA Mikro, LUX Setup, DIVA Standby)
  * Anti-Duplicate Publication Ledger (news hashes, Tier-1 reminders, LUX open/close events)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import secrets
import sqlite3
import string
from pathlib import Path
from typing import Any


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: datetime | None = None) -> str:
    return (dt or utc_now()).isoformat()


class AccessStore:
    """SQLite WAL state store for private group gatekeeping, redeem codes, and anti-duplicate logs."""

    ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # Avoid ambiguous O/0/I/1

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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
                CREATE TABLE IF NOT EXISTS bot_config (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS redeem_codes (
                    code              TEXT PRIMARY KEY,
                    duration_days     INTEGER NOT NULL,
                    tier              TEXT NOT NULL DEFAULT 'STANDARD',
                    note              TEXT DEFAULT '',
                    created_utc       TEXT NOT NULL,
                    status            TEXT NOT NULL DEFAULT 'ACTIVE',
                    redeemed_by_uid   INTEGER DEFAULT NULL,
                    redeemed_username TEXT DEFAULT '',
                    redeemed_utc      TEXT DEFAULT '',
                    invite_link       TEXT DEFAULT '',
                    invite_exp_utc    TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS members (
                    user_id          INTEGER PRIMARY KEY,
                    username         TEXT DEFAULT '',
                    full_name        TEXT DEFAULT '',
                    tier             TEXT NOT NULL DEFAULT 'STANDARD',
                    status           TEXT NOT NULL DEFAULT 'PENDING_JOIN',
                    joined_utc       TEXT DEFAULT '',
                    expires_utc      TEXT DEFAULT '',
                    code_used        TEXT DEFAULT '',
                    diva_daily_quota INTEGER NOT NULL DEFAULT 15,
                    updated_utc      TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS published_items (
                    item_key      TEXT PRIMARY KEY,
                    category      TEXT NOT NULL,
                    published_utc TEXT NOT NULL
                );
                """
            )

    # ---------------- Config / Topic Routing ----------------
    def set_config(self, key: str, value: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO bot_config(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v;",
                (str(key), str(value)),
            )

    def get_config(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT v FROM bot_config WHERE k=?;", (str(key),)).fetchone()
            return str(row["v"]) if row else default

    def get_topic_map(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for k in (
            "group_chat_id", "topic_macro_id", "topic_micro_id", "topic_lux_id", "topic_diva_id",
            "athena_channel_id", "lux_channel_id",
        ):
            raw = self.get_config(k, "0").strip()
            try:
                out[k] = int(raw) if raw else 0
            except ValueError:
                out[k] = 0
        return out

    def get_managed_chat_ids(self) -> list[int]:
        """Return managed private chat ID(s): single Forum Group if bound, else configured Dual Channels."""
        tmap = self.get_topic_map()
        if int(tmap.get("group_chat_id", 0)) != 0:
            return [int(tmap["group_chat_id"])]
        cids: list[int] = []
        for k in ("athena_channel_id", "lux_channel_id"):
            cid = int(tmap.get(k, 0))
            if cid != 0 and cid not in cids:
                cids.append(cid)
        return cids

    # ---------------- Redeem Code Management (Owner Only) ----------------
    def generate_redeem_code(
        self,
        duration_days: int = 30,
        tier: str = "STANDARD",
        note: str = "",
    ) -> dict[str, Any]:
        dur = max(0, int(duration_days))
        tag = "PERM" if dur == 0 else f"{dur}D"
        with self._connect() as conn:
            for _ in range(20):
                rand = "".join(secrets.choice(self.ALPHABET) for _ in range(6))
                code = f"DIVA-{tag}-{rand}"
                exists = conn.execute("SELECT 1 FROM redeem_codes WHERE code=?;", (code,)).fetchone()
                if not exists:
                    now_s = utc_iso()
                    conn.execute(
                        "INSERT INTO redeem_codes(code, duration_days, tier, note, created_utc, status) VALUES (?, ?, ?, ?, ?, 'ACTIVE');",
                        (code, dur, str(tier).upper(), str(note)[:120], now_s),
                    )
                    return {"code": code, "duration_days": dur, "tier": str(tier).upper(), "note": note, "created_utc": now_s, "status": "ACTIVE"}
        raise RuntimeError("Failed to generate unique redeem code")

    def list_active_codes(self, limit: int = 25) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM redeem_codes WHERE status='ACTIVE' ORDER BY created_utc DESC LIMIT ?;",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def revoke_code(self, code: str) -> bool:
        c = str(code or "").strip().upper()
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE redeem_codes SET status='REVOKED' WHERE code=? AND status='ACTIVE';",
                (c,),
            )
            return cur.rowcount > 0

    # ---------------- Atomic Member Redemption & Anti-Share Join Gate ----------------
    def redeem_code_for_user(
        self,
        code: str,
        user_id: int,
        username: str = "",
        full_name: str = "",
        now_dt: datetime | None = None,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Atomically redeem an ACTIVE code and bind it exclusively to `user_id`."""
        c = str(code or "").strip().upper()
        now = now_dt or utc_now()
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM redeem_codes WHERE code=?;", (c,)).fetchone()
            if row is None:
                return False, "Kode redeem tidak ditemukan. Pastikan penulisan sudah benar.", None
            if row["status"] != "ACTIVE":
                return False, f"Kode <code>{c}</code> sudah tidak berlaku (status: {row['status']}).", None

            dur = int(row["duration_days"])
            tier = str(row["tier"])
            exp_iso = "" if dur == 0 else utc_iso(now + timedelta(days=dur))
            quota = 50 if tier == "VIP" else 15

            # Atomic compare-and-swap on status='ACTIVE' prevents race-condition double redeem!
            cur = conn.execute(
                """
                UPDATE redeem_codes
                SET status='REDEEMED', redeemed_by_uid=?, redeemed_username=?, redeemed_utc=?
                WHERE code=? AND status='ACTIVE';
                """,
                (int(user_id), str(username or ""), utc_iso(now), c),
            )
            if cur.rowcount != 1:
                return False, f"Kode <code>{c}</code> baru saja dipakai orang lain.", None

            conn.execute(
                """
                INSERT INTO members(user_id, username, full_name, tier, status, expires_utc, code_used, diva_daily_quota, updated_utc)
                VALUES (?, ?, ?, ?, 'PENDING_JOIN', ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username=excluded.username,
                    full_name=excluded.full_name,
                    tier=excluded.tier,
                    status='PENDING_JOIN',
                    expires_utc=excluded.expires_utc,
                    code_used=excluded.code_used,
                    diva_daily_quota=excluded.diva_daily_quota,
                    updated_utc=excluded.updated_utc;
                """,
                (int(user_id), str(username or ""), str(full_name or ""), tier, exp_iso, c, quota, utc_iso(now)),
            )
            mem = dict(conn.execute("SELECT * FROM members WHERE user_id=?;", (int(user_id),)).fetchone())
            return True, "Kode valid! Akses Anda sudah disetujui dan dikunci khusus ke akun Telegram Anda.", mem

    def attach_invite_link(self, code: str, invite_link: str, expires_dt: datetime) -> None:
        c = str(code).strip().upper()
        with self._connect() as conn:
            row = conn.execute("SELECT invite_link FROM redeem_codes WHERE code=?;", (c,)).fetchone()
            prev = str(row["invite_link"] or "") if row else ""
            links = [x for x in prev.split("|") if x]
            if invite_link and invite_link not in links:
                links.append(str(invite_link))
            conn.execute(
                "UPDATE redeem_codes SET invite_link=?, invite_exp_utc=? WHERE code=?;",
                ("|".join(links), utc_iso(expires_dt), c),
            )

    def verify_join_request(
        self,
        user_id: int,
        invite_link: str = "",
        owner_id: int = 0,
        now_dt: datetime | None = None,
    ) -> tuple[bool, str]:
        """
        Anti-Share Gatekeeper called on Telegram `chat_join_request`:
        Approves ONLY if `user_id` is the Owner OR an authorized non-expired member
        whose redeemed record matches! Leaked links clicked by strangers are DECLINED.
        """
        if owner_id and int(user_id) == int(owner_id):
            return True, "OWNER_APPROVED"
        now = now_dt or utc_now()
        with self._connect() as conn:
            mem = conn.execute("SELECT * FROM members WHERE user_id=?;", (int(user_id),)).fetchone()
            if mem is None:
                return False, "UNAUTHORIZED_USER_NO_REDEEM"
            if mem["status"] not in ("PENDING_JOIN", "ACTIVE"):
                return False, f"MEMBER_STATUS_{mem['status']}"
            if mem["expires_utc"]:
                try:
                    if datetime.fromisoformat(mem["expires_utc"]) <= now:
                        conn.execute("UPDATE members SET status='EXPIRED', updated_utc=? WHERE user_id=?;", (utc_iso(now), int(user_id)))
                        return False, "MEMBERSHIP_EXPIRED"
                except ValueError:
                    pass
            # If invite_link is provided, verify it wasn't issued to a DIFFERENT user!
            if invite_link:
                rows_rc = conn.execute(
                    "SELECT redeemed_by_uid, invite_link FROM redeem_codes WHERE invite_link LIKE ?;",
                    (f"%{invite_link}%",),
                ).fetchall()
                for rc in rows_rc:
                    issued_links = [x for x in str(rc["invite_link"] or "").split("|") if x]
                    if invite_link in issued_links and int(rc["redeemed_by_uid"] or 0) != int(user_id):
                        return False, "LEAKED_INVITE_LINK_MISMATCH"
            conn.execute(
                "UPDATE members SET status='ACTIVE', joined_utc=COALESCE(NULLIF(joined_utc,''), ?), updated_utc=? WHERE user_id=?;",
                (utc_iso(now), utc_iso(now), int(user_id)),
            )
            return True, "AUTHORIZED_MEMBER_APPROVED"

    def get_member(self, user_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM members WHERE user_id=?;", (int(user_id),)).fetchone()
            return dict(row) if row else None

    def list_members(self, only_active: bool = True, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if only_active:
                rows = conn.execute(
                    "SELECT * FROM members WHERE status IN ('ACTIVE','PENDING_JOIN') ORDER BY updated_utc DESC LIMIT ?;",
                    (int(limit),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM members ORDER BY updated_utc DESC LIMIT ?;",
                    (int(limit),),
                ).fetchall()
            return [dict(r) for r in rows]

    def revoke_member(self, user_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE members SET status='REVOKED', updated_utc=? WHERE user_id=?;",
                (utc_iso(), int(user_id)),
            )
            return cur.rowcount > 0

    def find_and_mark_expired_members(self, now_dt: datetime | None = None) -> list[dict[str, Any]]:
        now = now_dt or utc_now()
        expired: list[dict[str, Any]] = []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM members WHERE status IN ('ACTIVE','PENDING_JOIN') AND expires_utc != '';"
            ).fetchall()
            for r in rows:
                try:
                    if datetime.fromisoformat(r["expires_utc"]) <= now:
                        conn.execute(
                            "UPDATE members SET status='EXPIRED', updated_utc=? WHERE user_id=?;",
                            (utc_iso(now), int(r["user_id"])),
                        )
                        expired.append(dict(r))
                except ValueError:
                    continue
        return expired

    # ---------------- Anti-Duplicate Publication Ledger ----------------
    def is_published(self, item_key: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT 1 FROM published_items WHERE item_key=?;", (str(item_key),)).fetchone()
            return row is not None

    def mark_published(self, item_key: str, category: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO published_items(item_key, category, published_utc) VALUES (?, ?, ?);",
                (str(item_key), str(category), utc_iso()),
            )
