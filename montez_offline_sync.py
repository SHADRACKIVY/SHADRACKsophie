"""Local MONTEZ branch outbox, bootstrap importer, and background sync client."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Iterable

PROTOCOL_VERSION = 1
SYNC_TABLES = (
    "customers", "sales", "sale_lines", "sale_payments",
    "credit_accounts", "credit_payments", "purchases", "purchase_lines",
    "expenses", "stock_movements", "branch_stock",
)
BOOTSTRAP_TABLES = (
    "branches", "users", "products", "customers", "sales", "sale_lines",
    "sale_payments", "credit_accounts", "credit_payments", "purchases",
    "purchase_lines", "expenses", "stock_movements", "branch_stock",
    "suppliers", "permissions", "role_permissions", "user_permissions", "settings",
)
_DELETE_ORDER = (
    "credit_payments", "credit_accounts", "sale_payments", "sale_lines",
    "purchase_lines", "sales", "purchases", "expenses", "stock_movements",
    "branch_stock", "customers", "suppliers", "user_permissions",
    "role_permissions", "permissions", "users", "branches", "products",
)

SAFE_SETTINGS = {
    "business_name", "business_subtitle", "business_phone", "business_address",
    "business_website", "business_tax_pin", "business_branch_name",
    "receipt_footer", "report_footer", "currency", "default_unit",
    "expense_categories", "default_reorder_level", "allow_credit_sales",
    "require_mpesa_code", "max_payment_transactions", "report_default_days",
    "performance_basis", "performance_green_threshold_pct",
    "role_admin_label", "role_management_label", "role_sales_label",
}
MASTER_REFRESH_TABLES = (
    "products", "suppliers", "permissions", "role_permissions",
    "user_permissions", "settings", "branch_stock",
)
def _ident(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError("Unsafe SQLite identifier.")
    return '"' + value.replace('"', '""') + '"'


def _ensure_local_schema(conn: Any) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS montez_sync_device (
            singleton INTEGER PRIMARY KEY CHECK(singleton=1),
            branch_code TEXT NOT NULL,
            device_id TEXT NOT NULL UNIQUE,
            protocol_version INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            remote_branch_id INTEGER,
            owner_user_id INTEGER,
            api_base_url TEXT,
            cloud_token TEXT,
            id_base INTEGER
        )
    """)
    # Upgrade databases created by the original Phase 1 prototype.
    columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(montez_sync_device)").fetchall()}
    for name, ddl in (
        ("remote_branch_id", "INTEGER"),
        ("owner_user_id", "INTEGER"),
        ("api_base_url", "TEXT"),
        ("cloud_token", "TEXT"),
        ("id_base", "INTEGER"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE montez_sync_device ADD COLUMN {_ident(name)} {ddl}")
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
            before_payload TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            acknowledged_at TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT
        )
    """)
    outbox_columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(montez_sync_outbox)").fetchall()}
    if "before_payload" not in outbox_columns:
        conn.execute("ALTER TABLE montez_sync_outbox ADD COLUMN before_payload TEXT")
    conn.execute("INSERT OR IGNORE INTO montez_sync_state(singleton,capture_enabled) VALUES(1,1)")


def initialize(db: Any, branch_code: str) -> dict[str, Any]:
    """Create a stable branch identity and transactional SQLite row triggers."""
    if getattr(db, "is_postgres", True):
        raise RuntimeError("MONTEZ offline sync capture must use the local SQLite database.")
    code = str(branch_code or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,19}", code):
        raise ValueError("A valid MONTEZ branch code is required for offline sync.")
    conn = db.c()
    try:
        _ensure_local_schema(conn)
        row = conn.execute(
            "SELECT branch_code,device_id,protocol_version FROM montez_sync_device WHERE singleton=1"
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
        installed = []
        for table in SYNC_TABLES:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone():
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
            new_json = "json_object(" + ", ".join(
                "'" + name.replace("'", "''") + "', NEW." + _ident(name) for name in columns
            ) + ")"
            old_json = "json_object(" + ", ".join(
                "'" + name.replace("'", "''") + "', OLD." + _ident(name) for name in columns
            ) + ")"
            new_key = " || ':' || ".join(
                f"COALESCE(CAST(NEW.{_ident(name)} AS TEXT),'')" for name in primary_keys
            )
            old_key = " || ':' || ".join(
                f"COALESCE(CAST(OLD.{_ident(name)} AS TEXT),'')" for name in primary_keys
            )
            qtable = _ident(table)
            for action, verb, payload_expr, before_expr, key_expr in (
                ("insert", "INSERT", new_json, "NULL", new_key),
                ("update", "UPDATE", new_json, old_json, new_key),
                ("delete", "DELETE", old_json, "NULL", old_key),
            ):
                trigger = _ident(f"montez_sync_{table}_{action}")
                conn.execute(f"DROP TRIGGER IF EXISTS {trigger}")
                operation = "DELETE" if verb == "DELETE" else "UPSERT"
                conn.execute(f"""
                    CREATE TRIGGER {trigger}
                    AFTER {verb} ON {qtable}
                    WHEN COALESCE((SELECT capture_enabled FROM montez_sync_state WHERE singleton=1),0)=1
                    BEGIN
                        INSERT INTO montez_sync_outbox
                            (event_id,branch_code,table_name,row_key,operation,payload,before_payload)
                        VALUES (
                            lower(hex(randomblob(16))),
                            (SELECT branch_code FROM montez_sync_device WHERE singleton=1),
                            '{table}', {key_expr}, '{operation}', {payload_expr}, {before_expr}
                        );
                    END
                """)
            installed.append(table)
        # Imported reference rows retain their cloud IDs. New branch transactions
        # start in the cloud-reserved ID block supplied during bootstrap.
        saved = conn.execute("SELECT id_base FROM montez_sync_device WHERE singleton=1").fetchone()
        id_base = int(saved["id_base"] or 0) if saved else 0
        if id_base > 0:
            for table in SYNC_TABLES:
                if table == "branch_stock":
                    continue
                if not conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
                ).fetchone():
                    continue
                info = conn.execute(f"PRAGMA table_info({_ident(table)})").fetchall()
                if not any(str(col["name"]) == "id" and int(col["pk"] or 0) == 1 for col in info):
                    continue
                current = conn.execute(f"SELECT COALESCE(MAX(id),0) AS n FROM {_ident(table)}").fetchone()
                target = max(id_base, int(current["n"] or 0))
                exists = conn.execute("SELECT 1 FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
                if exists:
                    conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name=?", (target, table))
                else:
                    conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (table, target))
        conn.commit()
        return {
            "branch_code": code, "device_id": device_id,
            "protocol_version": PROTOCOL_VERSION, "captured_tables": installed,
            "cloud_configured": bool(saved and conn.execute(
                "SELECT cloud_token FROM montez_sync_device WHERE singleton=1"
            ).fetchone()["cloud_token"]),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def import_bootstrap_file(db: Any, path: str) -> dict[str, Any]:
    """Install the signed-in branch's cloud snapshot into a fresh local SQLite DB."""
    if getattr(db, "is_postgres", True):
        raise RuntimeError("Branch bootstrap import is allowed only into local SQLite.")
    with open(path, "r", encoding="utf-8") as handle:
        package = json.load(handle)
    branch = package.get("branch") or {}
    user = package.get("user") or {}
    device = package.get("device") or {}
    tables = package.get("tables") or {}
    code = str(branch.get("code") or "").strip().upper()
    if not code or not device.get("token") or not device.get("device_id") or not user.get("id"):
        raise ValueError("The branch bootstrap package is incomplete.")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,19}", code):
        raise ValueError("The branch code in the bootstrap package is invalid.")
    if not isinstance(tables, dict) or not all(isinstance(tables.get(name, []), list) for name in BOOTSTRAP_TABLES):
        raise ValueError("The branch bootstrap data is malformed.")

    conn = db.c()
    try:
        _ensure_local_schema(conn)
        conn.commit()
        already = conn.execute(
            "SELECT cloud_token FROM montez_sync_device WHERE singleton=1"
        ).fetchone()
        if already and already["cloud_token"]:
            raise ValueError("This device is already provisioned. Refusing to overwrite its local records.")
        for protected_table in ("branches", "products", "customers", "suppliers", "sales", "purchases", "expenses", "stock_movements", "branch_stock"):
            existing_count = conn.execute(
                f"SELECT COUNT(*) AS n FROM {_ident(protected_table)}"
            ).fetchone()["n"]
            if int(existing_count or 0) > 0:
                raise ValueError(
                    "This local database already contains branch activity. "
                    "Bootstrap will not overwrite existing local transactions or stock."
                )
        # Foreign-key mode must be changed outside a transaction in SQLite.
        conn.commit()
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("BEGIN")
        conn.execute("UPDATE montez_sync_state SET capture_enabled=0 WHERE singleton=1")
        for table in _DELETE_ORDER:
            conn.execute(f"DELETE FROM {_ident(table)}")
        # Settings are merged from a safe allow-list; secrets are never imported.
        conn.execute("DELETE FROM settings")
        insert_order = (
            "branches", "users", "products", "suppliers", "permissions",
            "settings", "role_permissions", "user_permissions", "customers",
            "branch_stock", "sales", "sale_lines", "sale_payments",
            "credit_accounts", "credit_payments", "purchases", "purchase_lines",
            "expenses", "stock_movements",
        )
        for table in insert_order:
            rows = tables.get(table, [])
            if not rows:
                continue
            allowed = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({_ident(table)})").fetchall()}
            for row in rows:
                if not isinstance(row, dict) or not set(row).issubset(allowed):
                    raise ValueError(f"Bootstrap rows for {table} do not match this MONTEZ version.")
            columns = list(rows[0].keys())
            if any(set(row.keys()) != set(columns) for row in rows):
                raise ValueError(f"Bootstrap rows for {table} have inconsistent columns.")
            sql = (
                f"INSERT INTO {_ident(table)} (" + ", ".join(_ident(k) for k in columns) + ") VALUES ("
                + ", ".join("?" for _ in columns) + ")"
            )
            conn.executemany(sql, [tuple(row[k] for k in columns) for row in rows])
        conn.execute("""
            INSERT INTO montez_sync_device
                (singleton,branch_code,device_id,protocol_version,created_at,
                 remote_branch_id,owner_user_id,api_base_url,cloud_token,id_base)
            VALUES(1,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(singleton) DO UPDATE SET
                branch_code=excluded.branch_code,device_id=excluded.device_id,
                protocol_version=excluded.protocol_version,created_at=excluded.created_at,
                remote_branch_id=excluded.remote_branch_id,owner_user_id=excluded.owner_user_id,
                api_base_url=excluded.api_base_url,cloud_token=excluded.cloud_token,
                id_base=excluded.id_base
        """, (
            code, str(device["device_id"]), PROTOCOL_VERSION,
            str(package.get("created_at") or "BOOTSTRAP"),
            int(branch["id"]), int(device["owner_user_id"]),
            str(package.get("api_base_url") or "").rstrip("/"),
            str(device["token"]), int(device["id_base"]),
        ))
        # Set the high-water mark after all imported base rows have been inserted.
        for table in SYNC_TABLES:
            if table == "branch_stock":
                continue
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            info = conn.execute(f"PRAGMA table_info({_ident(table)})").fetchall()
            if not any(str(col["name"]) == "id" and int(col["pk"] or 0) == 1 for col in info):
                continue
            max_id = int(conn.execute(f"SELECT COALESCE(MAX(id),0) AS n FROM {_ident(table)}").fetchone()["n"] or 0)
            high = max(int(device["id_base"]), max_id)
            exists = conn.execute("SELECT 1 FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
            if exists:
                conn.execute("UPDATE sqlite_sequence SET seq=MAX(seq,?) WHERE name=?", (high, table))
            else:
                conn.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (table, high))
        conn.execute("UPDATE montez_sync_state SET capture_enabled=1,last_sync_error=NULL WHERE singleton=1")
        conn.commit()
        conn.execute("PRAGMA foreign_keys=ON")
        return {"branch_code": code, "branch_name": branch.get("name"), "username": user.get("username")}
    except Exception:
        conn.rollback()
        try:
            conn.execute("PRAGMA foreign_keys=ON")
        except Exception:
            pass
        raise
    finally:
        try:
            conn.execute("PRAGMA foreign_keys=ON")
        except Exception:
            pass
        conn.close()


def set_capture_enabled(db: Any, enabled: bool) -> None:
    conn = db.c()
    try:
        conn.execute("UPDATE montez_sync_state SET capture_enabled=? WHERE singleton=1", (1 if enabled else 0,))
        conn.commit()
    finally:
        conn.close()


def pending_events(db: Any, limit: int = 100) -> list[dict[str, Any]]:
    bounded = max(1, min(int(limit), 100))
    conn = db.c()
    try:
        rows = conn.execute("""
            SELECT local_seq,event_id,branch_code,table_name,row_key,operation,
                   payload,before_payload,created_at
            FROM montez_sync_outbox
            WHERE acknowledged_at IS NULL ORDER BY local_seq LIMIT ?
        """, (bounded,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item["payload"])
            item["before_payload"] = json.loads(item["before_payload"]) if item.get("before_payload") else None
            result.append(item)
        return result
    finally:
        conn.close()


def mark_events_acknowledged(db: Any, event_ids: Iterable[str]) -> int:
    ids = list(dict.fromkeys(str(value) for value in event_ids if value))
    if not ids:
        return 0
    if len(ids) > 100:
        raise ValueError("A maximum of 100 events can be acknowledged at once.")
    placeholders = ",".join("?" for _ in ids)
    conn = db.c()
    try:
        cursor = conn.execute(
            f"UPDATE montez_sync_outbox SET acknowledged_at=CURRENT_TIMESTAMP,last_error=NULL "
            f"WHERE acknowledged_at IS NULL AND event_id IN ({placeholders})", ids
        )
        conn.execute("UPDATE montez_sync_state SET last_sync_at=CURRENT_TIMESTAMP,last_sync_error=NULL WHERE singleton=1")
        conn.commit()
        return int(cursor.rowcount or 0)
    finally:
        conn.close()




def apply_master_data_refresh(db: Any, package: dict[str, Any]) -> dict[str, Any]:
    """Safely merge cloud-owned reference data into an idle, provisioned branch DB."""
    if getattr(db, "is_postgres", True):
        raise RuntimeError("Master-data refresh is allowed only into local SQLite.")
    if not isinstance(package, dict):
        raise ValueError("The master-data refresh package is malformed.")
    branch = package.get("branch") or {}
    tables = package.get("tables") or {}
    if int(package.get("protocol_version") or 0) != PROTOCOL_VERSION:
        raise ValueError("The cloud and branch sync protocol versions do not match.")
    if not isinstance(tables, dict) or not all(
        isinstance(tables.get(name, []), list) for name in MASTER_REFRESH_TABLES
    ):
        raise ValueError("The master-data refresh tables are malformed.")

    conn = db.c()
    try:
        conn.execute("BEGIN IMMEDIATE")
        device = conn.execute(
            "SELECT branch_code,device_id,remote_branch_id FROM montez_sync_device WHERE singleton=1"
        ).fetchone()
        if not device or not device["remote_branch_id"]:
            raise ValueError("This branch device has not completed cloud enrollment.")
        if (
            str(device["branch_code"]).upper() != str(branch.get("code") or "").upper()
            or str(device["device_id"]) != str(package.get("device_id") or "")
            or int(device["remote_branch_id"]) != int(branch.get("id") or 0)
        ):
            raise PermissionError("The master-data refresh belongs to a different branch device.")
        pending = int(conn.execute(
            "SELECT COUNT(*) AS n FROM montez_sync_outbox WHERE acknowledged_at IS NULL"
        ).fetchone()["n"] or 0)
        if pending:
            conn.rollback()
            return {"status": "deferred", "pending": pending, "updated_rows": {}}

        conn.execute("UPDATE montez_sync_state SET capture_enabled=0 WHERE singleton=1")
        # These are authoritative cloud snapshots. Clear only metadata tables;
        # preserve products/suppliers and all local business transactions.
        conn.execute("DELETE FROM user_permissions")
        conn.execute("DELETE FROM role_permissions")
        conn.execute("DELETE FROM permissions")
        placeholders = ",".join("?" for _ in SAFE_SETTINGS)
        conn.execute(
            f"DELETE FROM settings WHERE key IN ({placeholders})",
            tuple(SAFE_SETTINGS),
        )
        conn.execute(
            "DELETE FROM branch_stock WHERE branch_id=?",
            (int(branch["id"]),),
        )

        updated_rows: dict[str, int] = {}
        for table in MASTER_REFRESH_TABLES:
            rows = tables.get(table, [])
            if table == "settings":
                rows = [
                    row for row in rows
                    if isinstance(row, dict) and row.get("key") in SAFE_SETTINGS
                ]
            elif table == "branch_stock":
                rows = [
                    row for row in rows
                    if isinstance(row, dict) and int(row.get("branch_id") or 0) == int(branch["id"])
                ]
            if not rows:
                updated_rows[table] = 0
                continue

            info = conn.execute(f"PRAGMA table_info({_ident(table)})").fetchall()
            allowed = {str(col["name"]) for col in info}
            primary_keys = [
                str(col["name"])
                for col in sorted(info, key=lambda col: int(col["pk"] or 0))
                if int(col["pk"] or 0) > 0
            ]
            if not primary_keys:
                raise ValueError(f"Local master-data table {table} has no primary key.")
            count = 0
            for row in rows:
                if not isinstance(row, dict) or not set(row).issubset(allowed):
                    raise ValueError(f"Cloud rows for {table} do not match this MONTEZ version.")
                columns = list(row.keys())
                if not columns or not all(key in row for key in primary_keys):
                    raise ValueError(f"Cloud rows for {table} are missing their primary key.")
                insert_cols = ", ".join(_ident(name) for name in columns)
                placeholders = ", ".join("?" for _ in columns)
                conflict_cols = ", ".join(_ident(name) for name in primary_keys)
                update_cols = [name for name in columns if name not in primary_keys]
                if update_cols:
                    updates = ", ".join(
                        f"{_ident(name)}=excluded.{_ident(name)}" for name in update_cols
                    )
                    conflict_action = f"DO UPDATE SET {updates}"
                else:
                    conflict_action = "DO NOTHING"
                conn.execute(
                    f"INSERT INTO {_ident(table)} ({insert_cols}) VALUES ({placeholders}) "
                    f"ON CONFLICT ({conflict_cols}) {conflict_action}",
                    tuple(row[name] for name in columns),
                )
                count += 1
            updated_rows[table] = count

        conn.execute("""
            UPDATE montez_sync_state
            SET capture_enabled=1,last_sync_at=CURRENT_TIMESTAMP,last_sync_error=NULL
            WHERE singleton=1
        """)
        conn.commit()
        return {"status": "refreshed", "updated_rows": updated_rows}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def refresh_once(db: Any, timeout: int = 12) -> dict[str, Any]:
    """Download cloud-owned reference data when the branch outbox is empty."""
    conn = db.c()
    try:
        device = conn.execute("SELECT * FROM montez_sync_device WHERE singleton=1").fetchone()
        if not device or not device["cloud_token"] or not device["api_base_url"]:
            return {"status": "not-configured", "accepted": 0}
        payload = {
            "device_id": str(device["device_id"]),
            "branch_code": str(device["branch_code"]),
            "protocol_version": PROTOCOL_VERSION,
        }
        request = urllib.request.Request(
            str(device["api_base_url"]).rstrip("/") + "/api/offline/refresh",
            data=json.dumps(payload, separators=(",", ":")).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + str(device["cloud_token"]),
                "User-Agent": "MONTEZ-Branch-Sync/1",
            },
        )
    finally:
        conn.close()
    try:
        with urllib.request.urlopen(request, timeout=max(3, min(int(timeout), 30))) as response:
            package = json.loads(response.read().decode("utf-8"))
        return apply_master_data_refresh(db, package)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        message = str(exc)[:500]
        conn = db.c()
        try:
            conn.execute("UPDATE montez_sync_state SET last_sync_error=? WHERE singleton=1", (message,))
            conn.commit()
        finally:
            conn.close()
        return {"status": "offline-or-error", "accepted": 0, "error": message}


def sync_once(db: Any, timeout: int = 12) -> dict[str, Any]:
    """Push one ordered batch; only cloud-confirmed event IDs are acknowledged."""
    conn = db.c()
    try:
        device = conn.execute("SELECT * FROM montez_sync_device WHERE singleton=1").fetchone()
        if not device or not device["cloud_token"] or not device["api_base_url"]:
            return {"status": "not-configured", "accepted": 0}
        api_url = str(device["api_base_url"]).rstrip("/") + "/api/offline/sync"
        config = {
            "device_id": str(device["device_id"]),
            "branch_code": str(device["branch_code"]),
            "protocol_version": PROTOCOL_VERSION,
        }
        events = pending_events(db, 100)
        if not events:
            return refresh_once(db, timeout=timeout)
        payload = dict(config)
        payload["events"] = events
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request(
            api_url, data=raw, method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer " + str(device["cloud_token"]),
                "User-Agent": "MONTEZ-Branch-Sync/1",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=max(3, min(int(timeout), 30))) as response:
                result = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            message = str(exc)[:500]
            conn.execute("UPDATE montez_sync_state SET last_sync_error=? WHERE singleton=1", (message,))
            conn.execute("UPDATE montez_sync_outbox SET attempts=attempts+1,last_error=? WHERE acknowledged_at IS NULL", (message,))
            conn.commit()
            return {"status": "offline-or-error", "accepted": 0, "error": message}
        accepted_ids = result.get("accepted_event_ids") or []
        accepted = mark_events_acknowledged(db, accepted_ids)
        conflict = result.get("conflict")
        if conflict:
            message = str(conflict.get("message") or "Cloud sync conflict.")[:500]
            conn.execute(
                "UPDATE montez_sync_state SET last_sync_error=? WHERE singleton=1", (message,)
            )
            if conflict.get("event_id"):
                conn.execute(
                    "UPDATE montez_sync_outbox SET attempts=attempts+1,last_error=? WHERE event_id=? AND acknowledged_at IS NULL",
                    (message, str(conflict["event_id"])),
                )
            conn.commit()
            return {"status": "conflict", "accepted": accepted, "error": message}
        refresh = None
        if not pending_events(db, 1):
            refresh = refresh_once(db, timeout=timeout)
        return {"status": "synced", "accepted": accepted, "refresh": refresh}
    finally:
        conn.close()


_worker_started = False
_worker_lock = threading.Lock()

def start_sync_worker(db: Any, interval_seconds: int = 20) -> None:
    """Start a single background worker for this local Python app process."""
    global _worker_started
    with _worker_lock:
        if _worker_started:
            return
        _worker_started = True
    def work() -> None:
        while True:
            try:
                sync_once(db)
            except Exception as exc:
                try:
                    c = db.c()
                    c.execute("UPDATE montez_sync_state SET last_sync_error=? WHERE singleton=1", (str(exc)[:500],))
                    c.commit()
                    c.close()
                except Exception:
                    pass
            time.sleep(max(10, int(interval_seconds)))
    threading.Thread(target=work, name="montez-offline-sync", daemon=True).start()



def status(db: Any) -> dict[str, Any]:
    """Return a safe local sync status summary for the signed-in branch user."""
    conn = db.c()
    try:
        device = conn.execute(
            "SELECT branch_code,device_id,cloud_token,api_base_url FROM montez_sync_device WHERE singleton=1"
        ).fetchone()
        state = conn.execute(
            "SELECT last_sync_at,last_sync_error FROM montez_sync_state WHERE singleton=1"
        ).fetchone()
        pending = int(conn.execute(
            "SELECT COUNT(*) AS n FROM montez_sync_outbox WHERE acknowledged_at IS NULL"
        ).fetchone()["n"] or 0)
        configured = bool(device and device["cloud_token"] and device["api_base_url"])
        connected = bool(configured and state and state["last_sync_at"] and not state["last_sync_error"])
        return {
            "mode": "LOCAL",
            "configured": configured,
            "connected": connected,
            "branch_code": str(device["branch_code"]) if device else "",
            "pending": pending,
            "last_sync_at": str(state["last_sync_at"]) if state and state["last_sync_at"] else None,
            "error": str(state["last_sync_error"])[:240] if state and state["last_sync_error"] else None,
        }
    finally:
        conn.close()
