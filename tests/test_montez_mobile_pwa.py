import ast
import pathlib
import shutil
import struct
import subprocess
import tempfile
import unittest
import zlib


ROOT = pathlib.Path(__file__).resolve().parents[1]
APP_PATH = ROOT / "kaka_liquor_app.py"
INSTALLER_PATH = ROOT / "INSTALL_MONTEZ_OFFLINE.ps1"


class MontezMobilePwaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = APP_PATH.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)
        cls.installer = INSTALLER_PATH.read_text(encoding="utf-8")
        cls.sw_source = None
        for node in ast.walk(cls.tree):
            if isinstance(node, ast.Assign) and any(
                isinstance(target, ast.Name) and target.id == "SW"
                for target in node.targets
            ):
                cls.sw_source = ast.literal_eval(node.value)
                break
        if cls.sw_source is None:
            raise AssertionError("Could not extract the service-worker source from kaka_liquor_app.py")

    def test_android_and_iphone_install_metadata(self):
        self.assertIn("'display':'standalone'", self.source)
        self.assertIn("'192x192'", self.source)
        self.assertIn("'512x512'", self.source)
        self.assertIn("apple-touch-icon", self.source)
        self.assertIn("apple-mobile-web-app-capable", self.source)
        self.assertIn("name='viewport'", self.source)

    def test_pwa_png_icons_are_valid(self):
        functions = [
            node for node in self.tree.body
            if isinstance(node, ast.FunctionDef) and node.name in ("_png_chunk", "_pwa_icon_png")
        ]
        namespace = {"struct": struct, "zlib": zlib}
        module = ast.fix_missing_locations(ast.Module(body=functions, type_ignores=[]))
        exec(compile(module, str(APP_PATH), "exec"), namespace)
        for size in (180, 192, 512):
            png = namespace["_pwa_icon_png"](size)
            self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(struct.unpack(">II", png[16:24]), (size, size))
            offset = 8
            compressed = bytearray()
            while offset < len(png):
                length = struct.unpack(">I", png[offset:offset + 4])[0]
                kind = png[offset + 4:offset + 8]
                payload = png[offset + 8:offset + 8 + length]
                if kind == b"IDAT":
                    compressed.extend(payload)
                offset += 12 + length
            decoded = zlib.decompress(bytes(compressed))
            self.assertEqual(len(decoded), size * (1 + size * 4))

    def test_offline_phone_handoff_uses_branch_lan_not_phone_localhost(self):
        self.assertIn('"/icon-180.png"', self.sw_source)
        self.assertIn('"/icon-192.png"', self.sw_source)
        self.assertIn('"/icon-512.png"', self.sw_source)
        self.assertIn("localStorage.getItem('montez-local-branch-url')", self.sw_source)
        self.assertIn("OPEN LOCAL MONTEZ", self.sw_source)
        self.assertIn("same Wi-Fi network", self.sw_source)
        self.assertIn("privateHost=validIpv4", self.sw_source)
        self.assertNotIn("http://127.0.0.1:5007", self.sw_source)

    def test_phone_routes_and_windows_private_lan_firewall(self):
        self.assertIn("'/icon-180.png'", self.source)
        self.assertIn("'/icon-192.png'", self.source)
        self.assertIn("'/icon-512.png'", self.source)
        self.assertIn("HOST = '0.0.0.0'", self.source)
        self.assertIn("Phone (same Wi-Fi)", self.source)
        self.assertIn("-RemoteAddress LocalSubnet", self.installer)
        self.assertIn("-Profile Private", self.installer)
        self.assertIn("-LocalPort 5007", self.installer)

    def test_service_worker_javascript_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed on this test runner")
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as handle:
            handle.write(self.sw_source)
            js_path = pathlib.Path(handle.name)
        try:
            result = subprocess.run(
                [node, "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        finally:
            js_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
