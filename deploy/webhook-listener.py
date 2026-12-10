#!/usr/bin/env python3
"""Optional HMAC-SHA256 GitHub Release webhook listener for instant pull-based deploys.

Listens on loopback (127.0.0.1:9000 by default) behind Nginx TLS and triggers
`systemctl start --no-block oas-deploy.service` (or `deploy/server-deploy.sh`)
when GitHub sends a signed `release` (`published` / `released`) webhook.
Uses Python standard library only so it needs zero external packages.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import subprocess
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = os.environ.get("OAS_WEBHOOK_HOST", "127.0.0.1")
PORT = int(os.environ.get("OAS_WEBHOOK_PORT", "9000"))
WEBHOOK_SECRET = os.environ.get("OAS_GITHUB_WEBHOOK_SECRET", "")
WEBHOOK_PATH = os.environ.get("OAS_WEBHOOK_PATH", "/hooks/oas-deploy")
DEPLOY_UNIT = os.environ.get("OAS_DEPLOY_SYSTEMD_UNIT", "oas-deploy.service")
DEPLOY_SCRIPT = Path(__file__).resolve().with_name("server-deploy.sh")
MAX_BODY_BYTES = 1024 * 1024


def _verify_signature(secret: str, payload: bytes, header_sig: str | None) -> bool:
    if not secret or not header_sig or not header_sig.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, header_sig.strip())


def _trigger_deploy() -> tuple[bool, str]:
    if os.environ.get("OAS_WEBHOOK_USE_SYSTEMD", "1") == "1":
        cmd = ["systemctl", "start", "--no-block", DEPLOY_UNIT]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0:
            return True, f"Triggered {DEPLOY_UNIT}"
        return False, proc.stderr.strip() or proc.stdout.strip() or "systemctl failed"

    subprocess.Popen(
        ["bash", str(DEPLOY_SCRIPT)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    return True, "Spawned server-deploy.sh"


class WebhookHandler(BaseHTTPRequestHandler):
    """Handle GitHub webhook POST requests and health GET probes."""

    server_version = "oas-deploy-webhook/1.0"

    def _send_json(self, code: int, body: dict[str, object]) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        if self.path == "/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path != WEBHOOK_PATH:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})
            return

        length_raw = self.headers.get("Content-Length")
        try:
            length = int(length_raw or "0")
        except ValueError:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_content_length"})
            return

        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_payload_size"})
            return

        payload = self.rfile.read(length)
        sig = self.headers.get("X-Hub-Signature-256")
        if not _verify_signature(WEBHOOK_SECRET, payload, sig):
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "invalid_signature"})
            return

        event = (self.headers.get("X-GitHub-Event") or "").strip().lower()
        if event == "ping":
            self._send_json(HTTPStatus.OK, {"status": "pong"})
            return

        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return

        action = str(data.get("action") or "").strip().lower()
        if event == "release" and action in {"published", "released"}:
            if bool((data.get("release") or {}).get("prerelease")) or bool(
                (data.get("release") or {}).get("draft")
            ):
                self._send_json(HTTPStatus.ACCEPTED, {"status": "ignored_prerelease_or_draft"})
                return
            ok, msg = _trigger_deploy()
            code = HTTPStatus.ACCEPTED if ok else HTTPStatus.INTERNAL_SERVER_ERROR
            self._send_json(code, {"status": "triggered" if ok else "error", "detail": msg})
            return

        self._send_json(HTTPStatus.ACCEPTED, {"status": "ignored", "event": event, "action": action})

    def log_message(self, format: str, *args: object) -> None:
        sys.stderr.write(f"[oas-webhook] {self.address_string()} - {format % args}\n")


def main() -> int:
    if not WEBHOOK_SECRET or len(WEBHOOK_SECRET) < 16:
        sys.stderr.write(
            "ERROR: OAS_GITHUB_WEBHOOK_SECRET must be set (>=16 chars) before starting webhook-listener.\n"
        )
        return 2
    server = ThreadingHTTPServer((HOST, PORT), WebhookHandler)
    sys.stderr.write(f"[oas-webhook] Listening on http://{HOST}:{PORT}{WEBHOOK_PATH}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
