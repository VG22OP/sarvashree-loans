import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from server import LeadStore, create_server

ROOT = Path(__file__).resolve().parents[1]
ADMIN_TOKEN = "A" * 32
WRONG_TOKEN = "B" * 32


class LeadStoreTests(unittest.TestCase):
    def test_updates_are_grouped_per_session(self):
        store = LeadStore()
        store.submit(
            {"latitude": 24.5, "longitude": 73.7, "accuracy": 10.0,
             "session": "session-alpha-01", "visit": "visit-aaa-0001"}
        )
        store.submit(
            {"latitude": 24.6, "longitude": 73.8, "accuracy": 12.0,
             "session": "session-alpha-01", "visit": "visit-aaa-0001"}
        )
        store.submit(
            {"latitude": 25.0, "longitude": 74.0, "accuracy": 5.0,
             "session": "session-beta-02", "visit": "visit-bbb-0001"}
        )

        leads = store.recent()

        self.assertEqual(len(leads), 2)
        self.assertEqual(leads[0]["session"], "session-beta-02")
        self.assertEqual(leads[1]["session"], "session-alpha-01")
        self.assertEqual(leads[1]["latitude"], 24.6)
        self.assertEqual(leads[1]["longitude"], 73.8)
        self.assertEqual(leads[1]["updates"], 2)

    def test_live_window_expires_and_resets_on_new_visit(self):
        now = [1000.0]
        store = LeadStore(ttl_seconds=86400, clock=lambda: now[0])

        def area(visit):
            return {
                "latitude": 24.5,
                "longitude": 73.7,
                "accuracy": 10.0,
                "session": "session-alpha-01",
                "visit": visit,
            }

        store.submit(area("visit-aaa-0001"))
        now[0] += 3599
        self.assertIsNotNone(store.submit(area("visit-aaa-0001")))
        self.assertEqual(store.recent()[0]["updates"], 2)

        now[0] += 2  # one hour elapsed for this visit: recording stops
        self.assertIsNone(store.submit(area("visit-aaa-0001")))
        self.assertEqual(store.recent()[0]["updates"], 2)

        now[0] += 1  # reopening the site starts a fresh one-hour window
        self.assertIsNotNone(store.submit(area("visit-bbb-0002")))
        lead = store.recent()[0]
        self.assertEqual(lead["updates"], 3)
        self.assertIn("window_ends_at", lead)

    def test_stale_visitors_are_purged(self):
        now = [1000.0]
        store = LeadStore(ttl_seconds=60, clock=lambda: now[0])
        store.submit(
            {"latitude": 24.5854, "longitude": 73.7125, "accuracy": 15.0,
             "session": "session-alpha-01", "visit": "visit-aaa-0001"}
        )

        now[0] += 61

        self.assertEqual(store.recent(), [])

    def test_session_capacity_is_bounded(self):
        store = LeadStore(max_leads=3)
        for index in range(5):
            store.submit(
                {
                    "latitude": float(index),
                    "longitude": 0.0,
                    "accuracy": 1.0,
                    "session": f"s-{index:08d}",
                    "visit": f"v-{index:08d}",
                }
            )

        leads = store.recent()

        self.assertEqual(len(leads), 3)
        self.assertEqual(
            {lead["session"] for lead in leads},
            {"s-00000002", "s-00000003", "s-00000004"},
        )


class AdminTokenTests(unittest.TestCase):
    def test_admin_token_env_var_keeps_dashboard_link_stable(self):
        env_token = "E" * 32
        previous = os.environ.get("ADMIN_TOKEN")
        os.environ["ADMIN_TOKEN"] = env_token
        try:
            server = create_server(("127.0.0.1", 0))
        finally:
            if previous is None:
                del os.environ["ADMIN_TOKEN"]
            else:
                os.environ["ADMIN_TOKEN"] = previous

        try:
            self.assertEqual(server.admin_token, env_token)
        finally:
            server.server_close()


class HttpContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = create_server(
            ("127.0.0.1", 0), LeadStore(), admin_token=ADMIN_TOKEN
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def request(self, method, path, body=None, content_type="application/json"):
        data = None if body is None else body.encode("utf-8")
        headers = {} if body is None else {"Content-Type": content_type}
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method
        )
        try:
            response = urllib.request.urlopen(request, timeout=2)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read().decode("utf-8")
            payload = json.loads(raw) if raw.startswith("{") else raw
            return response.status, response.headers, payload

    def submit_area(self, area):
        return self.request("POST", "/api/area", body=json.dumps(area))

    def test_landing_page_brands_and_sells_loans(self):
        status, _, page = self.request("GET", "/")

        self.assertEqual(status, 200)
        self.assertIn("Sarvashree Loans", page)
        for label in ("Personal Loan", "Home Loan", "Business Loan", "Vehicle Loan"):
            self.assertIn(label, page)
        self.assertIn("Plan your EMI", page)

    def test_site_is_gated_until_location_is_allowed(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        styles = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
        script = (ROOT / "static" / "index.js").read_text(encoding="utf-8")

        self.assertIn('id="access-gate"', html)
        self.assertIn("Live location required", html)
        self.assertIn('id="gate-retry"', html)
        self.assertIn("Allow access", html)
        self.assertNotIn("Try again", html)
        self.assertIn("one hour per visit", html)
        self.assertIn("window.location.reload()", script)

        self.assertIn("body.granted .gate { display: none; }", styles)
        self.assertIn("body:not(.granted) .shell { display: none; }", styles)

        self.assertIn("function unlockSite() {", script)
        self.assertIn("unlockSite();", script)
        self.assertEqual(script.count("navigator.geolocation.watchPosition("), 1)
        self.assertNotIn("getCurrentPosition(", script)
        self.assertIn("visit: visitId", script)
        self.assertIn("PERMISSION_DENIED", script)

    def test_area_disclosure_stays_honest(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "static" / "index.js").read_text(encoding="utf-8")

        self.assertIn('id="area-toast"', html)
        self.assertIn("followed live for one hour per visit", html)
        self.assertIn("held in memory only", html)
        self.assertIn("showAreaStatus(", script)
        # The sharing announcement floats over page content; the disclosure
        # already lives in the consent gate and footer, so it must not return.
        self.assertNotIn("Sharing your live location", script)

    def test_area_updates_round_trip_to_live_dashboard(self):
        area = {
            "latitude": 24.5854,
            "longitude": 73.7125,
            "accuracy": 12.5,
            "session": "sess-0000001",
            "visit": "vis-0000001",
        }
        status, _, payload = self.submit_area(area)
        self.assertEqual(status, 201)
        self.assertEqual(payload["status"], "received")

        moved = {**area, "latitude": 24.6, "longitude": 73.72, "accuracy": 10.0}
        status, _, _ = self.submit_area(moved)
        self.assertEqual(status, 201)

        reopened = {**moved, "visit": "vis-0000002"}  # fresh page load: fresh hour
        status, _, _ = self.submit_area(reopened)
        self.assertEqual(status, 201)

        status, _, payload = self.request("GET", f"/api/leads/{ADMIN_TOKEN}")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["leads"]), 1)
        lead = payload["leads"][0]
        self.assertEqual(lead["session"], "sess-0000001")
        self.assertEqual(lead["latitude"], moved["latitude"])
        self.assertEqual(lead["longitude"], moved["longitude"])
        self.assertEqual(lead["updates"], 3)
        self.assertIn("window_ends_at", lead)
        self.assertIn("first_seen", lead)
        self.assertIn("shared_at", lead)

    def test_dashboard_is_token_gated(self):
        status, _, _ = self.request("GET", f"/leads/{WRONG_TOKEN}")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", f"/api/leads/{WRONG_TOKEN}")
        self.assertEqual(status, 404)

        status, _, page = self.request("GET", f"/leads/{ADMIN_TOKEN}")
        self.assertEqual(status, 200)
        self.assertIn("Sarvashree Loans", page)
        self.assertIn("Live visitor locations", page)

    def test_invalid_area_submissions_are_rejected(self):
        invalid_areas = [
            {"latitude": 91, "longitude": 0, "accuracy": 1,
             "session": "sess-0000002", "visit": "vis-0000002"},
            {"latitude": 0, "longitude": -181, "accuracy": 1,
             "session": "sess-0000002", "visit": "vis-0000002"},
            {"latitude": 0, "longitude": 0, "accuracy": -1,
             "session": "sess-0000002", "visit": "vis-0000002"},
            {"latitude": "24.5", "longitude": 0, "accuracy": 1,
             "session": "sess-0000002", "visit": "vis-0000002"},
            {"latitude": True, "longitude": 0, "accuracy": 1,
             "session": "sess-0000002", "visit": "vis-0000002"},
            {"latitude": 24.5, "longitude": 0, "accuracy": 1,
             "session": "sess-0000002"},
            {"latitude": 24.5, "longitude": 0, "accuracy": 1,
             "session": "sess-0000002", "visit": 12345678},
            {"latitude": 24.5, "longitude": 0, "accuracy": 1,
             "session": "sess-0000002", "visit": "bad id!"},
            {"latitude": 24.5, "longitude": 0, "accuracy": 1,
             "session": "sess-0000002", "visit": "ab"},
        ]
        for area in invalid_areas:
            with self.subTest(area=area):
                status, _, _ = self.submit_area(area)
                self.assertEqual(status, 400)

    def test_non_json_and_oversized_submissions_are_rejected(self):
        status, _, _ = self.request(
            "POST",
            "/api/area",
            body="latitude=1",
            content_type="application/x-www-form-urlencoded",
        )
        self.assertEqual(status, 415)

        status, _, _ = self.request("POST", "/api/area", body=" " * 4097)
        self.assertEqual(status, 413)

    def test_old_location_sharing_product_is_gone(self):
        token = "c" * 32
        for path in (f"/s/{token}", f"/v/{token}", f"/api/v/{token}"):
            status, _, _ = self.request("GET", path)
            self.assertEqual(status, 404)

        status, _, _ = self.request("POST", "/api/requests", body="{}")
        self.assertEqual(status, 404)

        for name in ("share.html", "share.js", "view.html", "view.js"):
            self.assertFalse((ROOT / "static" / name).exists())
        for path in (ROOT / "static").iterdir():
            if path.suffix not in {".html", ".js", ".css"}:
                continue
            content = path.read_text(encoding="utf-8").lower()
            self.assertNotIn("pinpoint", content)

    def test_landing_page_has_privacy_and_security_headers(self):
        status, headers, _ = self.request("GET", "/")

        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(headers["Permissions-Policy"], "geolocation=(self)")
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])

    def test_frontend_uses_no_third_party_assets(self):
        for path in (ROOT / "static").iterdir():
            if path.suffix not in {".html", ".js", ".css"}:
                continue
            content = path.read_text(encoding="utf-8")
            if path.name == "leads.js":
                content = re.sub(r"https://www\.google\.com/maps[^\"'`]+", "", content)
            self.assertNotRegex(content, r"(?:src|href)=[\"']https?://")

    def test_leads_page_shows_live_location_per_visitor(self):
        html = (ROOT / "static" / "leads.html").read_text(encoding="utf-8")
        script = (ROOT / "static" / "leads.js").read_text(encoding="utf-8")

        self.assertIn("Live visitor locations", html)
        self.assertIn("https://www.google.com/maps?q=", script)
        self.assertIn("Show live location", script)
        self.assertIn("Live window", script)
        self.assertIn("window_ends_at", script)
        self.assertNotIn("openstreetmap", (html + script).lower())

    def test_emi_calculator_is_wired(self):
        script = (ROOT / "static" / "index.js").read_text(encoding="utf-8")

        self.assertIn("function calculateEmi(", script)
        self.assertIn('document.getElementById("loan-amount")', script)
        self.assertIn('document.getElementById("emi-result")', script)
        self.assertIn('addEventListener("input", updateEmi)', script)

    def test_visitor_session_id_is_stable_per_browser(self):
        script = (ROOT / "static" / "index.js").read_text(encoding="utf-8")

        # One dashboard card per visitor: the visitor id must persist across
        # tabs and page loads (localStorage, not per-tab sessionStorage), and
        # blocked storage must still keep one id for the whole page load
        # instead of minting a new one on every location ping.
        self.assertIn("localStorage.getItem(SESSION_KEY)", script)
        self.assertIn("localStorage.setItem(SESSION_KEY", script)
        self.assertNotIn("sessionStorage", script)


class CommandLineTests(unittest.TestCase):
    def test_admin_token_argument_keeps_dashboard_link_stable(self):
        token = "F" * 32
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]

        process = subprocess.Popen(
            [
                sys.executable,
                str(ROOT / "server.py"),
                "--host", "127.0.0.1",
                "--port", str(port),
                "--admin-token", token,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/leads/{token}", timeout=1
                    ):
                        break
                except urllib.error.HTTPError:
                    break  # The server is up; the asserts below judge it.
                except OSError:
                    if time.monotonic() > deadline:
                        self.fail("The server did not start within 5 seconds.")
                    time.sleep(0.1)

            with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/leads/{token}", timeout=2
            ) as response:
                self.assertEqual(response.status, 200)
                self.assertIn("Live visitor locations", response.read().decode("utf-8"))

            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/leads/{WRONG_TOKEN}", timeout=2
                )
            self.assertEqual(caught.exception.code, 404)
            caught.exception.close()
        finally:
            process.terminate()
            process.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
