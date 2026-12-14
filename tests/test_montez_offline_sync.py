import os
import sqlite3
import tempfile
import unittest

import montez_offline_sync


class FakeDB:
    is_postgres = False

    def __init__(self):
        handle = tempfile.NamedTemporaryFile(prefix="montez-sync-", suffix=".db", delete=False)
        self.path = handle.name
        handle.close()

    def c(self):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def close(self):
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass


class OfflineOutboxTests(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        c = self.db.c()
        c.execute("CREATE TABLE products(id INTEGER PRIMARY KEY, sku TEXT, name TEXT, sell_price REAL, active INTEGER)")
        c.execute("CREATE TABLE suppliers(id INTEGER PRIMARY KEY, name TEXT, active INTEGER)")
        c.execute("CREATE TABLE permissions(key TEXT PRIMARY KEY, label TEXT, description TEXT)")
        c.execute("CREATE TABLE role_permissions(role TEXT, key TEXT, enabled INTEGER, PRIMARY KEY(role,key))")
        c.execute("CREATE TABLE user_permissions(user_id INTEGER, key TEXT, enabled INTEGER, PRIMARY KEY(user_id,key))")
        c.execute("CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT, updated_at TEXT, updated_by INTEGER)")
        c.execute("CREATE TABLE sales(id INTEGER PRIMARY KEY, branch_id INTEGER, receipt_no TEXT, total REAL)")
        c.execute("CREATE TABLE sale_lines(id INTEGER PRIMARY KEY, sale_id INTEGER, product_id INTEGER, qty REAL)")
        c.execute("CREATE TABLE branch_stock(branch_id INTEGER, product_id INTEGER, qty REAL, PRIMARY KEY(branch_id,product_id))")
        c.commit()
        c.close()
        self.identity = montez_offline_sync.initialize(self.db, "NAKURU01")

    def tearDown(self):
        self.db.close()

    def test_identity_is_stable_and_branch_is_locked(self):
        identity = montez_offline_sync.initialize(self.db, "NAKURU01")
        self.assertEqual(identity["device_id"], self.identity["device_id"])
        with self.assertRaises(ValueError):
            montez_offline_sync.initialize(self.db, "KERICHO01")

    def test_insert_update_delete_are_recorded_in_order(self):
        c = self.db.c()
        c.execute("INSERT INTO sales(id,branch_id,receipt_no,total) VALUES(1,7,'MZ-001',1200)")
        c.execute("UPDATE sales SET total=1300 WHERE id=1")
        c.execute("DELETE FROM sales WHERE id=1")
        c.commit()
        c.close()

        events = montez_offline_sync.pending_events(self.db)
        self.assertEqual([event["operation"] for event in events], ["UPSERT", "UPSERT", "DELETE"])
        self.assertEqual([event["local_seq"] for event in events], sorted(event["local_seq"] for event in events))
        self.assertEqual(events[0]["payload"]["total"], 1200)
        self.assertEqual(events[1]["payload"]["total"], 1300)
        self.assertEqual(events[1]["before_payload"]["total"], 1200)
        self.assertEqual(events[2]["payload"]["receipt_no"], "MZ-001")
        self.assertTrue(all(event["branch_code"] == "NAKURU01" for event in events))

    def test_composite_primary_key_is_preserved(self):
        c = self.db.c()
        c.execute("INSERT INTO branch_stock(branch_id,product_id,qty) VALUES(7,22,14)")
        c.commit()
        c.close()
        event = montez_offline_sync.pending_events(self.db)[0]
        self.assertEqual(event["row_key"], "7:22")
        self.assertEqual(event["payload"], {"branch_id": 7, "product_id": 22, "qty": 14})

    def test_capture_can_be_paused_during_provisioning(self):
        montez_offline_sync.set_capture_enabled(self.db, False)
        c = self.db.c()
        c.execute("INSERT INTO sales(id,branch_id,receipt_no,total) VALUES(2,7,'MZ-002',500)")
        c.commit()
        c.close()
        self.assertEqual(montez_offline_sync.pending_events(self.db), [])


    def test_cloud_master_data_refresh_updates_reference_data_and_removes_stale_permissions(self):
        c = self.db.c()
        c.execute("UPDATE montez_sync_state SET capture_enabled=0 WHERE singleton=1")
        c.execute("UPDATE montez_sync_device SET remote_branch_id=7 WHERE singleton=1")
        c.execute("INSERT INTO products(id,sku,name,sell_price,active) VALUES(22,'SKU-22','Old Name',100,1)")
        c.execute("INSERT INTO branch_stock(branch_id,product_id,qty) VALUES(7,22,4)")
        c.execute("INSERT INTO permissions(key,label,description) VALUES('OLD','Old','Old')")
        c.execute("INSERT INTO settings(key,value,updated_at) VALUES('receipt_footer','Old','2026-12-13')")
        c.execute("UPDATE montez_sync_state SET capture_enabled=1 WHERE singleton=1")
        c.commit()
        c.close()
        package = {
            "protocol_version": 1,
            "device_id": self.identity["device_id"],
            "branch": {"id": 7, "code": "NAKURU01"},
            "tables": {
                "products": [{"id": 22, "sku": "SKU-22", "name": "Updated Name", "sell_price": 125, "active": 1}],
                "suppliers": [], "permissions": [{"key": "NEW", "label": "New", "description": "New"}],
                "role_permissions": [], "user_permissions": [],
                "settings": [
                    {"key": "receipt_footer", "value": "Thank you", "updated_at": "2026-12-14", "updated_by": None},
                    {"key": "mpesa_access_token", "value": "must-not-import", "updated_at": "2026-12-14", "updated_by": None},
                ],
                "branch_stock": [{"branch_id": 7, "product_id": 22, "qty": 9}],
            },
        }
        result = montez_offline_sync.apply_master_data_refresh(self.db, package)
        self.assertEqual(result["status"], "refreshed")
        c = self.db.c()
        self.assertEqual(tuple(c.execute("SELECT name,sell_price FROM products WHERE id=22").fetchone()), ("Updated Name", 125.0))
        self.assertEqual(c.execute("SELECT qty FROM branch_stock WHERE branch_id=7 AND product_id=22").fetchone()["qty"], 9)
        self.assertEqual(c.execute("SELECT value FROM settings WHERE key='receipt_footer'").fetchone()["value"], "Thank you")
        self.assertIsNone(c.execute("SELECT value FROM settings WHERE key='mpesa_access_token'").fetchone())
        self.assertIsNone(c.execute("SELECT 1 FROM permissions WHERE key='OLD'").fetchone())
        self.assertIsNotNone(c.execute("SELECT 1 FROM permissions WHERE key='NEW'").fetchone())
        c.close()

    def test_cloud_refresh_is_deferred_while_local_transactions_are_pending(self):
        c = self.db.c()
        c.execute("UPDATE montez_sync_device SET remote_branch_id=7 WHERE singleton=1")
        c.execute("INSERT INTO products(id,sku,name,sell_price,active) VALUES(22,'SKU-22','Local Name',100,1)")
        c.execute("INSERT INTO sales(id,branch_id,receipt_no,total) VALUES(1,7,'PENDING-1',500)")
        c.commit()
        c.close()
        package = {
            "protocol_version": 1,
            "device_id": self.identity["device_id"],
            "branch": {"id": 7, "code": "NAKURU01"},
            "tables": {
                "products": [{"id": 22, "sku": "SKU-22", "name": "Cloud Name", "sell_price": 125, "active": 1}],
                "suppliers": [], "permissions": [], "role_permissions": [],
                "user_permissions": [], "settings": [], "branch_stock": [],
            },
        }
        result = montez_offline_sync.apply_master_data_refresh(self.db, package)
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["pending"], 1)
        c = self.db.c()
        self.assertEqual(c.execute("SELECT name FROM products WHERE id=22").fetchone()["name"], "Local Name")
        c.close()

    def test_acknowledgement_is_explicit_and_idempotent(self):
        c = self.db.c()
        c.execute("INSERT INTO sales(id,branch_id,receipt_no,total) VALUES(3,7,'MZ-003',200)")
        c.commit()
        c.close()
        event = montez_offline_sync.pending_events(self.db)[0]
        self.assertEqual(montez_offline_sync.mark_events_acknowledged(self.db, [event["event_id"]]), 1)
        self.assertEqual(montez_offline_sync.mark_events_acknowledged(self.db, [event["event_id"]]), 0)
        self.assertEqual(montez_offline_sync.pending_events(self.db), [])


if __name__ == "__main__":
    unittest.main()
