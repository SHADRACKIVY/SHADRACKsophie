"""Authenticated cloud bootstrap and idempotent transaction replay for MONTEZ branches."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
import datetime as dt
from typing import Any

SYNC_TABLES = (
    "customers", "sales", "sale_lines", "sale_payments",
    "credit_accounts", "credit_payments", "purchases", "purchase_lines",
    "expenses", "stock_movements", "branch_stock",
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
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EVENT_ID = re.compile(r"^[0-9a-fA-F-]{32,36}$")
# Every branch receives a disjoint PostgreSQL INTEGER primary-key range.
# 2,000,000 IDs per branch/table is ample for branch-local operating records.
ID_BASE_ORIGIN = 1_000_000_000
ID_BASE_STRIDE = 2_000_000
MAX_PG_INTEGER = 2_147_483_647


def _q(value: str) -> str:
    if not IDENT.fullmatch(value):
        raise ValueError("Invalid database identifier.")
    return '"' + value + '"'


def _json_value(value: Any) -> Any:
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat(sep=" ") if isinstance(value, dt.datetime) else value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError("Binary values cannot be included in branch sync.")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value)


def _rows(conn: Any, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    return [{k: _json_value(v) for k, v in dict(row).items()}
            for row in conn.execute(sql, args).fetchall()]


def ensure_schema(db: Any) -> None:
    c = db.c()
    try:
        c.execute("""
            CREATE TABLE IF NOT EXISTS montez_sync_devices (
                device_id TEXT PRIMARY KEY,
                branch_id INTEGER NOT NULL,
                branch_code TEXT NOT NULL,
                owner_user_id INTEGER NOT NULL,
                token_hash TEXT NOT NULL,
                id_base INTEGER NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                last_seen_at TEXT
            )
        """)
        c.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS uq_montez_sync_active_branch
            ON montez_sync_devices(branch_id) WHERE active=1
        """)
        c.execute("""
            CREATE TABLE IF NOT EXISTS montez_sync_received_events (
                event_id TEXT PRIMARY KEY,
                device_id TEXT NOT NULL,
                local_seq BIGINT NOT NULL,
                table_name TEXT NOT NULL,
                received_at TEXT NOT NULL
            )
        """)
        c.commit()
    finally:
        c.close()


def _export_branch(conn: Any, branch_id: int, user: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    tables: dict[str, list[dict[str, Any]]] = {}
    tables["branches"] = _rows(conn, "SELECT * FROM branches WHERE id=?", (branch_id,))
    branch_users = _rows(conn, """
        SELECT * FROM users
        WHERE id=? OR branch_id=? OR id IN (
            SELECT user_id FROM sales WHERE branch_id=?
            UNION SELECT sp.user_id FROM sale_payments sp
                JOIN sales ss ON ss.id=sp.sale_id WHERE ss.branch_id=?
            UNION SELECT user_id FROM purchases WHERE branch_id=?
            UNION SELECT user_id FROM expenses WHERE branch_id=?
            UNION SELECT user_id FROM stock_movements WHERE branch_id=?
            UNION SELECT cp.user_id FROM credit_payments cp
                JOIN credit_accounts ca ON ca.id=cp.credit_id
                JOIN sales sa ON sa.id=ca.sale_id
                WHERE sa.branch_id=?
        )
        ORDER BY id
    """, (int(user["id"]), branch_id, branch_id, branch_id, branch_id, branch_id, branch_id, branch_id))
    # Preserve historic staff names for reports, but only the enrolling operator
    # can sign in on this single-user branch computer. Normalize inactive copies
    # to the local branch so their historical foreign keys remain valid.
    for branch_user in branch_users:
        branch_user["branch_id"] = branch_id
        branch_user["home_branch_id"] = branch_id
        if int(branch_user["id"]) != int(user["id"]):
            branch_user["active"] = 0
            # Do not replicate other employees' password hashes to an offline device.
            branch_user["password_hash"] = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    tables["users"] = branch_users
    tables["products"] = _rows(conn, "SELECT * FROM products ORDER BY id")
    tables["customers"] = _rows(conn, """
        SELECT * FROM customers
        WHERE branch_id=? OR id IN (
            SELECT customer_id FROM sales
            WHERE branch_id=? AND customer_id IS NOT NULL
        )
        ORDER BY id
    """, (branch_id, branch_id))
    tables["sales"] = _rows(conn, "SELECT * FROM sales WHERE branch_id=? ORDER BY id", (branch_id,))
    tables["sale_lines"] = _rows(conn, """
        SELECT sl.* FROM sale_lines sl JOIN sales s ON s.id=sl.sale_id
        WHERE s.branch_id=? ORDER BY sl.id
    """, (branch_id,))
    tables["sale_payments"] = _rows(conn, """
        SELECT sp.* FROM sale_payments sp JOIN sales s ON s.id=sp.sale_id
        WHERE s.branch_id=? ORDER BY sp.id
    """, (branch_id,))
    tables["credit_accounts"] = _rows(conn, """
        SELECT ca.* FROM credit_accounts ca JOIN sales s ON s.id=ca.sale_id
        WHERE s.branch_id=? ORDER BY ca.id
    """, (branch_id,))
    tables["credit_payments"] = _rows(conn, """
        SELECT cp.* FROM credit_payments cp
        JOIN credit_accounts ca ON ca.id=cp.credit_id
        JOIN sales s ON s.id=ca.sale_id
        WHERE s.branch_id=? ORDER BY cp.id
    """, (branch_id,))
    tables["purchases"] = _rows(conn, "SELECT * FROM purchases WHERE branch_id=? ORDER BY id", (branch_id,))
    tables["purchase_lines"] = _rows(conn, """
        SELECT pl.* FROM purchase_lines pl JOIN purchases p ON p.id=pl.purchase_id
        WHERE p.branch_id=? ORDER BY pl.id
    """, (branch_id,))
    tables["expenses"] = _rows(conn, "SELECT * FROM expenses WHERE branch_id=? ORDER BY id", (branch_id,))
    tables["stock_movements"] = _rows(conn, "SELECT * FROM stock_movements WHERE branch_id=? ORDER BY id", (branch_id,))
    tables["branch_stock"] = _rows(conn, "SELECT * FROM branch_stock WHERE branch_id=? ORDER BY product_id", (branch_id,))
    tables["suppliers"] = _rows(conn, "SELECT * FROM suppliers ORDER BY id")
    for supplier in tables["suppliers"]:
        supplier["created_by"] = None
    tables["permissions"] = _rows(conn, "SELECT * FROM permissions ORDER BY key")
    tables["role_permissions"] = _rows(conn, "SELECT * FROM role_permissions ORDER BY role,key")
    tables["user_permissions"] = _rows(conn, "SELECT * FROM user_permissions WHERE user_id=? ORDER BY key", (int(user["id"]),))
    settings = _rows(conn, "SELECT * FROM settings ORDER BY key")
    tables["settings"] = [
        {**row, "updated_by": None}
        for row in settings if row.get("key") in SAFE_SETTINGS
    ]
    # Do not carry M-Pesa API secrets, callbacks, subscription tokens, or AI keys
    # into a branch-local SQLite file. Online payment verification remains online.
    tables["settings"].append({
        "key": "mpesa_enabled", "value": "NO",
        "updated_at": dt.datetime.now().isoformat(sep=" "), "updated_by": None
    })
    return tables


def _json_value_row(row: Any) -> dict[str, Any]:
    return {k: _json_value(v) for k, v in dict(row).items()}


def create_bootstrap(db: Any, payload: dict[str, Any]) -> dict[str, Any]:
    """Authenticate a branch user and create one active device credential per branch."""
    ensure_schema(db)
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    branch_code = str(payload.get("branch_code") or "").strip().upper()
    if not username or not password or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,19}", branch_code):
        raise ValueError("Enter your online username, password, and the registered branch code.")
    c = db.c()
    try:
        user = c.execute("SELECT * FROM users WHERE lower(username)=lower(?) AND active=1", (username,)).fetchone()
        if not user or hashlib.sha256(password.encode()).hexdigest() != str(user["password_hash"]):
            raise PermissionError("Online sign-in failed. Check your username and password.")
        branch = c.execute("SELECT * FROM branches WHERE upper(COALESCE(code,''))=? AND active=1", (branch_code,)).fetchone()
        if not branch:
            raise ValueError("That branch code is not registered as an active branch in MONTEZ.")
        branch_id = int(branch["id"])
        if int(user["branch_id"] or 0) != branch_id:
            raise PermissionError("This user is not assigned to the selected branch. Ask Administrator to assign the user first.")
        id_base = ID_BASE_ORIGIN + branch_id * ID_BASE_STRIDE
        if id_base + ID_BASE_STRIDE >= MAX_PG_INTEGER:
            raise ValueError("This branch is outside the supported offline ID range. Contact SHADYTECH support.")
        for table in SYNC_TABLES:
            if table == "branch_stock":
                continue
            max_row = c.execute(f"SELECT COALESCE(MAX(id),0) AS n FROM {_q(table)}").fetchone()
            if int(max_row["n"] or 0) >= id_base:
                raise ValueError("Cloud transaction IDs overlap the reserved offline branch range. Offline enrollment has been blocked to protect records.")
        existing = c.execute(
            "SELECT device_id FROM montez_sync_devices WHERE branch_id=? AND active=1",
            (branch_id,),
        ).fetchone()
        if existing:
            raise ValueError("This branch already has an active offline device. Replacing it requires revoking the old device first.")
        device_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(36)
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        now = dt.datetime.now().isoformat(sep=" ")
        tables = _export_branch(c, branch_id, dict(user))
        c.execute("""
            INSERT INTO montez_sync_devices
                (device_id,branch_id,branch_code,owner_user_id,token_hash,id_base,active,created_at)
            VALUES(?,?,?,?,?,?,1,?)
        """, (device_id, branch_id, branch_code, int(user["id"]), token_hash, id_base, now))
        c.commit()
        return {
            "protocol_version": 1,
            "api_base_url": str(payload.get("api_base_url") or "").rstrip("/"),
            "branch": {"id": branch_id, "code": branch_code, "name": str(branch["name"])},
            "user": {"id": int(user["id"]), "username": str(user["username"])},
            "device": {
                "device_id": device_id, "token": token, "id_base": id_base,
                "owner_user_id": int(user["id"]),
            },
            "tables": tables,
        }
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()




def export_master_data(db: Any, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Authorize a device and return the latest cloud-owned reference data for its branch."""
    ensure_schema(db)
    if not token:
        raise PermissionError("A device credential is required.")
    if int(payload.get("protocol_version") or 0) != 1:
        raise ValueError("The cloud and branch sync protocol versions do not match.")
    c = db.c()
    try:
        digest = hashlib.sha256(token.encode()).hexdigest()
        device = c.execute(
            "SELECT * FROM montez_sync_devices WHERE token_hash=? AND active=1",
            (digest,),
        ).fetchone()
        if not device:
            raise PermissionError("This branch device is not registered or has been revoked.")
        if (
            str(payload.get("device_id") or "") != str(device["device_id"])
            or str(payload.get("branch_code") or "").upper() != str(device["branch_code"]).upper()
        ):
            raise PermissionError("The branch device identity does not match its registered credential.")
        branch = c.execute(
            "SELECT id,code,name FROM branches WHERE id=? AND active=1",
            (int(device["branch_id"]),),
        ).fetchone()
        if not branch:
            raise PermissionError("The registered branch is no longer active.")
        tables = {
            "products": _rows(c, "SELECT * FROM products ORDER BY id"),
            "suppliers": _rows(c, "SELECT * FROM suppliers ORDER BY id"),
            "permissions": _rows(c, "SELECT * FROM permissions ORDER BY key"),
            "role_permissions": _rows(c, "SELECT * FROM role_permissions ORDER BY role,key"),
            "user_permissions": _rows(
                c, "SELECT * FROM user_permissions WHERE user_id=? ORDER BY key",
                (int(device["owner_user_id"]),),
            ),
            "branch_stock": _rows(
                c, "SELECT * FROM branch_stock WHERE branch_id=? ORDER BY product_id",
                (int(device["branch_id"]),),
            ),
        }
        settings = _rows(c, "SELECT * FROM settings ORDER BY key")
        tables["settings"] = [
            {**row, "updated_by": None}
            for row in settings if row.get("key") in SAFE_SETTINGS
        ]
        c.execute(
            "UPDATE montez_sync_devices SET last_seen_at=? WHERE device_id=?",
            (dt.datetime.now().isoformat(sep=" "), str(device["device_id"])),
        )
        c.commit()
        return {
            "protocol_version": 1,
            "device_id": str(device["device_id"]),
            "branch": {"id": int(branch["id"]), "code": str(branch["code"]), "name": str(branch["name"])},
            "tables": tables,
        }
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def _primary_key(conn: Any, table: str) -> list[str]:
    info = conn.execute(f"PRAGMA table_info({_q(table)})").fetchall()
    pks = sorted((row for row in info if int(row["pk"] or 0) > 0), key=lambda row: int(row["pk"]))
    return [str(row["name"]) for row in pks]


def _branch_for_event(conn: Any, table: str, row: dict[str, Any], branch_id: int, owner_user_id: int) -> bool:
    if table in ("customers", "sales", "purchases", "expenses", "stock_movements", "branch_stock"):
        if int(row.get("branch_id") or 0) != branch_id:
            return False
    if table in ("sales", "purchases", "expenses", "stock_movements"):
        if int(row.get("user_id") or 0) != owner_user_id:
            return False
    if table in ("sale_lines", "sale_payments"):
        parent = conn.execute("SELECT branch_id FROM sales WHERE id=?", (int(row.get("sale_id") or 0),)).fetchone()
        if not parent or int(parent["branch_id"] or 0) != branch_id:
            return False
    if table == "credit_accounts":
        parent = conn.execute("SELECT branch_id FROM sales WHERE id=?", (int(row.get("sale_id") or 0),)).fetchone()
        if not parent or int(parent["branch_id"] or 0) != branch_id:
            return False
    if table == "credit_payments":
        parent = conn.execute("""
            SELECT s.branch_id FROM credit_accounts ca
            JOIN sales s ON s.id=ca.sale_id
            WHERE ca.id=?
        """, (int(row.get("credit_id") or 0),)).fetchone()
        if not parent or int(parent["branch_id"] or 0) != branch_id:
            return False
    if table == "purchase_lines":
        parent = conn.execute("SELECT branch_id FROM purchases WHERE id=?", (int(row.get("purchase_id") or 0),)).fetchone()
        if not parent or int(parent["branch_id"] or 0) != branch_id:
            return False
    return True


def _same_value(a: Any, b: Any) -> bool:
    if a == b:
        return True
    if a is None or b is None:
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return str(a) == str(b)


def _matches_snapshot(current: dict[str, Any], snapshot: dict[str, Any]) -> bool:
    return all(key in current and _same_value(current[key], value) for key, value in snapshot.items())


def _apply_event(conn: Any, event: dict[str, Any], branch_id: int, owner_user_id: int) -> None:
    table = str(event.get("table_name") or "")
    if table not in SYNC_TABLES:
        raise ValueError("This record type is not permitted for branch synchronization.")
    op = str(event.get("operation") or "").upper()
    if op not in ("UPSERT", "DELETE"):
        raise ValueError("Unknown branch synchronization operation.")
    payload = event.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("Malformed branch synchronization record.")
    before = event.get("before_payload")
    if before is not None and not isinstance(before, dict):
        raise ValueError("Malformed branch synchronization change history.")
    pks = _primary_key(conn, table)
    if not pks:
        raise ValueError("The target table has no primary key.")
    columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({_q(table)})").fetchall()}
    if not set(payload).issubset(columns) or not all(key in payload for key in pks):
        raise ValueError("The branch record does not match the cloud database schema.")
    if before is not None and not set(before).issubset(columns):
        raise ValueError("The previous branch record does not match the cloud database schema.")
    where = " AND ".join(f"{_q(key)}=?" for key in pks)
    key_args = tuple(payload[key] for key in pks)
    current_row = conn.execute(f"SELECT * FROM {_q(table)} WHERE {where}", key_args).fetchone()
    current = _json_value_row(current_row) if current_row else None

    if op == "DELETE":
        if not current:
            return
        if before is not None and not _matches_snapshot(current, before):
            raise ValueError("Cloud record changed since the branch last received it. This deletion needs administrator review.")
        if not _branch_for_event(conn, table, current, branch_id, owner_user_id):
            raise PermissionError("The branch device attempted to change a record outside its assigned branch.")
        conn.execute(f"DELETE FROM {_q(table)} WHERE {where}", key_args)
        return

    if not _branch_for_event(conn, table, payload, branch_id, owner_user_id):
        raise PermissionError("The branch device attempted to save a record outside its assigned branch.")
    if before is None and current:
        if _matches_snapshot(current, payload):
            return
        raise ValueError("The new branch record ID already exists in the cloud. Review the branch ID allocation.")
    if before is not None and not current:
        raise ValueError("The record being edited no longer exists in the cloud.")
    if before is not None and not _matches_snapshot(current or {}, before):
        raise ValueError("Cloud record changed while this branch was offline. This update needs administrator review.")

    ordered_cols = list(payload.keys())
    values = [payload[k] for k in ordered_cols]
    if current:
        update_cols = [k for k in ordered_cols if k not in pks]
        if update_cols:
            assignments = ", ".join(f"{_q(k)}=?" for k in update_cols)
            conn.execute(
                f"UPDATE {_q(table)} SET {assignments} WHERE {where}",
                tuple(payload[k] for k in update_cols) + key_args,
            )
    else:
        cols_sql = ", ".join(_q(k) for k in ordered_cols)
        placeholders = ", ".join("?" for _ in ordered_cols)
        conn.execute(
            f"INSERT INTO {_q(table)} ({cols_sql}) VALUES ({placeholders})",
            tuple(values),
        )


def receive_batch(db: Any, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Apply events in order; acknowledge only events committed to the business tables."""
    ensure_schema(db)
    if not token:
        raise PermissionError("A device credential is required.")
    c = db.c()
    accepted: list[str] = []
    conflict = None
    try:
        digest = hashlib.sha256(token.encode()).hexdigest()
        device = c.execute(
            "SELECT * FROM montez_sync_devices WHERE token_hash=? AND active=1",
            (digest,),
        ).fetchone()
        if not device:
            raise PermissionError("This branch device is not registered or has been revoked.")
        if str(payload.get("device_id") or "") != str(device["device_id"]) or str(payload.get("branch_code") or "").upper() != str(device["branch_code"]).upper():
            raise PermissionError("The branch device identity does not match its registered credential.")
        events = payload.get("events")
        if not isinstance(events, list) or not 1 <= len(events) <= 100:
            raise ValueError("Send between 1 and 100 pending branch events per sync batch.")
        branch_id = int(device["branch_id"])
        owner_user_id = int(device["owner_user_id"])
        for event in events:
            if not isinstance(event, dict):
                conflict = {"message": "Malformed sync event."}
                break
            event_id = str(event.get("event_id") or "")
            if not EVENT_ID.fullmatch(event_id):
                conflict = {"event_id": event_id, "message": "Invalid event ID."}
                break
            known = c.execute("SELECT 1 FROM montez_sync_received_events WHERE event_id=?", (event_id,)).fetchone()
            if known:
                accepted.append(event_id)
                continue
            try:
                c.execute("SAVEPOINT montez_sync_event")
                _apply_event(c, event, branch_id, owner_user_id)
                c.execute("""
                    INSERT INTO montez_sync_received_events
                        (event_id,device_id,local_seq,table_name,received_at)
                    VALUES(?,?,?,?,?)
                """, (event_id, str(device["device_id"]), int(event.get("local_seq") or 0),
                      str(event.get("table_name") or ""), dt.datetime.now().isoformat(sep=" ")))
                c.execute("RELEASE SAVEPOINT montez_sync_event")
                accepted.append(event_id)
            except Exception as exc:
                c.execute("ROLLBACK TO SAVEPOINT montez_sync_event")
                c.execute("RELEASE SAVEPOINT montez_sync_event")
                conflict = {"event_id": event_id, "message": str(exc)}
                break
        c.execute("UPDATE montez_sync_devices SET last_seen_at=? WHERE device_id=?",
                  (dt.datetime.now().isoformat(sep=" "), str(device["device_id"])))
        c.commit()
        return {"accepted_event_ids": accepted, "conflict": conflict, "branch_code": device["branch_code"]}
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
