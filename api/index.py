"""Serverless entry point for the MONTEZ HTTP application on Vercel.

Vercel invokes BaseHTTPRequestHandler-compatible classes directly. Keep the
existing MONTEZ routes intact and restore the browser path after the catch-all
rewrite used by vercel.json.
"""
from urllib.parse import parse_qsl, urlencode, urlsplit

from kaka_liquor_app import Handler as MontezHandler


class handler(MontezHandler):
    def _restore_montez_path(self):
        parsed = urlsplit(self.path)
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        original_path = None
        remaining = []

        for key, value in pairs:
            if key == "__mtz_route__" and original_path is None:
                original_path = value
            else:
                remaining.append((key, value))

        if original_path is not None:
            if not original_path.startswith("/"):
                original_path = "/" + original_path
            query = urlencode(remaining, doseq=True)
            self.path = original_path + (("?" + query) if query else "")

    def do_GET(self):
        self._restore_montez_path()
        return super().do_GET()

    def do_POST(self):
        self._restore_montez_path()
        return super().do_POST()
