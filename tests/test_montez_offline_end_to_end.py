import hashlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import kaka_core as core
import montez_offline_sync
import montez_offline_sync_server


class OfflineOnlineRoundTripTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="montez-roundtrip-")
        self.cloud = core.DB(path=os.path.join(self.tmp.name, "cloud.sqlite3"))
        c = self.cloud.c()
        now = core.now_str()
        branch = c.execute(
            """INSERT INTO branches(name,code,location,phone,active,created_at,updated_at)
               VALUES(?,?,?,?,1,?,?)""",
            ("Nakuru Test Branch", "NKR01", "Nakuru", "", now, now),
        )
        self.branch_id = int(branch.lastrowid)
        user = c.execute(
            """INSERT INTO users
               (username,full_name,password_hash,role,access_role,active,created_at,updated_at,branch_id,home_branch_id)
               VALUES(?,?,?,?,?,1,?,?,?,?)""",
            (
                "nakuru.operator", "Nakuru Operator", core.sha("test-branch-password"),
                "SALES", "SALES", now, now, self.branch_id, self.branch_id,
            ),
        )
        self.user_id = int(user.lastrowid)
        product = c.execute(
            """INSERT INTO products
               (product_no,sku,name,category,unit,sell_price,wholesale_price,avg_cost,
                stock_qty,reorder_level,active,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,5,1,?,?)""",
            (None, "NKR-SKU-001", "Test Lager", "Beer", "bottle", 250, 220, 160, 0, now, now),
        )
        self.product_id = int(product.lastrowid)
        c.execute(
            """INSERT INTO branch_stock
               (branch_id,product_id,qty,avg_cost,buy_price,sell_price,wholesale_price,reorder_level,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?)""",
            (self.branch_id, self.product_id, 10, 160, 160, 250, 220, 5, now),
        )
        c.commit()
        c.close()

        self.local = core.DB(path=os.path.join(self.tmp.name, "branch-local.sqlite3"))
        self.httpd = None
        self.thread = None

    def tearDown(self):
        if self.httpd:
            self.httpd.shutdown()
            self.httpd.server_close()
        if self.thread:
            self.thread.join(timeout=2)
        self.tmp.cleanup()

    def test_bootstrap_local_sale_and_cloud_acknowledgement(self):
        package = montez_offline_sync_server.create_bootstrap(
            self.cloud,
            {
                "username": "nakuru.operator",
                "password": "test-branch-password",
                "branch_code": "NKR01",
                "api_base_url": "https://montez.example.test",
            },
        )
        self.assertEqual(package["branch"]["id"], self.branch_id)
        self.assertEqual(package["branch"]["code"], "NKR01")
        self.assertEqual(len(package["tables"]["products"]), 1)

        bootstrap_path = os.path.join(self.tmp.name, "bootstrap.json")
        with open(bootstrap_path, "w", encoding="utf-8") as handle:
            json.dump(package, handle)
        imported = montez_offline_sync.import_bootstrap_file(self.local, bootstrap_path)
        self.assertEqual(imported["branch_code"], "NKR01")
        identity = montez_offline_sync.initialize(self.local, "NKR01")
        self.assertEqual(identity["device_id"], package["device"]["device_id"])

        c = self.local.c()
        local_sale = c.execute(
            """INSERT INTO sales(receipt_no,sold_at,user_id,customer_type,total,sale_type,branch_id)
               VALUES(?,?,?,?,?,'RETAIL',?)""",
            ("MZ-NKR-TEST-001", core.now_str(), self.user_id, "WALK_IN", 500, self.branch_id),
        )
        sale_id = int(local_sale.lastrowid)
        c.execute(
            """INSERT INTO sale_lines(sale_id,product_id,qty,unit_price,unit_cost,cogs_cost_source)
               VALUES(?,?,?,?,?,'RECORDED')""",
            (sale_id, self.product_id, 2, 250, 160),
        )
        c.execute(
            """INSERT INTO sale_payments(sale_id,amount,payment_method,mpesa_code,paid_at,user_id)
               VALUES(?,500,'CASH',NULL,?,?)""",
            (sale_id, core.now_str(), self.user_id),
        )
        c.execute(
            "UPDATE branch_stock SET qty=8,updated_at=? WHERE branch_id=? AND product_id=?",
            (core.now_str(), self.branch_id, self.product_id),
        )
        c.commit()
        c.close()

        pending = montez_offline_sync.pending_events(self.local, 100)
        self.assertEqual(
            [event["table_name"] for event in pending],
            ["sales", "sale_lines", "sale_payments", "branch_stock"],
        )

        cloud_db = self.cloud
        token = str(package["device"]["token"])

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/health":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"OK")
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path not in ("/api/offline/sync", "/api/offline/refresh"):
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                auth = self.headers.get("Authorization", "")
                bearer = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
                try:
                    if self.path == "/api/offline/refresh":
                        result = montez_offline_sync_server.export_master_data(cloud_db, bearer, payload)
                    else:
                        result = montez_offline_sync_server.receive_batch(cloud_db, bearer, payload)
                    raw = json.dumps(result).encode("utf-8")
                    self.send_response(200)
                except Exception as exc:
                    raw = json.dumps({"error": str(exc)}).encode("utf-8")
                    self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, fmt, *args):
                return

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        local_url = "http://127.0.0.1:" + str(self.httpd.server_port)
        c = self.local.c()
        c.execute(
            "UPDATE montez_sync_device SET api_base_url=? WHERE singleton=1",
            (local_url,),
        )
        c.commit()
        c.close()

        result = montez_offline_sync.sync_once(self.local)
        self.assertEqual(result["status"], "synced")
        self.assertEqual(result["accepted"], 4)
        self.assertEqual(montez_offline_sync.pending_events(self.local), [])

        c = self.cloud.c()
        self.assertEqual(c.execute("SELECT COUNT(*) n FROM sales WHERE receipt_no='MZ-NKR-TEST-001'").fetchone()["n"], 1)
        self.assertEqual(c.execute("SELECT COUNT(*) n FROM sale_lines WHERE sale_id=?", (sale_id,)).fetchone()["n"], 1)
        self.assertEqual(c.execute("SELECT COUNT(*) n FROM sale_payments WHERE sale_id=?", (sale_id,)).fetchone()["n"], 1)
        stock = c.execute(
            "SELECT qty FROM branch_stock WHERE branch_id=? AND product_id=?",
            (self.branch_id, self.product_id),
        ).fetchone()
        self.assertEqual(float(stock["qty"]), 8.0)
        self.assertEqual(c.execute("SELECT COUNT(*) n FROM montez_sync_received_events").fetchone()["n"], 4)
        c.close()

        c = self.cloud.c()
        c.execute("UPDATE products SET sell_price=275,updated_at=? WHERE id=?", (core.now_str(), self.product_id))
        c.execute("UPDATE branch_stock SET qty=12,updated_at=? WHERE branch_id=? AND product_id=?",
                  (core.now_str(), self.branch_id, self.product_id))
        c.execute(
            "INSERT INTO settings(key,value,updated_at,updated_by) VALUES('receipt_footer','Cloud updated',?,NULL) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value,updated_at=excluded.updated_at",
            (core.now_str(),),
        )
        c.commit()
        c.close()

        refresh_result = montez_offline_sync.sync_once(self.local)
        self.assertEqual(refresh_result["status"], "refreshed")
        c = self.local.c()
        self.assertEqual(c.execute("SELECT sell_price FROM products WHERE id=?", (self.product_id,)).fetchone()["sell_price"], 275)
        self.assertEqual(c.execute("SELECT qty FROM branch_stock WHERE branch_id=? AND product_id=?",
                                   (self.branch_id, self.product_id)).fetchone()["qty"], 12)
        self.assertEqual(c.execute("SELECT value FROM settings WHERE key='receipt_footer'").fetchone()["value"], "Cloud updated")
        c.close()


if __name__ == "__main__":
    unittest.main()
