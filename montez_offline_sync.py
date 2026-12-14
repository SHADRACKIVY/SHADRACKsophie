"""Local MONTEZ branch outbox.

This module records committed branch-local row changes in SQLite in the same
transaction as the business write. It deliberately does not transmit data:
cloud authentication, row-ID reconciliation, replay, and conflict handling
must be completed before automatic upload is enabled.
"""
from __future__ import annotations

import re
import sqlite3
import uuid
from typing import Any, Iterable

PROTOCOL_VERSION = 1

# Only branch operational records are captured. Master data, credentials,
# settings, cross-branch transfers, and M-Pesa provider callbacks are excluded.
SYNC_TABLES = (
    "customers",
    "sales",
    "sale_lines",
    "sale_payments",
    "credit_accounts",
    "credit_payments",
    "purchases",
    "purchase_lines",
    "expenses",
    "stock_movements",
    "branch_stock",
)

def _ident(value: str) -> str:
    """Quote a SQLite identifier after restricting it to trusted schema names."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError("Unsafe SQLite identifier.")
    return '"' + value.replace('"', '""') + '"'


def initialize(db: Any, branch_code: str) -> dict[str, Any]:
    """Create a stable local device identity, durable outbox, and row triggers."""
    if getattr(db, "is_postgres", True):
        raise RuntimeError("MONTEZ offline sync capture must use the local SQLite database.")
    code = str(branch_code or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,19}", code):
        raise ValueError("A valid MONTEZ branch code is required for offline sync.")

    conn = db.c()
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS montez_sync_device (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                branch_code TEXT NOT NULL,
                device_id TEXT NOT NULL UNIQUE,
                protocol_version INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS montez_sync_state (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                capture_enabled INTEGER NOT NULL DEFAULT 1,
                last_ack_local_seq INTEGER NOT NULL DEFAULT 0,
                last_sync_at TEXT,
                last_sync_error TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS montez_sync_outbox (
                local_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                branch_code TEXT NOT NULL,
                table_name TEXT NOT NULL,
                row_key TEXT NOT NULL,
                operation TEXT NOT NULL CHECK(operation IN ('UPSERT','DELETE')),
                payload TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                acknowledged_at TEXT,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT
            )
        """)
        row = conn.execute(
            "SELECT branch_code, device_id, protocol_version FROM montez_sync_device WHERE singleton=1"
        ).fetchone()
        if row:
            if str(row["branch_code"]).upper() != code:
                raise ValueError(
                    "This local database is already assigned to branch "
                    f"{row['branch_code']}; refusing to reuse it for {code}."
                )
            device_id = str(row["device_id"])
        else:
            device_id = uuid.uuid4().hex
            conn.execute(
                """INSERT INTO montez_sync_device
                   (singleton,branch_code,device_id,protocol_version,created_at)
                   VALUES(1,?,?,?,CURRENT_TIMESTAMP)""",
                (code, device_id, PROTOCOL_VERSION),
            )
        conn.execute(
            "INSERT OR IGNORE INTO montez_sync_state(singleton,capture_enabled) VALUES(1,1)"
        )

        installed = []
        for table in SYNC_TABLES:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            if not exists:
                continue
            info = conn.execute(f"PRAGMA table_info({_ident(table)})").fetchall()
            columns = [str(col["name"]) for col in info]
            primary_keys = [
                str(col["name"])
                for col in sorted(info, key=lambda col: int(col["pk"] or 0))
                if int(col["pk"] or 0) > 0
            ]
            if not columns or not primary_keys:
                continue

            payload_fields = ", ".join(
                "'" + name.replace("'", "''") + "', " + f"NEW.{_ident(name)}"
                for name in columns
            )
            old_payload_fields = ", ".join(
                "'" + name.replace("'", "''") + "', " + f"OLD.{_ident(name)}"
                for name in columns
            )
            key_expr_new = " || ':' || ".join(
                f"COALESCE(CAST(NEW.{_ident(name)} AS TEXT),'')" for name in primary_keys
            )
            key_expr_old = " || ':' || ".join(
                f"COALESCE(CAST(OLD.{_ident(name)} AS TEXT),'')" for name in primary_keys
            )
            qtable = _ident(table)
            for action, verb, payload, key_expr in (
                ("insert", "INSERT", f"json_object({payload_fields})", key_expr_new),
                ("update", "UPDATE", f"json_object({payload_fields})", key_expr_new),
                ("delete", "DELETE", f"json_object({old_payload_fields})", key_expr_old),
            ):
                trigger = _ident(f"montez_sync_{table}_{action}")
                conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                operation = "DELETE" if verb == "DELETE" else "UPSERT"
                source = "OLD" if verb == "DELETE" else "NEW"
                conn.execute(f"""
                    CREATE TRIGGER {trigger}
                    AFTER {verb} ON {qtable}
                    WHEN COALESCE(
                        (SELECT capture_enabled FROM montez_sync_state WHERE singleton=1), 0
                    ) = 1
                    BEGIN
                        INSERT INTO montez_sync_outbox
                            (event_id,branch_code,table_name,row_key,operation,payload)
                        VALUES (
                            lower(hex(randomblob(16))),
                            (SELECT branch_code FROM montez_sync_device WHERE singleton=1),
                            '{table}',
                            {key_expr},
                            '{operation}',
                            {payload}
                        );
                    END
                """)
            installed.append(table)
        conn.commit()
        return {
            "branch_code": code,
            "device_id": device_id,
            "protocol_version": PROTOCOL_VERSION,
            "captured_tables": installed,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_capture_enabled(db: Any, enabled: bool) -> None:
    """Pause capture during a controlled local bootstrap/import operation."""
    conn = db.c()
    try:
        conn.execute(
            "UPDATE montez_sync_state SET capture_enabled=? WHERE singleton=1",
            (1 if enabled else 0,),
        )
        conn.commit()
    finally:
        conn.close()


def pending_events(db: Any, limit: int = 200) -> list[dict[str, Any]]:
    """Read a stable, ordered batch for a future authenticated sync transport."""
    bounded = max(1, min(int(limit), 1000))
    conn = db.c()
    try:
        rows = conn.execute(
            """SELECT local_seq,event_id,branch_code,table_name,row_key,
                      operation,payload,created_at
               FROM montez_sync_outbox
               WHERE acknowledged_at IS NULL
               ORDER BY local_seq LIMIT ?""",
            (bounded,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def mark_events_acknowledged(db: Any, event_ids: Iterable[str]) -> int:
    """Acknowledge only explicit event IDs returned by a future cloud receipt."""
    ids = list(dict.fromkeys(str(value) for value in event_ids if value))
    if not ids:
        return 0
    if len(ids) > 1000:
        raise ValueError("A maximum of 1000 events can be acknowledged at once.")
    placeholders = ",".join("?" for _ in ids)
    conn = db.c()
    try:
        cursor = conn.execute(
            f"""UPDATE montez_sync_outbox
                SET acknowledged_at=CURRENT_TIMESTAMP,last_error=NULL
                WHERE acknowledged_at IS NULL AND event_id IN ({placeholders})""",
            ids,
        )
        conn.commit()
        return int(cursor.rowcount or 0)
    finally:
        conn.close()
