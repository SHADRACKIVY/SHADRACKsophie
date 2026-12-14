import hashlib
import os
import sqlite3
import tempfile
import unittest

import montez_offline_sync_server as server


class SQLiteDB:
    is_postgres = True

    def __init__(self):
        f = tempfile.NamedTemporaryFile(prefix="montez-cloud-sync-", suffix=".db", delete=False)
        self.path = f.name
        f.close()

    def c(self):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        return con

    def close(self):
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


class CloudReplayTests(unittest.TestCase):
    def setUp(self):
        self.db = SQLiteDB()
        c = self.db.c()
        c.executescript("""
            CREATE TABLE sales(
                id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                receipt_no TEXT NOT NULL UNIQUE, total REAL NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE sale_lines(
                id INTEGER PRIMARY KEY, sale_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
                qty REAL NOT NULL
            );
            CREATE TABLE purchases(
                id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
                purchase_no TEXT NOT NULL UNIQUE, total REAL NOT NULL
            );
            CREATE TABLE purchase_lines(
                id INTEGER PRIMARY KEY, purchase_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
                qty REAL NOT NULL
            );
            CREATE TABLE customers(
                id INTEGER PRIMARY KEY, branch_id INTEGER NOT NULL, customer_no TEXT NOT NULL,
                full_name TEXT NOT NULL
            );
            CREATE TABLE branch_stock(
                branch_id INTEGER NOT NULL, product_id INTEGER NOT NULL, qty REAL NOT NULL,
                PRIMARY KEY(branch_id, product_id)
            );
        """)
        c.commit()
        c.close()
        server.ensure_schema(self.db)
        self.token = "unit-test-device-token-not-production"
        self.device_id = "f7cbd693-0a5e-4561-bb72-8bc8b9a09d8f"
        c = self.db.c()
        c.execute("""
            INSERT INTO montez_sync_devices
                (device_id,branch_id,branch_code,owner_user_id,token_hash,id_base,active,created_at)
            VALUES(?,?,?,?,?,?,1,'2026-12-14 12:00:00')
        """, (
            self.device_id, 7, "NAKURU01", 41,
            hashlib.sha256(self.token.encode()).hexdigest(), 1_014_000_000
        ))
        c.commit()
        c.close()

    def tearDown(self):
        self.db.close()

    def envelope(self, events):
        return {
            "device_id": self.device_id,
            "branch_code": "NAKURU01",
            "protocol_version": 1,
            "events": events,
        }

    def test_insert_is_committed_and_replay_is_idempotent(self):
        event = {
            "local_seq": 1,
            "event_id": "0a" * 16,
            "table_name": "sales",
            "row_key": "1014000001",
            "operation": "UPSERT",
            "payload": {
                "id": 1014000001, "branch_id": 7, "user_id": 41,
                "receipt_no": "MZ-TEST-01", "total": 500.0, "status": "PAID"
            },
            "before_payload": None,
        }
        first = server.receive_batch(self.db, self.token, self.envelope([event]))
        self.assertEqual(first["accepted_event_ids"], [event["event_id"]])
        second = server.receive_batch(self.db, self.token, self.envelope([event]))
        self.assertEqual(second["accepted_event_ids"], [event["event_id"]])
        c = self.db.c()
        self.assertEqual(c.execute("SELECT COUNT(*) n FROM sales").fetchone()["n"], 1)
        c.close()

    def test_wrong_branch_is_rejected_and_not_acknowledged(self):
        event = {
            "local_seq": 1, "event_id": "0b" * 16, "table_name": "sales",
            "row_key": "1014000002", "operation": "UPSERT",
            "payload": {
                "id": 1014000002, "branch_id": 8, "user_id": 41,
                "receipt_no": "MZ-TEST-02", "total": 500.0, "status": "PAID"
            }, "before_payload": None,
        }
        result = server.receive_batch(self.db, self.token, self.envelope([event]))
        self.assertEqual(result["accepted_event_ids"], [])
        self.assertIn("outside its assigned branch", result["conflict"]["message"])

    def test_update_requires_cloud_snapshot_to_match(self):
        c = self.db.c()
        c.execute(
            "INSERT INTO sales(id,branch_id,user_id,receipt_no,total,status) VALUES(?,?,?,?,?,?)",
            (1014000003, 7, 41, "MZ-TEST-03", 500.0, "PAID"),
        )
        c.commit()
        c.close()
        event = {
            "local_seq": 1, "event_id": "0c" * 16, "table_name": "sales",
            "row_key": "1014000003", "operation": "UPSERT",
            "payload": {
                "id": 1014000003, "branch_id": 7, "user_id": 41,
                "receipt_no": "MZ-TEST-03", "total": 600.0, "status": "PAID"
            },
            "before_payload": {
                "id": 1014000003, "branch_id": 7, "user_id": 41,
                "receipt_no": "MZ-TEST-03", "total": 500.0, "status": "PAID"
            },
        }
        c = self.db.c()
        c.execute("UPDATE sales SET total=550 WHERE id=1014000003")
        c.commit()
        c.close()
        result = server.receive_batch(self.db, self.token, self.envelope([event]))
        self.assertEqual(result["accepted_event_ids"], [])
        self.assertIn("changed while this branch was offline", result["conflict"]["message"])

    def test_branch_stock_composite_key_insert_and_update(self):
        insert_event = {
            "local_seq": 1,
            "event_id": "0e" * 16,
            "table_name": "branch_stock",
            "row_key": "7:22",
            "operation": "UPSERT",
            "payload": {"branch_id": 7, "product_id": 22, "qty": 10.0},
            "before_payload": None,
        }
        first = server.receive_batch(self.db, self.token, self.envelope([insert_event]))
        self.assertEqual(first["accepted_event_ids"], [insert_event["event_id"]])
        update_event = {
            "local_seq": 2,
            "event_id": "0f" * 16,
            "table_name": "branch_stock",
            "row_key": "7:22",
            "operation": "UPSERT",
            "payload": {"branch_id": 7, "product_id": 22, "qty": 8.0},
            "before_payload": {"branch_id": 7, "product_id": 22, "qty": 10.0},
        }
        second = server.receive_batch(self.db, self.token, self.envelope([update_event]))
        self.assertEqual(second["accepted_event_ids"], [update_event["event_id"]])
        c = self.db.c()
        row = c.execute("SELECT qty FROM branch_stock WHERE branch_id=7 AND product_id=22").fetchone()
        self.assertEqual(row["qty"], 8.0)
        c.close()

    def test_unknown_table_is_rejected(self):
        event = {
            "local_seq": 1, "event_id": "0d" * 16, "table_name": "users",
            "row_key": "1", "operation": "UPSERT",
            "payload": {"id": 1}, "before_payload": None,
        }
        result = server.receive_batch(self.db, self.token, self.envelope([event]))
        self.assertEqual(result["accepted_event_ids"], [])
        self.assertIn("not permitted", result["conflict"]["message"])

    def test_invalid_device_token_is_rejected(self):
        with self.assertRaises(PermissionError):
            server.receive_batch(self.db, "wrong-token", self.envelope([]))


if __name__ == "__main__":
    unittest.main()
