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
