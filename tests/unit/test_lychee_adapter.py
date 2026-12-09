"""Unit tests for SSRF-safe HTML sanitization, lychee JSON parsing, and subprocess fallback."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import respx

from oas.infra.http_safe import SafeHttpClient
from oas.infra.lychee_adapter import (
    LycheeAdapter,
    parse_lychee_json_report,
    sanitize_html_for_lychee,
)


def test_sanitize_html_strips_ssrf_and_non_http_links_and_caps_count() -> None:
    raw_html = """
    <html>
      <head><title>Physics Calculators</title></head>
      <body>
        <h2>Conversion Resources</h2>
        <a href="http://169.254.169.254/latest/meta-data/">AWS Meta</a>
        <a href="http://127.0.0.1:8766/api/v1/config">Loopback</a>
        <a href="http://localhost:3000/admin">Localhost</a>
        <a href="http://10.0.0.5/internal">RFC1918</a>
        <a href="javascript:alert(1)">XSS</a>
        <a href="file:///etc/passwd">File</a>
        <a href="mailto:editor@physics.edu">Mailto</a>
        <img src="http://169.254.169.254/secret.png" />
        <a href="https://dead-converter.example.org/torque">Torque Converter</a>
        <a href="https://partner.edu/local-page">Relative-like Same Domain</a>
        <a href="https://other1.example.org/1">One</a>
        <a href="https://other2.example.org/2">Two</a>
      </body>
    </html>
    """
    bundle = sanitize_html_for_lychee(
        raw_html,
        base_url="https://partner.edu/resources",
        max_links=2,
        include_internal=False,
    )
    assert bundle.page_title == "Physics Calculators"
    assert bundle.filtered_unsafe_count == 6
    assert bundle.checked_urls == [
        "https://dead-converter.example.org/torque",
        "https://other1.example.org/1",
    ]
    assert bundle.link_meta["https://dead-converter.example.org/torque"] == (
        "Torque Converter",
        "Conversion Resources",
    )
    assert "169.254.169.254" not in bundle.stub_html
    assert "mailto:" not in bundle.stub_html


def test_parse_lychee_json_supports_error_map_and_fail_map() -> None:
    link_meta = {
        "https://dead.example.org/a": ("Torque Tool", "Tools"),
        "https://dead.example.org/b": ("Unit Calc", "Calculators"),
    }
    payload_v18 = json.dumps(
        {
            "error_map": {
                "page.html": [
                    {"url": "https://dead.example.org/a", "status": {"Error": "HTTP 404 Not Found"}},
                    {"url": "http://127.0.0.1:8080/bypass", "status": {"Error": "404"}},
                ]
            }
        }
    )
    f1 = parse_lychee_json_report(payload_v18, link_meta=link_meta)
    assert len(f1) == 1
    assert f1[0].url == "https://dead.example.org/a"
    assert f1[0].status_code == 404
    assert f1[0].anchor_text == "Torque Tool"

    payload_legacy = json.dumps(
        {
            "fail_map": {
                "page.html": [
                    {"url": "https://dead.example.org/b", "status": "Failed: Network error (410 Gone)"}
                ]
            }
        }
    )
    f2 = parse_lychee_json_report(payload_legacy, link_meta=link_meta)
    assert len(f2) == 1
    assert f2[0].url == "https://dead.example.org/b"
    assert f2[0].status_code == 410


async def test_lychee_subprocess_flags_and_safe_http_fallback(
    monkeypatch: Any, tmp_path: Path
) -> None:
    captured_cmd: list[str] = []

    class FakeProc:
        returncode = 2

        async def communicate(self) -> tuple[bytes, bytes]:
            out = json.dumps(
                {
                    "error_map": {
                        "page.html": [
                            {"url": "https://dead.example.org/calc", "status": {"Error": "HTTP 404"}}
                        ]
                    }
                }
            ).encode("utf-8")
            return out, b""

    async def fake_exec(*cmd: str, **_kwargs: Any) -> FakeProc:
        captured_cmd.extend(cmd)
        return FakeProc()

    monkeypatch.setattr("asyncio.create_subprocess_exec", fake_exec)
    fake_bin = tmp_path / "lychee"
    fake_bin.write_text("#!/bin/sh\n", encoding="utf-8")

    adapter = LycheeAdapter(
        binary=str(fake_bin),
        cache_dir=tmp_path / "cache",
        http_client=SafeHttpClient(resolve_host_override=True),
    )
    res = await adapter.scan_html(
        '<h2>Links</h2><a href="https://dead.example.org/calc">Torque Converter</a>',
        base_url="https://uni.edu/links",
    )
    assert res.engine == "lychee"
    assert "--exclude-mail" in captured_cmd
    assert "--exclude-all-private" in captured_cmd
    assert "--max-redirects" in captured_cmd
    assert len(res.broken_links) == 1
    assert res.broken_links[0].status_code == 404

    # Fallback when lychee binary is missing
    async def fake_resolve(_host: str, _port: int) -> str:
        return "93.184.216.34"

    monkeypatch.setattr("oas.infra.http_safe.resolve_and_validate_host", fake_resolve)
    http_client = SafeHttpClient(resolve_host_override=True)
    fallback_adapter = LycheeAdapter(
        binary="nonexistent-lychee-bin-xyz",
        cache_dir=tmp_path / "cache2",
        http_client=http_client,
    )
    with respx.mock(assert_all_called=True) as router:
        router.head("https://dead.example.org/calc").mock(return_value=httpx.Response(404))
        fb_res = await fallback_adapter.scan_html(
            '<h2>Links</h2><a href="https://dead.example.org/calc">Torque Converter</a>',
            base_url="https://uni.edu/links",
        )
    assert fb_res.engine == "safe_http_fallback"
    assert len(fb_res.broken_links) == 1
    assert fb_res.broken_links[0].status_code == 404
