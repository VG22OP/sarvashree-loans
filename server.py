#!/usr/bin/env python3
"""Sarvashree Loans marketing site with consent-based, one-hour live visitor-location tracking."""

import argparse
import html
import json
import math
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
MAX_BODY_BYTES = 4096
MAX_TRACKED_SESSIONS = 1000
LIVE_WINDOW_SECONDS = 3600
TOKEN_PATTERN = r"[A-Za-z0-9_-]{32}"
SESSION_PATTERN = r"[A-Za-z0-9_-]{8,64}"


@dataclass
class TrackedVisitor:
    session: str
    visit: str
    latitude: float
    longitude: float
    accuracy: float
    first_seen: str
    shared_at: str
    captured_at: float
    window_expires_at: float
    updates: int

    def as_dict(self):
        return {
            "session": self.session,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "accuracy": self.accuracy,
            "first_seen": self.first_seen,
            "shared_at": self.shared_at,
            "window_ends_at": datetime.fromtimestamp(
                self.window_expires_at, tz=timezone.utc
            ).isoformat(),
            "updates": self.updates,
        }


class LeadStore:
    """Thread-safe live tracker; each visitor session gets one hour per visit.

    A fresh visit id (sent on every page load) resets the hour. Positions are
    held in memory only and are never written to disk.
    """

    def __init__(
        self,
        ttl_seconds=86400,
        max_leads=MAX_TRACKED_SESSIONS,
        window_seconds=LIVE_WINDOW_SECONDS,
        clock=time.time,
    ):
        self.ttl_seconds = ttl_seconds
        self.max_leads = max_leads
        self.window_seconds = window_seconds
        self.clock = clock
        self._by_session = {}
        self._lock = threading.RLock()

    def submit(self, area):
        with self._lock:
            self._purge_expired()
            now = self.clock()
            record = self._by_session.get(area["session"])
            if record is None:
                record = TrackedVisitor(
                    session=area["session"],
                    visit=area["visit"],
                    latitude=area["latitude"],
                    longitude=area["longitude"],
                    accuracy=area["accuracy"],
                    first_seen="",
                    shared_at="",
                    captured_at=now,
                    window_expires_at=now + self.window_seconds,
                    updates=0,
                )
                self._by_session[area["session"]] = record
                while len(self._by_session) > self.max_leads:
                    oldest = min(self._by_session.values(), key=lambda r: r.captured_at)
                    del self._by_session[oldest.session]
            if record.visit != area["visit"]:
                # A fresh page load reopens the site: reset the one-hour window.
                record.visit = area["visit"]
                record.window_expires_at = now + self.window_seconds
            if now >= record.window_expires_at:
                return None

            shared_at = datetime.now(timezone.utc).isoformat()
            if not record.first_seen:
                record.first_seen = shared_at
            record.latitude = area["latitude"]
            record.longitude = area["longitude"]
            record.accuracy = area["accuracy"]
            record.shared_at = shared_at
            record.captured_at = now
            record.updates += 1
            return record

    def recent(self):
        with self._lock:
            self._purge_expired()
            records = sorted(
                self._by_session.values(), key=lambda r: r.captured_at, reverse=True
            )
            return [record.as_dict() for record in records]

    def _purge_expired(self):
        threshold = self.clock() - self.ttl_seconds
        expired = [
            session
            for session, record in self._by_session.items()
            if record.captured_at <= threshold
        ]
        for session in expired:
            del self._by_session[session]


class LoanSiteServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address, store, admin_token):
        super().__init__(server_address, LoanSiteRequestHandler)
        self.store = store
        self.admin_token = admin_token


class LoanSiteRequestHandler(BaseHTTPRequestHandler):
    server_version = "SarvashreeLoans"
    sys_version = ""

    def log_message(self, format, *args):
        # Visitor locations are sensitive; do not write request paths to logs.
        pass

    def do_GET(self):
        path = urlsplit(self.path).path

        if path == "/":
            return self._serve_static("index.html")
        if path.startswith("/static/"):
            return self._serve_static(path.removeprefix("/static/"))

        leads_match = re.fullmatch(rf"/leads/({TOKEN_PATTERN})", path)
        if leads_match and self._is_admin(leads_match.group(1)):
            return self._serve_static("leads.html")

        api_leads_match = re.fullmatch(rf"/api/leads/({TOKEN_PATTERN})", path)
        if api_leads_match and self._is_admin(api_leads_match.group(1)):
            return self._json(200, {"leads": self.server.store.recent()})

        return self._error(404, "This page could not be found.")

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            if path == "/api/area":
                payload = self._read_json()
                area = self._validate_area(payload)
                record = self.server.store.submit(area)
                if record is None:
                    return self._json(200, {"status": "window_ended"})
                return self._json(201, {"status": "received"})
            return self._error(404, "This page could not be found.")
        except ValueError as error:
            status = getattr(error, "status", 400)
            return self._error(status, str(error))

    def _is_admin(self, token):
        return secrets.compare_digest(token, self.server.admin_token)

    def _read_json(self):
        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
        if content_type.lower() != "application/json":
            error = ValueError("Content-Type must be application/json.")
            error.status = 415
            raise error

        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ValueError("A valid Content-Length header is required.")
        if length < 0:
            raise ValueError("A valid Content-Length header is required.")
        if length > MAX_BODY_BYTES:
            error = ValueError("The request body is too large.")
            error.status = 413
            raise error

        try:
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw, parse_constant=self._reject_json_constant)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
            raise ValueError("The request body must be valid JSON.")
        if not isinstance(payload, dict):
            raise ValueError("The JSON body must be an object.")
        return payload

    @staticmethod
    def _reject_json_constant(value):
        raise ValueError(f"Invalid JSON value: {value}")

    @staticmethod
    def _validate_area(payload):
        if set(payload) != {"latitude", "longitude", "accuracy", "session", "visit"}:
            raise ValueError(
                "Only latitude, longitude, accuracy, session, and visit are accepted."
            )

        values = {}
        for field in ("session", "visit"):
            value = payload[field]
            if not isinstance(value, str) or not re.fullmatch(SESSION_PATTERN, value):
                raise ValueError(f"Invalid {field}.")
            values[field] = value

        limits = {
            "latitude": (-90, 90),
            "longitude": (-180, 180),
            "accuracy": (0, 1_000_000),
        }
        for field, (minimum, maximum) in limits.items():
            value = payload[field]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not minimum <= value <= maximum
            ):
                raise ValueError(f"Invalid {field}.")
            values[field] = float(value)
        return values

    def _serve_static(self, filename):
        content_types = {
            "index.html": "text/html; charset=utf-8",
            "leads.html": "text/html; charset=utf-8",
            "styles.css": "text/css; charset=utf-8",
            "index.js": "text/javascript; charset=utf-8",
            "leads.js": "text/javascript; charset=utf-8",
        }
        if filename not in content_types:
            return self._error(404, "This page could not be found.")
        body = (STATIC_DIR / filename).read_bytes()
        return self._send(200, body, content_types[filename])

    def _json(self, status, payload):
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return self._send(status, body, "application/json; charset=utf-8")

    def _error(self, status, message):
        if urlsplit(self.path).path.startswith("/api/"):
            return self._json(status, {"error": message})
        body = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Page not found</title><link rel="stylesheet" href="/static/styles.css"></head>
<body><main class="card narrow"><p class="eyebrow">Sarvashree Loans</p><h1>Page not found</h1>
<p>{html.escape(message)}</p><a class="button" href="/">Back to Sarvashree Loans</a></main></body></html>"""
        return self._send(status, body.encode("utf-8"), "text/html; charset=utf-8")

    def _send(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Permissions-Policy", "geolocation=(self)")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "form-action 'self'; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)


def create_server(address, store=None, admin_token=None):
    # An explicit token wins (tests, embedders); then ADMIN_TOKEN, so a
    # deployed restart does not silently rotate the dashboard link; then a
    # fresh random token for local one-off runs.
    return LoanSiteServer(
        address,
        store or LeadStore(),
        admin_token or os.environ.get("ADMIN_TOKEN") or secrets.token_urlsafe(24),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument(
        "--admin-token",
        default=None,
        help="Fixed dashboard token, so the /leads/<token> link stays stable "
        "across restarts. Falls back to the ADMIN_TOKEN env var, then a fresh "
        "random token per run.",
    )
    args = parser.parse_args()

    server = create_server((args.host, args.port), admin_token=args.admin_token)
    print(f"Sarvashree Loans running at http://{args.host}:{args.port}", flush=True)
    print(
        f"Leads dashboard: http://{args.host}:{args.port}/leads/{server.admin_token}",
        flush=True,
    )
    print(
        "Live visitor locations are held in memory and disappear when the server stops.",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
