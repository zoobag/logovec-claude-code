"""Tests des Skripts logovec.py gegen eine nachgebaute API (http.server im Thread).

Die Befehle laufen als eigener Prozess wie in Claude Code; welches Python, bestimmt
LOGOVEC_TEST_PYTHON (etwa /usr/bin/python3 für 3.9), sonst das der Tests. Es gibt keine echten
Netzaufrufe und keine echten Schlüssel.
"""

from __future__ import annotations

import argparse
import email.parser
import email.policy
import hashlib
import json
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "skills" / "vectorize" / "scripts" / "logovec.py"
sys.path.insert(0, str(SCRIPT.parent))

import logovec  # noqa: E402

PYTHON = os.environ.get("LOGOVEC_TEST_PYTHON") or sys.executable
# Erfundene Schlüssel im richtigen Format; keiner davon gilt irgendwo
TEST_KEY = "lv_test_" + "Ab3dEf6hIj9lMn2pQr5tUv8xYz1bCd4f"
LIVE_KEY = "lv_live_" + "Zy9xWv8uTs7rQp6oNm5lKj4iHg3fEd2c"
JOB_ID = "job_01JB7Q8Z3R5V6W7X8Y9Z0A1B2C"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
# Anmeldung im Browser: Schlüssel, den die nachgebaute API nach der Bestätigung ausgibt, und der
# geheime device_code (43 Zeichen base64url)
NEW_KEY = "lv_live_" + "Qw7eRt5yUi3oPa1sDf9gHj7kLz5xCv3b"
NEW_TEST_KEY = "lv_test_" + "Mn4bVc6xZl8kJh0gFd2sAp4oIu6yTr8e"
DEVICE_CODE = ("dEvIcE-cOdE_" * 4)[:43]
USER_CODE = "BCDF-GHJK"
KEY_ID = "key_01JB7Q8Z3R5V6W7X8Y9Z0A1B2D"
SECRETS = (TEST_KEY, LIVE_KEY, NEW_KEY, NEW_TEST_KEY, DEVICE_CODE)


@dataclass
class Recorded:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: bytes
    at: float = field(default_factory=time.monotonic)


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    # Verbindung ohne Antwort schließen (Netzfehler)
    drop: bool = False


def reply_json(value: Any, status: int = 200, headers: dict[str, str] | None = None) -> Reply:
    content_type = "application/problem+json" if status >= 400 else "application/json"
    return Reply(
        status, json.dumps(value).encode(), {"Content-Type": content_type, **(headers or {})}
    )


def problem(status: int, code: str, headers: dict[str, str] | None = None, **extra: Any) -> Reply:
    body = {
        "type": f"x#{code}",
        "title": f"Title {code}",
        "status": status,
        "detail": f"Detail {code}",
    }
    return reply_json({**body, "code": code, **extra}, status, headers)


Route = Callable[[Recorded], Reply]


class FakeApi:
    """Nachgebaute API: Antworten je Methode und Pfad der Reihe nach, alle Anfragen im Protokoll."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[Reply | Route]] = {}
        self.requests: list[Recorded] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                fake.handle(self)

            def do_POST(self) -> None:
                fake.handle(self)

            def do_DELETE(self) -> None:
                fake.handle(self)

            def log_message(self, format: str, *args: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def route(self, method: str, path: str, *replies: Reply | Route) -> None:
        self.routes[(method, path)] = list(replies)

    def calls(self, method: str, path: str) -> list[Recorded]:
        return [r for r in self.requests if r.method == method and r.path == path]

    def handle(self, handler: BaseHTTPRequestHandler) -> None:
        parts = urlsplit(handler.path)
        length = int(handler.headers.get("Content-Length") or 0)
        recorded = Recorded(
            method=handler.command,
            path=parts.path,
            query=dict(parse_qsl(parts.query)),
            headers={name.lower(): value for name, value in handler.headers.items()},
            body=handler.rfile.read(length) if length else b"",
        )
        self.requests.append(recorded)
        replies = self.routes.get((recorded.method, recorded.path))
        if not replies:
            answer = Reply(404, b"{}", {"Content-Type": "application/json"})
        else:
            first = replies.pop(0) if len(replies) > 1 else replies[0]
            answer = first if isinstance(first, Reply) else first(recorded)
        if answer.drop:
            handler.close_connection = True
            handler.connection.close()
            return
        handler.send_response(answer.status)
        for name, value in answer.headers.items():
            handler.send_header(name, value)
        handler.send_header("Content-Length", str(len(answer.body)))
        handler.end_headers()
        handler.wfile.write(answer.body)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def api() -> Iterator[FakeApi]:
    fake = FakeApi()
    yield fake
    fake.close()


@dataclass
class Run:
    code: int
    out: dict[str, Any]
    stderr: str


def environment(api: FakeApi, tmp_path: Path, key: str | None, **env: str) -> dict[str, str]:
    """Umgebung wie in Claude Code; ohne Proxy, mit eigenem HOME."""
    environ = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path / "home"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "LANG": "en_US.UTF-8",
        "LOGOVEC_API_URL": f"{api.url}/v1",
        "no_proxy": "127.0.0.1,localhost",
        "NO_PROXY": "127.0.0.1,localhost",
        # In Tests öffnet sich nie ein Browser
        "LOGOVEC_NO_BROWSER": "1",
    }
    if key is not None:
        environ["LOGOVEC_KEY"] = key
    environ.update(env)
    return environ


def finish(code: int, stdout_bytes: bytes, stderr_bytes: bytes) -> Run:
    stdout = stdout_bytes.decode("utf-8")
    stderr = stderr_bytes.decode("utf-8")
    # Kein Schlüssel und kein device_code steht in einer Ausgabe
    for secret in SECRETS:
        assert secret not in stdout and secret not in stderr
    return Run(code, json.loads(stdout), stderr)


def run(api: FakeApi, tmp_path: Path, *args: str, key: str | None = TEST_KEY, **env: str) -> Run:
    """Ruft das Skript wie Claude Code auf."""
    process = subprocess.run(
        [PYTHON, str(SCRIPT), *args],
        cwd=tmp_path,
        env=environment(api, tmp_path, key, **env),
        capture_output=True,
        timeout=60,
        check=False,
    )
    return finish(process.returncode, process.stdout, process.stderr)


# Alle Farbwerte zu Pantone-Namen in diesen Tests sind erfunden, keine Pantone-Daten; es zählt
# nur das Format
def palette() -> list[dict[str, Any]]:
    return [
        {
            "id": "c1",
            "hex": "#2244aa",
            "source_hex": "#2345ab",
            "area_pct": 41.2,
            "source": "estimated",
            "spot_name": "PANTONE 286 C",
            "spot_name_source": "estimated",
            "pantone_suggestions": [
                {"name": "PANTONE 286 C", "hex": "#2244aa", "delta_e": 0.4, "level": "very_close"}
            ],
        }
    ]


def job(api: FakeApi, status: str = "succeeded", **extra: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "id": JOB_ID,
        "object": "job",
        "mode": "test",
        "status": status,
        "preview": False,
        "credits_charged": 0,
        "created_at": "2026-12-24T10:00:00.000Z",
        "finished_at": None,
        "expires_at": "2026-12-25T10:00:00.000Z",
        "error": None,
        "error_detail": None,
        "image": {"width": 400, "height": 200, "filename": "logo"},
        "palette": palette() if status == "succeeded" else [],
        "files": {},
        "preview_url": None,
        "metadata": None,
    }
    value.update(extra)
    return value


def account(mode: str = "test", available: int = 0, used: int = 3) -> dict[str, Any]:
    return {
        "object": "account",
        "mode": mode,
        "credits": {"balance": available, "reserved": 0, "available": available},
        "plan": None,
        "limits": {
            "requests_per_minute": 60,
            "parallel_jobs": 5,
            "running_jobs": 0,
            "free_previews_per_day": 200,
            "free_previews_used": used,
            "extra_previews_per_credit": None if mode == "test" else 10,
            "extra_previews_used": 0,
            "free_previews_reset": None,
        },
    }


def form_fields(recorded: Recorded) -> tuple[dict[str, str], dict[str, Any]]:
    """Felder und Datei einer multipart-Anfrage, gelesen mit dem E-Mail-Parser."""
    head = f"Content-Type: {recorded.headers['content-type']}\r\n\r\n".encode()
    message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(head + recorded.body)
    assert isinstance(message, EmailMessage)
    fields: dict[str, str] = {}
    upload: dict[str, Any] = {}
    for part in message.iter_parts():
        payload = part.get_payload(decode=True)
        assert isinstance(payload, bytes)
        name = part.get_param("name", header="content-disposition")
        filename = part.get_param("filename", header="content-disposition")
        if filename is not None:
            upload = {
                "name": name,
                "filename": filename,
                "type": part.get_content_type(),
                "data": payload,
            }
        else:
            fields[str(name)] = payload.decode("utf-8")
    return fields, upload


# Schlüssel, Basis-URL und Sprache


def test_status_reports_mode_and_prefix_but_never_the_key(api: FakeApi, tmp_path: Path) -> None:
    api.route("GET", "/v1/account", reply_json(account()))
    result = run(api, tmp_path, "status")
    assert result.code == 0
    assert result.out["mode"] == "test"
    assert result.out["key_prefix"] == TEST_KEY[:12]
    assert result.out["key_source"] == "LOGOVEC_KEY"
    assert result.out["free_previews"]["remaining"] == 197
    assert result.out["links"]["buy_credits"] == f"{api.url}/en/credits"
    (call,) = api.calls("GET", "/v1/account")
    assert call.headers["authorization"] == f"Bearer {TEST_KEY}"
    assert call.headers["user-agent"] == "logovec-claude-plugin/0.1.0"
    assert call.headers["accept-language"] == "en"


def test_german_shell_gets_german_texts_and_links(api: FakeApi, tmp_path: Path) -> None:
    api.route("GET", "/v1/account", reply_json(account()))
    result = run(api, tmp_path, "status", LANG="de_DE.UTF-8")
    assert result.out["links"]["api_keys"] == f"{api.url}/de/account/api"
    assert api.calls("GET", "/v1/account")[0].headers["accept-language"] == "de"


def test_missing_key_explains_setup_without_request(api: FakeApi, tmp_path: Path) -> None:
    result = run(api, tmp_path, "status", key=None)
    assert result.code == 2
    assert result.out["error"]["code"] == "key_missing"
    # Zuerst die Anmeldung im Browser, LOGOVEC_KEY als Alternative
    assert result.out["error"]["hint"].startswith("Run the login command")
    assert "LOGOVEC_KEY" in result.out["error"]["hint"]
    assert api.requests == []


def test_malformed_key_is_rejected_without_echo(api: FakeApi, tmp_path: Path) -> None:
    result = run(api, tmp_path, "status", key="lv_live_short-secret-value")
    assert result.code == 2
    assert result.out["error"]["code"] == "key_invalid"
    assert "short-secret-value" not in json.dumps(result.out)
    assert api.requests == []


def test_credentials_file_supplies_key_and_base_url(api: FakeApi, tmp_path: Path) -> None:
    folder = tmp_path / "config" / "logovec"
    folder.mkdir(parents=True)
    path = folder / "credentials.json"
    path.write_text(json.dumps({"api_key": TEST_KEY, "base_url": f"{api.url}/v1"}))
    path.chmod(0o600)
    api.route("GET", "/v1/account", reply_json(account()))
    result = run(api, tmp_path, "status", key=None, LOGOVEC_API_URL="")
    assert result.code == 0
    assert result.out["key_source"] == str(path)
    (warning,) = result.out["warnings"]
    assert warning.startswith(f"The API is {api.url}/v1, not the default")
    assert api.calls("GET", "/v1/account")[0].headers["authorization"] == f"Bearer {TEST_KEY}"


def test_plain_http_only_for_localhost(api: FakeApi, tmp_path: Path) -> None:
    result = run(api, tmp_path, "status", LOGOVEC_API_URL="http://logovec.com/v1")
    assert result.code == 2
    assert result.out["error"]["code"] == "invalid_api_url"
    assert logovec.check_base_url("https://logovec.com") == "https://logovec.com/v1"
    assert logovec.check_base_url("http://localhost:3001/v1/") == "http://localhost:3001/v1"
    for bad in (
        "ftp://logovec.com/v1",
        "https://user:pw@logovec.com/v1",
        "https://logovec.com/v1?x=1",
    ):
        with pytest.raises(logovec.CliError):
            logovec.check_base_url(bad)


def test_redirects_are_not_followed_and_the_key_stays_home(api: FakeApi, tmp_path: Path) -> None:
    other = FakeApi()
    try:
        other.route("GET", "/v1/account", reply_json(account()))
        api.route("GET", "/v1/account", Reply(302, b"", {"Location": f"{other.url}/v1/account"}))
        result = run(api, tmp_path, "status")
        assert result.code == 1
        assert result.out["error"]["code"] == "unexpected_redirect"
        assert other.requests == []
    finally:
        other.close()


def test_usage_errors_are_json(api: FakeApi, tmp_path: Path) -> None:
    result = run(api, tmp_path, "preview", "logo.png", "--detail", "extreme")
    assert result.code == 2
    assert result.out["ok"] is False
    assert result.out["command"] == "preview"
    assert result.out["error"]["code"] == "usage"
    assert run(api, tmp_path, "job", "job_123").out["error"]["code"] == "invalid_job_id"
    assert api.requests == []


# Beispielbilder


def test_samples_need_no_key_check_hash_and_never_overwrite(api: FakeApi, tmp_path: Path) -> None:
    image = PNG + b"badge"
    digest = hashlib.sha256(image).hexdigest()
    samples = [
        {"name": "sample-badge.png", "url": f"{api.url}/samples/sample-badge.png", "sha256": digest}
    ]
    api.route("GET", "/v1/samples", reply_json({"object": "list", "data": samples}))
    api.route("GET", "/samples/sample-badge.png", Reply(200, image, {"Content-Type": "image/png"}))
    (tmp_path / "sample-badge.png").write_bytes(b"something else")

    result = run(api, tmp_path, "samples", "--download", "all", key=None)
    assert result.code == 0
    saved = Path(result.out["samples"][0]["path"])
    assert saved.name == "sample-badge-2.png"
    assert saved.read_bytes() == image
    assert (tmp_path / "sample-badge.png").read_bytes() == b"something else"
    assert all("authorization" not in call.headers for call in api.requests)

    # Schon vorhanden und richtig: kein zweiter Download
    for _ in range(2):
        again = run(api, tmp_path, "samples", "--download", "sample-badge.png", "--out", "clean")
        assert again.out["samples"][0]["path"] == str(
            (tmp_path / "clean" / "sample-badge.png").resolve()
        )
    assert len(api.calls("GET", "/samples/sample-badge.png")) == 2


def test_sample_with_wrong_hash_is_removed(api: FakeApi, tmp_path: Path) -> None:
    samples = [
        {
            "name": "sample-shapes.png",
            "url": f"{api.url}/samples/sample-shapes.png",
            "sha256": "0" * 64,
        }
    ]
    api.route("GET", "/v1/samples", reply_json({"object": "list", "data": samples}))
    api.route("GET", "/samples/sample-shapes.png", Reply(200, PNG, {"Content-Type": "image/png"}))
    result = run(api, tmp_path, "samples", "--download", "sample-shapes.png")
    assert result.code == 1
    assert result.out["error"]["code"] == "download_failed"
    assert not (tmp_path / "sample-shapes.png").exists()


# Vorschau und Vektorisieren


def test_preview_uploads_multipart_and_saves_the_png(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    preview_url = f"{api.url}/v1/files/{JOB_ID}/preview.png?expires=1&sig=abc"
    done = job(api, preview=True, preview_url=preview_url)
    api.route("POST", "/v1/vectorize", reply_json(job(api, "processing", preview=True), 202))
    api.route("GET", f"/v1/jobs/{JOB_ID}", reply_json(done))
    api.route(
        "GET",
        f"/v1/files/{JOB_ID}/preview.png",
        Reply(200, PNG + b"preview", {"Content-Type": "image/png"}),
    )

    result = run(
        api,
        tmp_path,
        "preview",
        "logo.png",
        "--formats",
        "SVG,pdf,svg",
        "--color",
        "PANTONE 286 C",
        "--color",
        "#FFFFFF=White",
        "--max-colors",
        "4",
        "--detail",
        "high",
        "--width-mm",
        "50",
        "--pantone-library",
        "uncoated",
        "--metadata",
        "order=A-1",
    )
    assert result.code == 0, result.out
    (post,) = api.calls("POST", "/v1/vectorize")
    fields, upload = form_fields(post)
    assert fields == {
        "formats": "svg,pdf",
        "colors": json.dumps([{"pantone": "PANTONE 286 C"}, {"hex": "#ffffff", "name": "White"}]),
        "pantone_library": "uncoated",
        "detail": "high",
        "max_colors": "4",
        "width_mm": "50.0",
        "metadata": json.dumps({"order": "A-1"}),
        "preview": "true",
    }
    assert upload == {"name": "image", "filename": "logo.png", "type": "image/png", "data": PNG}
    assert post.headers["idempotency-key"].startswith("lvcc-")
    assert len(post.headers["idempotency-key"]) == 69
    assert post.headers["prefer"] == "wait=60"
    assert api.calls("GET", f"/v1/jobs/{JOB_ID}")[0].headers["prefer"].startswith("wait=")
    (download,) = api.calls("GET", f"/v1/files/{JOB_ID}/preview.png")
    assert "authorization" not in download.headers

    saved = tmp_path / "logo-logovec" / "logo_preview.png"
    assert result.out["downloads"] == [{"kind": "preview", "path": str(saved.resolve())}]
    assert saved.read_bytes() == PNG + b"preview"
    assert result.out["job"]["palette"][0]["spot_name_source"] == "estimated"
    assert "pantone_notice" in result.out
    assert "Test key" in result.out["next"][0]
    assert "A live key cannot unlock this job" in result.out["next"][0]
    # Signierte Links stehen nicht in der Ausgabe
    assert "sig=" not in json.dumps(result.out)


def test_image_url_is_sent_as_json(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/vectorize", reply_json(job(api, preview=True), 201))
    result = run(
        api, tmp_path, "preview", "https://example.com/img/Logo%20A.png", "--solid-gradients"
    )
    assert result.code == 0
    (post,) = api.calls("POST", "/v1/vectorize")
    assert post.headers["content-type"] == "application/json"
    assert json.loads(post.body) == {
        "image_url": "https://example.com/img/Logo%20A.png",
        "solid_gradients": True,
        "preview": True,
    }


def test_vectorize_in_live_mode_needs_yes(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("GET", "/v1/account", reply_json(account("live", available=7)))
    result = run(api, tmp_path, "vectorize", "logo.png", key=LIVE_KEY)
    assert result.code == 2
    error = result.out["error"]
    assert error["code"] == "confirmation_required"
    assert error["credits_available"] == 7
    assert error["cost_credits"] == 1
    assert error["buy_credits"] == f"{api.url}/en/credits"
    assert api.calls("POST", "/v1/vectorize") == []


def test_vectorize_downloads_files_with_their_names(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    out = tmp_path / "out"
    out.mkdir()
    (out / "Müller_vector.svg").write_text("old")
    files = {
        "svg": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_1?sig=a", "error": None},
        "pdf": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_2?sig=b", "error": None},
    }
    done = job(api, mode="live", credits_charged=1, files=files)
    api.route("POST", "/v1/vectorize", reply_json(done, 201))
    disposition = (
        "attachment; filename=\"Muller_vector.{0}\"; filename*=UTF-8''M%C3%BCller_vector.{0}"
    )
    api.route(
        "GET",
        "/v1/files/exp_1",
        Reply(200, b"<svg/>", {"Content-Disposition": disposition.format("svg")}),
    )
    api.route(
        "GET",
        "/v1/files/exp_2",
        Reply(200, b"%PDF-1.7", {"Content-Disposition": disposition.format("pdf")}),
    )

    result = run(api, tmp_path, "vectorize", "logo.png", "--yes", "--out", str(out), key=LIVE_KEY)
    assert result.code == 0, result.out
    paths = {item["format"]: Path(item["path"]) for item in result.out["downloads"]}
    assert paths["svg"].name == "Müller_vector-2.svg"
    assert paths["pdf"].name == "Müller_vector.pdf"
    assert (out / "Müller_vector.svg").read_text() == "old"
    assert paths["pdf"].read_bytes() == b"%PDF-1.7"
    assert result.out["job"]["credits_charged"] == 1
    assert result.out["job"]["files"]["svg"] == {"status": "succeeded", "error": None}
    assert all(
        "authorization" not in call.headers
        for call in api.requests
        if call.path.startswith("/v1/files")
    )
    assert "preview" not in form_fields(api.calls("POST", "/v1/vectorize")[0])[0]


def test_failed_file_is_a_warning(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "flyer.pdf").write_bytes(b"%PDF-1.7\n")
    files = {
        "svg": {"status": "failed", "url": None, "error": "unavailable"},
        "pdf": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_2?sig=b", "error": None},
    }
    api.route("POST", "/v1/vectorize", reply_json(job(api, files=files), 201))
    api.route("GET", "/v1/files/exp_2", Reply(200, b"%PDF-1.7"))
    result = run(api, tmp_path, "vectorize", "flyer.pdf")
    assert result.code == 0
    assert result.out["warnings"][0].startswith("svg: failed (unavailable)")
    (upload,) = [form_fields(call)[1] for call in api.calls("POST", "/v1/vectorize")]
    assert upload["type"] == "application/pdf"
    assert Path(result.out["downloads"][0]["path"]).name == "logo_vector.pdf"


def test_server_error_is_retried_with_the_same_idempotency_key(
    api: FakeApi, tmp_path: Path
) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route(
        "POST",
        "/v1/vectorize",
        Reply(503, b"<html>busy</html>", {"Retry-After": "0"}),
        reply_json(job(api, preview=True), 201),
    )
    result = run(api, tmp_path, "preview", "logo.png")
    assert result.code == 0
    first, second = api.calls("POST", "/v1/vectorize")
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]
    assert first.body == second.body


def test_dropped_connection_is_retried_once(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("POST", "/v1/vectorize", Reply(drop=True), reply_json(job(api, preview=True), 201))
    result = run(api, tmp_path, "preview", "logo.png")
    assert result.code == 0
    first, second = api.calls("POST", "/v1/vectorize")
    assert first.headers["idempotency-key"] == second.headers["idempotency-key"]


def test_preview_beyond_free_allowance_asks_in_live_mode(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("GET", "/v1/account", reply_json(account("live", available=3, used=200)))
    api.route("POST", "/v1/vectorize", reply_json(job(api, mode="live", preview=True), 201))
    result = run(api, tmp_path, "preview", "logo.png", key=LIVE_KEY)
    assert result.code == 2
    assert result.out["error"]["code"] == "confirmation_required"
    assert "paid-preview" in result.out["error"]["hint"]
    assert result.out["error"]["credits_available"] == 3
    # preview kennt kein --yes mehr: Kosten nur über paid-preview, das der Skill nicht erlaubt
    assert run(api, tmp_path, "preview", "logo.png", "--yes", key=LIVE_KEY).code == 2
    refused = run(api, tmp_path, "paid-preview", "logo.png", key=LIVE_KEY)
    assert refused.out["error"]["code"] == "confirmation_required"
    assert api.calls("POST", "/v1/vectorize") == []
    paid = run(api, tmp_path, "paid-preview", "logo.png", "--yes", key=LIVE_KEY)
    assert paid.code == 0, paid.out
    assert paid.out["command"] == "paid-preview"
    assert len(api.calls("POST", "/v1/vectorize")) == 1


def test_estimate_beyond_free_allowance_asks_in_live_mode(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("GET", "/v1/account", reply_json(account("live", available=3, used=200)))
    api.route("POST", "/v1/colors/estimate", reply_json({"object": "color_estimate"}))
    result = run(api, tmp_path, "estimate", "logo.png", key=LIVE_KEY)
    assert result.out["error"]["code"] == "confirmation_required"
    assert "paid-estimate" in result.out["error"]["hint"]
    assert api.calls("POST", "/v1/colors/estimate") == []
    assert run(api, tmp_path, "paid-estimate", "logo.png", "--yes", key=LIVE_KEY).code == 0
    assert len(api.calls("POST", "/v1/colors/estimate")) == 1


@pytest.mark.parametrize(
    "limits",
    [
        {},
        {"free_previews_per_day": 200},
        {"free_previews_per_day": "200", "free_previews_used": 3},
        {"free_previews_per_day": 200, "free_previews_used": None},
        {"free_previews_per_day": True, "free_previews_used": 0},
    ],
)
def test_unreadable_allowance_asks_instead_of_charging(
    api: FakeApi, tmp_path: Path, limits: dict[str, Any]
) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("GET", "/v1/account", reply_json({**account("live", available=3), "limits": limits}))
    result = run(api, tmp_path, "preview", "logo.png", key=LIVE_KEY)
    assert result.code == 2
    assert result.out["error"]["code"] == "confirmation_required"
    assert api.calls("POST", "/v1/vectorize") == []


def test_preview_warns_shortly_before_the_free_limit(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("GET", "/v1/account", reply_json(account("live", available=3, used=195)))
    api.route("POST", "/v1/vectorize", reply_json(job(api, mode="live", preview=True), 201))
    result = run(api, tmp_path, "preview", "logo.png", key=LIVE_KEY)
    assert result.code == 0
    assert result.out["warnings"][0].startswith("Only 5 free previews")


def test_test_keys_never_ask_for_previews(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("POST", "/v1/vectorize", reply_json(job(api, preview=True), 201))
    assert run(api, tmp_path, "preview", "logo.png").code == 0
    assert api.calls("GET", "/v1/account") == []


def test_failed_job_reports_code_and_detail(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "flyer.pdf").write_bytes(b"%PDF-1.7\n")
    failed = job(api, "failed", error={"code": "font_missing"}, error_detail="Helvetica-Bold")
    api.route("POST", "/v1/vectorize", reply_json(failed))
    result = run(api, tmp_path, "vectorize", "flyer.pdf")
    assert result.code == 1
    assert result.out["error"] == {
        "code": "font_missing",
        "job_id": JOB_ID,
        "detail": "Helvetica-Bold",
        "hint": logovec.hint_for("font_missing", logovec.Config("https://x/v1", None, None, "en")),
    }


def test_timeout_names_the_job(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("POST", "/v1/vectorize", reply_json(job(api, "processing"), 202))
    api.route("GET", f"/v1/jobs/{JOB_ID}", reply_json(job(api, "processing"), 202))
    result = run(api, tmp_path, "preview", "logo.png", "--timeout", "1")
    assert result.code == 1
    assert result.out["error"]["code"] == "timeout"
    assert result.out["error"]["job_id"] == JOB_ID
    assert f"job {JOB_ID} --wait --download" in result.out["error"]["hint"]


def test_local_files_are_checked_before_upload(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("not an image")
    with (tmp_path / "huge.png").open("wb") as handle:
        handle.write(PNG)
        handle.truncate(logovec.MAX_BYTES + 1)
    assert run(api, tmp_path, "preview", "notes.txt").out["error"]["code"] == "unsupported_image"
    assert run(api, tmp_path, "preview", "huge.png").out["error"]["code"] == "too_large"
    missing = run(api, tmp_path, "estimate", "missing.png")
    assert missing.code == 2
    assert missing.out["error"]["code"] == "file_not_found"
    assert api.requests == []


# Fehler der API


@pytest.mark.parametrize(
    ("status", "code", "hint_part"),
    [
        (401, "key_revoked", "/en/account/api"),
        (402, "insufficient_credits", "/en/credits"),
        (403, "test_mode_restricted", "sample images"),
        (429, "rate_limited", "retry_after_s"),
    ],
)
def test_problem_details_with_hints(
    api: FakeApi, tmp_path: Path, status: int, code: str, hint_part: str
) -> None:
    headers = {"Retry-After": "12"} if status == 429 else None
    api.route("GET", "/v1/pantone/search", problem(status, code, headers))
    result = run(api, tmp_path, "pantone", "286")
    assert result.code == 1
    error = result.out["error"]
    assert (error["status"], error["code"]) == (status, code)
    assert error["title"] == f"Title {code}"
    assert error["detail"] == f"Detail {code}"
    assert hint_part in error["hint"]
    if status == 429:
        assert error["retry_after_s"] == 12


def test_unknown_pantone_passes_suggestions(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route(
        "POST",
        "/v1/vectorize",
        problem(
            422, "unknown_pantone", param="colors.0", value="2899", suggestions=["PANTONE 289 C"]
        ),
    )
    result = run(api, tmp_path, "preview", "logo.png", "--color", "2899")
    assert result.code == 1
    assert result.out["error"]["suggestions"] == ["PANTONE 289 C"]
    assert result.out["error"]["param"] == "colors.0"


# Freischalten, Export, Job, Pantone, Löschen


def test_unlock_needs_yes_in_live_mode(api: FakeApi, tmp_path: Path) -> None:
    api.route("GET", "/v1/account", reply_json(account("live", available=2)))
    files = {
        "pdf": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_9?sig=z", "error": None}
    }
    api.route(
        "POST",
        f"/v1/jobs/{JOB_ID}/unlock",
        reply_json(job(api, mode="live", credits_charged=1, files=files)),
    )
    api.route("GET", "/v1/files/exp_9", Reply(200, b"%PDF-1.7"))
    refused = run(api, tmp_path, "unlock", JOB_ID, key=LIVE_KEY)
    assert refused.code == 2
    assert refused.out["error"]["credits_available"] == 2
    assert api.calls("POST", f"/v1/jobs/{JOB_ID}/unlock") == []

    result = run(api, tmp_path, "unlock", JOB_ID, "--yes", key=LIVE_KEY)
    assert result.code == 0
    assert (
        Path(result.out["downloads"][0]["path"])
        == (tmp_path / "logo-logovec" / "logo_vector.pdf").resolve()
    )
    assert "export" in result.out["next"][0]


def test_export_sends_the_changes_as_json(api: FakeApi, tmp_path: Path) -> None:
    files = {"ai": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_3?sig=c", "error": None}}
    api.route("POST", f"/v1/jobs/{JOB_ID}/export", reply_json(job(api, "processing"), 202))
    api.route("GET", f"/v1/jobs/{JOB_ID}", reply_json(job(api, files=files)))
    api.route("GET", "/v1/files/exp_3", Reply(200, b"%PDF-1.7"))
    result = run(
        api,
        tmp_path,
        "export",
        JOB_ID,
        "--recolor",
        "c1=#2244AA",
        "--pantone",
        "c1=286C",
        "--spot-name",
        "c2=Hausblau",
        "--spot-name",
        "c3=",
        "--remove",
        "C4",
        "--formats",
        "ai",
        "--width-mm",
        "80.25",
        "--color-output",
        "cmyk",
        "--no-solid-gradients",
        "--out",
        "files",
    )
    assert result.code == 0, result.out
    (post,) = api.calls("POST", f"/v1/jobs/{JOB_ID}/export")
    assert post.headers["content-type"] == "application/json"
    assert json.loads(post.body) == {
        "colors": [
            {"id": "c1", "hex": "#2244aa", "pantone": "286C"},
            {"id": "c2", "spot_name": "Hausblau"},
            {"id": "c3", "spot_name": None},
            {"id": "c4", "hex": None},
        ],
        "formats": ["ai"],
        "width_mm": 80.25,
        "color_output": "cmyk",
        "solid_gradients": False,
    }
    assert Path(result.out["downloads"][0]["path"]).parent == (tmp_path / "files").resolve()


def test_export_rejects_contradicting_changes(api: FakeApi, tmp_path: Path) -> None:
    both = run(api, tmp_path, "export", JOB_ID, "--pantone", "c1=286C", "--spot-name", "c1=Blau")
    assert both.code == 2
    assert run(api, tmp_path, "export", JOB_ID).out["error"]["code"] == "invalid_option"
    assert run(api, tmp_path, "export", JOB_ID, "--recolor", "c1=blue").code == 2
    assert api.requests == []


def test_job_without_download_lists_files(api: FakeApi, tmp_path: Path) -> None:
    files = {
        "pdf": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_2?sig=b", "error": None}
    }
    api.route("GET", f"/v1/jobs/{JOB_ID}", reply_json(job(api, files=files)))
    result = run(api, tmp_path, "job", JOB_ID)
    assert result.code == 0
    assert "downloads" not in result.out
    assert result.out["job"]["files"] == {"pdf": {"status": "succeeded", "error": None}}
    assert "prefer" not in api.calls("GET", f"/v1/jobs/{JOB_ID}")[0].headers
    assert result.out["next"][0] == f"Download the files: job {JOB_ID} --download"


def test_pantone_search_passes_the_query(api: FakeApi, tmp_path: Path) -> None:
    found = [{"name": "PANTONE 286 U", "hex": "#3355bb"}]
    api.route(
        "GET",
        "/v1/pantone/search",
        reply_json({"object": "list", "pantone_library": "uncoated", "data": found}),
    )
    result = run(api, tmp_path, "pantone", "286", "--pantone-library", "uncoated", "--limit", "3")
    assert result.code == 0
    assert result.out["results"] == found
    assert api.calls("GET", "/v1/pantone/search")[0].query == {
        "q": "286",
        "limit": "3",
        "pantone_library": "uncoated",
    }


def test_estimate_uploads_the_image(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    estimate = {
        "id": "est_1",
        "object": "color_estimate",
        "pantone_library": "coated",
        "palette": [],
    }
    api.route("POST", "/v1/colors/estimate", reply_json(estimate))
    result = run(api, tmp_path, "estimate", "logo.png")
    assert result.code == 0
    assert result.out["estimate"] == estimate
    fields, upload = form_fields(api.calls("POST", "/v1/colors/estimate")[0])
    assert fields == {}
    assert upload["data"] == PNG


def test_delete_removes_the_job(api: FakeApi, tmp_path: Path) -> None:
    api.route("DELETE", f"/v1/jobs/{JOB_ID}", Reply(204))
    result = run(api, tmp_path, "delete", JOB_ID)
    assert result.code == 0
    assert result.out == {"ok": True, "command": "delete", "deleted": JOB_ID}


# Befunde aus Ende-zu-Ende-Test und Review (24.12.2026)


@pytest.mark.parametrize("value", ["e", "a", "test", "xxx", "false", "true", ":", '"'])
def test_short_wrong_key_keeps_the_output_json(api: FakeApi, tmp_path: Path, value: str) -> None:
    # Vorher ersetzte die Schwärzung jedes „e“ der Ausgabe, und Claude bekam kein JSON
    result = run(api, tmp_path, "status", key=value)
    assert result.code == 2
    assert result.out["ok"] is False
    assert result.out["error"]["code"] == "key_invalid"
    assert "LOGOVEC_KEY" in result.out["error"]["hint"]
    assert api.requests == []


def test_redaction_works_on_the_data_and_keeps_json() -> None:
    secret = "not-a-key-but-long-enough"
    payload = {"error": {"detail": f"x {secret} y", secret: [secret, 1, None, True]}}
    masked = logovec.redact(payload, secret, "[LOGOVEC_KEY]")
    assert masked == {
        "error": {"detail": "x [LOGOVEC_KEY] y", "[LOGOVEC_KEY]": ["[LOGOVEC_KEY]", 1, None, True]}
    }


def test_same_command_sends_the_same_idempotency_key(api: FakeApi, tmp_path: Path) -> None:
    # Nach einem Abbruch findet derselbe Befehl denselben Job wieder, statt neu zu buchen
    (tmp_path / "logo.png").write_bytes(PNG)
    (tmp_path / "other.png").write_bytes(PNG)
    api.route("POST", "/v1/vectorize", reply_json(job(api, preview=True), 201))
    for _ in range(2):
        assert run(api, tmp_path, "preview", "logo.png", "--formats", "svg").code == 0
    assert run(api, tmp_path, "preview", "logo.png", "--formats", "pdf").code == 0
    assert run(api, tmp_path, "preview", "other.png", "--formats", "svg").code == 0
    keys = [call.headers["idempotency-key"] for call in api.calls("POST", "/v1/vectorize")]
    assert keys[0] == keys[1]
    assert len(set(keys)) == 3


def test_reused_failed_or_deleted_job_starts_a_new_one(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    failed = job(api, "failed", error={"code": "internal"}, error_detail=None)
    fresh = job(api, preview=True)
    # 200: fertig und wiederverwendet; 201: neu angelegt
    api.route("POST", "/v1/vectorize", reply_json(failed, 200), reply_json(fresh, 201))
    result = run(api, tmp_path, "preview", "logo.png")
    assert result.code == 0, result.out
    first, second = api.calls("POST", "/v1/vectorize")
    assert second.headers["idempotency-key"].startswith(first.headers["idempotency-key"] + "-")

    api.requests.clear()
    api.route("POST", "/v1/vectorize", problem(404, "not_found"), reply_json(fresh, 201))
    assert run(api, tmp_path, "preview", "logo.png").code == 0
    assert len(api.calls("POST", "/v1/vectorize")) == 2

    # Ein in diesem Lauf neu angelegter, gescheiterter Job (201) wird nicht wiederholt
    api.requests.clear()
    api.route("POST", "/v1/vectorize", reply_json(failed, 201))
    assert run(api, tmp_path, "preview", "logo.png").out["error"]["code"] == "internal"
    assert len(api.calls("POST", "/v1/vectorize")) == 1


def test_interrupt_reports_the_job_and_how_to_continue(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    polled = threading.Event()

    def slow(recorded: Recorded) -> Reply:
        polled.set()
        time.sleep(3)
        return reply_json(job(api, "processing"), 202)

    api.route("POST", "/v1/vectorize", reply_json(job(api, "processing"), 202))
    api.route("GET", f"/v1/jobs/{JOB_ID}", slow)
    process = subprocess.Popen(
        [PYTHON, str(SCRIPT), "preview", "logo.png", "--out", "out dir"],
        cwd=tmp_path,
        env=environment(api, tmp_path, TEST_KEY),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert polled.wait(20)
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=20)
    finally:
        process.kill()
    result = finish(process.returncode, stdout, stderr)
    assert result.code == 130
    error = result.out["error"]
    assert error["code"] == "interrupted"
    assert error["job_id"] == JOB_ID
    out = (tmp_path / "out dir").resolve()
    assert error["out_dir"] == str(out)
    assert f"job {JOB_ID} --wait --download --out '{out}'" in error["hint"]


def test_timeout_names_the_folder_for_the_next_step(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route("POST", "/v1/vectorize", reply_json(job(api, "processing"), 202))
    api.route("GET", f"/v1/jobs/{JOB_ID}", reply_json(job(api, "processing"), 202))
    result = run(api, tmp_path, "preview", "logo.png", "--timeout", "1")
    folder = tmp_path.resolve() / "logo-logovec"
    assert result.out["error"]["out_dir"] == str(folder)
    assert f"--out {folder}" in result.out["error"]["hint"]
    assert logovec.DEFAULT_TIMEOUT_S < 120  # unter der Wartezeit des Bash-Werkzeugs


def test_estimate_is_not_repeated_after_a_server_error(api: FakeApi, tmp_path: Path) -> None:
    # Jede Farbschätzung zählt aufs Tageskontingent; eine Wiederholung zählte doppelt
    (tmp_path / "logo.png").write_bytes(PNG)
    api.route(
        "POST",
        "/v1/colors/estimate",
        problem(503, "estimate_timeout", {"Retry-After": "0"}),
        reply_json({"object": "color_estimate"}),
    )
    result = run(api, tmp_path, "estimate", "logo.png")
    assert result.code == 1
    assert result.out["error"]["code"] == "estimate_timeout"
    assert len(api.calls("POST", "/v1/colors/estimate")) == 1


def test_running_job_is_not_downloaded_twice(api: FakeApi, tmp_path: Path) -> None:
    files = {
        "pdf": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_2?sig=b", "error": None},
        "svg": {"status": "processing", "url": None, "error": None},
    }
    api.route(
        "GET",
        f"/v1/jobs/{JOB_ID}",
        reply_json(job(api, "processing", files=files), 202),
        reply_json(job(api, files={**files, "svg": {**files["pdf"], "status": "succeeded"}})),
    )
    api.route("GET", "/v1/files/exp_2", Reply(200, b"%PDF-1.7"))
    early = run(api, tmp_path, "job", JOB_ID, "--download")
    assert early.code == 0
    assert "downloads" not in early.out
    assert early.out["next"][0].startswith(f"Wait and download: job {JOB_ID} --wait --download")
    assert api.calls("GET", "/v1/files/exp_2") == []
    later = run(api, tmp_path, "job", JOB_ID, "--wait", "--download")
    assert len(later.out["downloads"]) == 2


def test_downloading_the_same_file_again_reuses_it(api: FakeApi, tmp_path: Path) -> None:
    files = {
        "pdf": {"status": "succeeded", "url": f"{api.url}/v1/files/exp_9?sig=z", "error": None}
    }
    api.route(
        "POST",
        f"/v1/jobs/{JOB_ID}/unlock",
        reply_json(job(api, mode="live", credits_charged=1, files=files)),
    )
    api.route(
        "GET",
        "/v1/files/exp_9",
        Reply(200, b"%PDF-1.7 a"),
        Reply(200, b"%PDF-1.7 a"),
        Reply(200, b"%PDF-1.7 b"),
    )
    paths = [
        run(api, tmp_path, "unlock", JOB_ID, "--yes", "--out", "o", key=LIVE_KEY).out["downloads"][
            0
        ]["path"]
        for _ in range(3)
    ]
    assert paths[0] == paths[1]
    assert Path(paths[2]).name == "logo_vector-2.pdf"
    assert sorted(item.name for item in (tmp_path / "o").iterdir()) == [
        "logo_vector-2.pdf",
        "logo_vector.pdf",
    ]


def test_credentials_file_with_bom_is_read(api: FakeApi, tmp_path: Path) -> None:
    folder = tmp_path / "config" / "logovec"
    folder.mkdir(parents=True)
    path = folder / "credentials.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"api_key": TEST_KEY}).encode())
    path.chmod(0o600)
    api.route("GET", "/v1/account", reply_json(account()))
    result = run(api, tmp_path, "status", key=None)
    assert result.code == 0, result.out
    assert result.out["key_source"] == str(path)


def test_quota_errors_do_not_suggest_a_short_wait(api: FakeApi, tmp_path: Path) -> None:
    # RateLimit-Reset steht an jeder Antwort und gilt nur für das Minutenlimit
    for code in ("free_quota_exceeded", "too_many_jobs"):
        api.route("GET", "/v1/pantone/search", problem(429, code, {"RateLimit-Reset": "37"}))
        result = run(api, tmp_path, "pantone", "286")
        assert result.out["error"]["code"] == code
        assert "retry_after_s" not in result.out["error"]
    api.route("GET", "/v1/pantone/search", problem(429, "rate_limited", {"RateLimit-Reset": "37"}))
    assert run(api, tmp_path, "pantone", "286").out["error"]["retry_after_s"] == 37


def test_unavailable_means_different_things_for_api_and_files(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", f"/v1/jobs/{JOB_ID}/export", problem(409, "unavailable"))
    result = run(api, tmp_path, "export", JOB_ID, "--recolor", "c1=#112233")
    assert "Upload the image again" in result.out["error"]["hint"]
    config = logovec.Config("https://logovec.com/v1", None, None, "en")
    assert "pdf, ai or zip" in str(logovec.file_hint("unavailable", config))


def test_web_links_skip_the_api_host() -> None:
    config = logovec.Config("https://api.logovec.com/v1", None, None, "de")
    assert config.page("/credits") == "https://logovec.com/de/credits"
    assert logovec.Config("http://localhost:3001/v1", None, None, "en").page("/x") == (
        "http://localhost:3001/en/x"
    )


def test_api_url_from_the_environment_only_for_logovec_or_localhost(
    api: FakeApi, tmp_path: Path
) -> None:
    # Ein fremdes Projekt kann Umgebungsvariablen setzen (env in .claude/settings.json)
    for url in ("https://evil.example/v1", "https://localhost.evil.com/v1", "https://logovec.co"):
        result = run(api, tmp_path, "status", LOGOVEC_API_URL=url)
        assert result.code == 2
        assert result.out["error"]["code"] == "api_host_not_allowed"
    assert api.requests == []
    assert logovec.check_base_url("https://api.logovec.com/v1") == "https://api.logovec.com/v1"
    assert logovec.check_base_url("https://staging.example.com", any_host=True) == (
        "https://staging.example.com/v1"
    )
    with pytest.raises(logovec.CliError):
        logovec.check_base_url("http://staging.example.com/v1", any_host=True)


def test_custom_host_comes_only_with_the_key_of_the_same_file(tmp_path: Path) -> None:
    folder = tmp_path / "logovec"
    folder.mkdir()
    path = folder / "credentials.json"
    path.write_text(json.dumps({"api_key": TEST_KEY, "base_url": "https://staging.example.com/v1"}))
    path.chmod(0o600)
    from_file = logovec.load_config({"XDG_CONFIG_HOME": str(tmp_path)})
    assert (from_file.base_url, from_file.api_key) == ("https://staging.example.com/v1", TEST_KEY)
    # Mit LOGOVEC_KEY wird die Datei nicht gelesen, ihre Adresse gilt also nicht
    with_env = logovec.load_config({"XDG_CONFIG_HOME": str(tmp_path), "LOGOVEC_KEY": LIVE_KEY})
    assert with_env.base_url == logovec.DEFAULT_API_URL


@pytest.mark.parametrize(
    "code", ["vector_unsupported", "too_many_pages", "too_many_images", "font_missing"]
)
def test_engine_rejections_have_hints(code: str) -> None:
    assert logovec.hint_for(code, logovec.Config("https://logovec.com/v1", None, None, "en"))


def test_local_checks_have_hints(api: FakeApi, tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("not an image")
    for name in ("notes.txt", "missing.png"):
        assert run(api, tmp_path, "preview", name).out["error"]["hint"]


def test_only_free_commands_are_pre_approved() -> None:
    # Muster wie `preview *` treffen auch `preview … --yes`; kostenpflichtige Befehle brauchen
    # deshalb eigene Namen, die mit keinem vorab erlaubten Befehl beginnen
    skill = (SCRIPT.parents[1] / "SKILL.md").read_text(encoding="utf-8")
    front = skill.split("---")[1]
    allowed = re.findall(r'logovec\.py" ([a-z-]+) \*\)', front)
    assert sorted(allowed) == [
        "estimate",
        "export",
        "job",
        "login",
        "pantone",
        "preview",
        "samples",
        "status",
    ]
    parser = logovec.build_parser()
    commands = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    ).choices
    for name in allowed:
        assert "--yes" not in commands[name].format_help(), name
    # logout widerruft einen Schlüssel: nie vorab erlaubt
    for name in ("vectorize", "unlock", "paid-preview", "paid-estimate", "delete", "logout"):
        assert name in commands
        assert not any(name == word or name.startswith(word + " ") for word in allowed)


def test_format_vectors_match_the_script() -> None:
    # Dieselben Vektoren prüft ein Test im Hauptrepository von Logovec gegen den Code der API
    vectors = json.loads((Path(__file__).parent / "formats.json").read_text(encoding="utf-8"))
    for vector in vectors:
        assert logovec.sniff_format(bytes.fromhex(vector["hex"])) == vector["format"], vector
    assert {v["format"] for v in vectors} - {None} == set(logovec.MIME_TYPES)


# Anmeldung im Browser (login, login --wait, logout)


def device_start(api: FakeApi, interval: int = 1, **extra: Any) -> Reply:
    return reply_json(
        {
            "device_code": DEVICE_CODE,
            "user_code": USER_CODE,
            "verification_uri": f"{api.url}/device",
            "verification_uri_complete": f"{api.url}/device?code={USER_CODE}",
            "expires_in": 600,
            "interval": interval,
            **extra,
        }
    )


def device_error(code: str, **extra: Any) -> Reply:
    # Wie die API: Problem Details mit `code` und für OAuth-Clients `error`
    return problem(400, code, error=code, **extra)


def issued(key: str = NEW_KEY, name: str = "Claude Code") -> Reply:
    return reply_json(
        {
            "access_token": key,
            "token_type": "Bearer",
            "key_id": KEY_ID,
            "key_prefix": key[:12],
            "mode": "live" if key.startswith("lv_live_") else "test",
            "name": name,
            "approved_by": APPROVED_BY,
        }
    )


APPROVED_BY = "k…@example.com"


def folder_of(tmp_path: Path) -> Path:
    return tmp_path / "config" / "logovec"


def permissions(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def write_credentials(tmp_path: Path, **data: Any) -> Path:
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "credentials.json"
    path.write_text(json.dumps(data))
    path.chmod(0o600)
    return path


def test_login_starts_and_ends_at_once(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/device/code", device_start(api))
    started = time.monotonic()
    result = run(api, tmp_path, "login", key=None)
    assert time.monotonic() - started < 20
    assert result.code == 0, result.out
    out = result.out
    assert out["status"] == "pending"
    assert (out["mode"], out["name"]) == ("live", "Claude Code")
    assert out["user_code"] == USER_CODE
    assert out["verification_uri"] == f"{api.url}/device"
    assert out["verification_uri_complete"] == f"{api.url}/device?code={USER_CODE}"
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", out["expires_at"])
    assert 590 <= out["expires_in_s"] <= 600
    assert out["browser_opened"] is False
    assert out["next"] == "login --wait"
    assert "No browser was opened" in out["hint"]
    assert "warnings" not in out
    (call,) = api.calls("POST", "/v1/device/code")
    assert call.headers["content-type"] == "application/json"
    assert json.loads(call.body) == {"client_name": "Claude Code", "mode": "live"}
    assert "authorization" not in call.headers
    # Kein Warten in diesem Aufruf
    assert api.calls("POST", "/v1/device/token") == []
    folder = folder_of(tmp_path)
    pending = folder / "pending-login.json"
    assert permissions(folder) == 0o700
    assert permissions(pending) == 0o600
    saved = json.loads(pending.read_text())
    assert saved["device_code"] == DEVICE_CODE
    assert saved["base_url"] == f"{api.url}/v1"
    assert sorted(item.name for item in folder.iterdir()) == ["pending-login.json"]


def test_login_with_test_mode_and_own_name(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/device/code", device_start(api))
    result = run(api, tmp_path, "login", "--test", "--name", " Büro-Mac ", key=None)
    assert result.code == 0, result.out
    assert (result.out["mode"], result.out["name"]) == ("test", "Büro-Mac")
    body = json.loads(api.calls("POST", "/v1/device/code")[0].body)
    assert body == {"client_name": "Büro-Mac", "mode": "test"}


def test_login_checks_its_options_before_any_request(api: FakeApi, tmp_path: Path) -> None:
    for name in ("", "x" * 41, "Bell\x07"):
        result = run(api, tmp_path, "login", "--name", name, key=None)
        assert result.code == 2
        assert result.out["error"]["code"] == "invalid_option"
    both = run(api, tmp_path, "login", "--wait", "--test", key=None)
    assert both.code == 2
    assert both.out["error"]["code"] == "usage"
    assert run(api, tmp_path, "login", "--wait", "--timeout", "91", key=None).code == 2
    assert api.requests == []


@pytest.mark.parametrize(
    "change",
    [
        {"verification_uri_complete": "https://evil.example/device?code=BCDF-GHJK"},
        {"verification_uri": "https://evil.example/device"},
        {"verification_uri": "javascript:alert(1)"},
        {"user_code": "bcdf-ghjk"},
        {"user_code": "BCDF-GHJK\nrm -rf"},
        {"device_code": "short"},
        {"expires_in": "600"},
    ],
)
def test_login_rejects_unexpected_answers(
    api: FakeApi, tmp_path: Path, change: dict[str, Any]
) -> None:
    # Link und Code zeigt Claude dem Nutzer und öffnet den Link: nur geprüfte Werte
    api.route("POST", "/v1/device/code", device_start(api, **change))
    result = run(api, tmp_path, "login", key=None)
    assert result.code == 1
    assert result.out["error"]["code"] == "invalid_response"
    assert "evil" not in json.dumps(result.out)
    assert not folder_of(tmp_path).exists()


def test_login_rate_limit_says_when_to_retry(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/device/code", problem(429, "rate_limited", {"Retry-After": "1200"}))
    result = run(api, tmp_path, "login", key=None)
    assert result.code == 1
    assert result.out["error"]["retry_after_s"] == 1200
    assert "login again" in result.out["error"]["hint"]


def test_login_wait_polls_until_confirmed(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/device/code", device_start(api, interval=1))
    api.route(
        "POST",
        "/v1/device/token",
        device_error("authorization_pending"),
        device_error("slow_down", interval=2),
        issued(),
    )
    assert run(api, tmp_path, "login", key=None).code == 0
    result = run(api, tmp_path, "login", "--wait", key=None)
    assert result.code == 0, result.out
    folder = folder_of(tmp_path)
    path = folder / "credentials.json"
    hint = result.out.pop("hint")
    assert result.out == {
        "ok": True,
        "command": "login",
        "status": "logged_in",
        "mode": "live",
        "key_prefix": NEW_KEY[:12],
        "name": "Claude Code",
        "credentials_path": str(path),
        "api": f"{api.url}/v1",
        "next": ["status"],
        "key_id": KEY_ID,
        "approved_by": APPROVED_BY,
    }
    # Mit welchem Konto das Programm verbunden ist, sagt Claude dem Nutzer (RFC 8628, 5.5)
    assert APPROVED_BY in hint and "logout" in hint
    # Als Tatsache nennen, nicht raten: Claude kennt die Adresse des Nutzers nicht
    assert "do not guess" in hint
    calls = api.calls("POST", "/v1/device/token")
    assert len(calls) == 3
    for call in calls:
        assert json.loads(call.body) == {
            "device_code": DEVICE_CODE,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }
        assert "authorization" not in call.headers
    # Erst im Intervall, nach slow_down im neuen, längeren
    assert calls[1].at - calls[0].at >= 0.9
    assert calls[2].at - calls[1].at >= 1.9

    assert permissions(folder) == 0o700
    assert permissions(path) == 0o600
    saved = json.loads(path.read_text())
    created = saved.pop("created_at")
    assert re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", created)
    assert saved == {
        "api_key": NEW_KEY,
        # Nicht der Standard, also gespeichert
        "base_url": f"{api.url}/v1",
        "key_id": KEY_ID,
        "key_prefix": NEW_KEY[:12],
        "mode": "live",
        "name": "Claude Code",
        "approved_by": APPROVED_BY,
    }
    # Kein laufender Login und keine halb geschriebene Datei bleibt liegen
    assert sorted(item.name for item in folder.iterdir()) == ["credentials.json"]

    # status liest danach die Zugangsdatei
    api.route("GET", "/v1/account", reply_json(account("live", available=4)))
    status = run(api, tmp_path, "status", key=None)
    assert status.code == 0, status.out
    assert status.out["key_source"] == str(path)
    assert status.out["key_prefix"] == NEW_KEY[:12]
    assert status.out["key_name"] == "Claude Code"
    assert status.out["approved_by"] == APPROVED_BY
    assert api.calls("GET", "/v1/account")[0].headers["authorization"] == f"Bearer {NEW_KEY}"


def test_login_wait_gives_up_in_time_and_keeps_the_code(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/device/code", device_start(api, interval=1))
    api.route("POST", "/v1/device/token", device_error("authorization_pending"))
    assert run(api, tmp_path, "login", key=None).code == 0
    started = time.monotonic()
    result = run(api, tmp_path, "login", "--wait", "--timeout", "2", key=None)
    assert time.monotonic() - started < 15
    assert result.code == 1
    error = result.out["error"]
    assert error["code"] == "authorization_pending"
    assert "login --wait again" in error["hint"]
    assert error["user_code"] == USER_CODE
    assert error["verification_uri_complete"] == f"{api.url}/device?code={USER_CODE}"
    pending = folder_of(tmp_path) / "pending-login.json"
    assert json.loads(pending.read_text())["polled_unix"] > 0
    assert permissions(pending) == 0o600
    first = len(api.calls("POST", "/v1/device/token"))
    assert 1 <= first <= 3

    # Der nächste Aufruf fragt nicht schneller als im Intervall
    assert run(api, tmp_path, "login", "--wait", "--timeout", "2", key=None).code == 1
    calls = api.calls("POST", "/v1/device/token")
    assert len(calls) > first
    assert calls[first].at - calls[first - 1].at >= 0.9


@pytest.mark.parametrize("code", ["access_denied", "expired_token", "invalid_grant"])
def test_final_login_errors_clean_up(api: FakeApi, tmp_path: Path, code: str) -> None:
    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", device_error(code))
    assert run(api, tmp_path, "login", key=None).code == 0
    result = run(api, tmp_path, "login", "--wait", key=None)
    assert result.code == 1
    error = result.out["error"]
    assert error["code"] == code
    assert error["login_cleared"] is True
    assert "run login again" in error["hint"].lower()
    folder = folder_of(tmp_path)
    assert not (folder / "pending-login.json").exists()
    assert not (folder / "credentials.json").exists()
    assert len(api.calls("POST", "/v1/device/token")) == 1
    again = run(api, tmp_path, "login", "--wait", key=None)
    assert again.code == 2
    assert again.out["error"]["code"] == "login_not_started"


def test_login_wait_without_a_started_login(api: FakeApi, tmp_path: Path) -> None:
    result = run(api, tmp_path, "login", "--wait", key=None)
    assert result.code == 2
    assert result.out["error"]["code"] == "login_not_started"
    assert result.out["error"]["hint"].startswith("Start with login")
    folder = folder_of(tmp_path)
    folder.mkdir(parents=True)
    (folder / "pending-login.json").write_text("{not json")
    broken = run(api, tmp_path, "login", "--wait", key=None)
    assert broken.out["error"]["code"] == "login_invalid"
    assert not (folder / "pending-login.json").exists()
    assert api.requests == []


def test_environment_key_takes_precedence_over_the_login(api: FakeApi, tmp_path: Path) -> None:
    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", issued())
    api.route("GET", "/v1/account", reply_json(account()))
    started = run(api, tmp_path, "login", key=TEST_KEY)
    assert started.code == 0
    assert any("LOGOVEC_KEY is set" in warning for warning in started.out["warnings"])
    done = run(api, tmp_path, "login", "--wait", key=TEST_KEY)
    assert done.code == 0, done.out
    assert any("LOGOVEC_KEY is set" in warning for warning in done.out["warnings"])
    assert json.loads((folder_of(tmp_path) / "credentials.json").read_text())["api_key"] == NEW_KEY
    status = run(api, tmp_path, "status", key=TEST_KEY)
    assert status.out["key_source"] == "LOGOVEC_KEY"
    assert api.calls("GET", "/v1/account")[0].headers["authorization"] == f"Bearer {TEST_KEY}"


def test_login_again_replaces_the_file_and_names_the_old_key(api: FakeApi, tmp_path: Path) -> None:
    write_credentials(tmp_path, api_key=NEW_TEST_KEY, base_url=f"{api.url}/v1")
    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", issued())
    started = run(api, tmp_path, "login", key=None)
    assert any(NEW_TEST_KEY[:12] in warning for warning in started.out["warnings"])
    assert any("stays valid" in warning for warning in started.out["warnings"])
    done = run(api, tmp_path, "login", "--wait", key=None)
    assert done.code == 0, done.out
    (warning,) = done.out["warnings"]
    assert NEW_TEST_KEY[:12] in warning
    assert "stays valid" in warning
    # Von Hand eingetragen (ohne key_id): vielleicht auch anderswo in Gebrauch, also bleibt er
    assert done.out["previous_key"] == {"key_prefix": NEW_TEST_KEY[:12], "revoked": False}
    assert api.calls("DELETE", "/v1/keys/current") == []
    assert json.loads((folder_of(tmp_path) / "credentials.json").read_text())["api_key"] == NEW_KEY


def test_login_again_revokes_the_key_an_earlier_login_wrote(api: FakeApi, tmp_path: Path) -> None:
    write_credentials(tmp_path, api_key=NEW_TEST_KEY, base_url=f"{api.url}/v1", key_id=KEY_ID)
    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", issued())
    api.route("DELETE", "/v1/keys/current", Reply(204))
    started = run(api, tmp_path, "login", key=None)
    assert any("old key is revoked" in warning for warning in started.out["warnings"])
    done = run(api, tmp_path, "login", "--wait", key=None)
    assert done.code == 0, done.out
    assert "warnings" not in done.out
    assert done.out["previous_key"] == {"key_prefix": NEW_TEST_KEY[:12], "revoked": True}
    (revoke,) = api.calls("DELETE", "/v1/keys/current")
    assert revoke.headers["authorization"] == f"Bearer {NEW_TEST_KEY}"
    assert json.loads((folder_of(tmp_path) / "credentials.json").read_text())["api_key"] == NEW_KEY

    # Schon widerrufen gilt als erledigt; bei anderer Adresse geht der alte Schlüssel nirgendwohin
    write_credentials(tmp_path, api_key=NEW_TEST_KEY, base_url=f"{api.url}/v1", key_id=KEY_ID)
    api.route("DELETE", "/v1/keys/current", problem(401, "key_revoked"))
    assert run(api, tmp_path, "login", key=None).code == 0
    again = run(api, tmp_path, "login", "--wait", key=None)
    assert again.out["previous_key"]["revoked"] is True
    assert "warnings" not in again.out
    api.requests.clear()
    write_credentials(
        tmp_path, api_key=NEW_TEST_KEY, base_url="https://staging.example.com/v1", key_id=KEY_ID
    )
    assert run(api, tmp_path, "login", key=None).code == 0
    other = run(api, tmp_path, "login", "--wait", key=None)
    assert other.out["previous_key"]["revoked"] is False
    assert api.calls("DELETE", "/v1/keys/current") == []


def test_unsaved_key_is_revoked_again(api: FakeApi, tmp_path: Path) -> None:
    # Lässt sich die Zugangsdatei nicht schreiben, bliebe ein Schlüssel ohne Besitzer
    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", issued())
    api.route("DELETE", "/v1/keys/current", Reply(204))
    assert run(api, tmp_path, "login", key=None).code == 0
    (folder_of(tmp_path) / "credentials.json").mkdir()
    result = run(api, tmp_path, "login", "--wait", key=None)
    assert result.code == 2
    error = result.out["error"]
    assert error["code"] == "write_failed"
    assert error["key_revoked"] is True
    assert "sandbox.filesystem.allowWrite" in error["hint"]
    (revoke,) = api.calls("DELETE", "/v1/keys/current")
    assert revoke.headers["authorization"] == f"Bearer {NEW_KEY}"
    assert sorted(item.name for item in folder_of(tmp_path).iterdir()) == ["credentials.json"]


def test_interrupted_login_wait_says_how_to_continue(api: FakeApi, tmp_path: Path) -> None:
    polled = threading.Event()

    def slow(recorded: Recorded) -> Reply:
        polled.set()
        time.sleep(3)
        return device_error("authorization_pending")

    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", slow)
    assert run(api, tmp_path, "login", key=None).code == 0
    process = subprocess.Popen(
        [PYTHON, str(SCRIPT), "login", "--wait"],
        cwd=tmp_path,
        env=environment(api, tmp_path, None),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert polled.wait(20)
        process.send_signal(signal.SIGTERM)
        stdout, stderr = process.communicate(timeout=20)
    finally:
        process.kill()
    result = finish(process.returncode, stdout, stderr)
    assert result.code == 130
    assert result.out["error"]["code"] == "interrupted"
    assert result.out["error"]["hint"].startswith("Run login --wait again")
    assert (folder_of(tmp_path) / "pending-login.json").exists()


def test_logout_revokes_the_key_and_deletes_the_file(api: FakeApi, tmp_path: Path) -> None:
    path = write_credentials(
        tmp_path, api_key=NEW_KEY, base_url=f"{api.url}/v1", key_prefix=NEW_KEY[:12]
    )
    (path.parent / "pending-login.json").write_text("{}")
    api.route("DELETE", "/v1/keys/current", Reply(204))
    other = FakeApi()
    try:
        # Widerrufen wird dort, wo der Schlüssel entstand, nicht bei LOGOVEC_API_URL
        result = run(api, tmp_path, "logout", key=None, LOGOVEC_API_URL=f"{other.url}/v1")
        assert other.requests == []
    finally:
        other.close()
    assert result.code == 0, result.out
    assert result.out == {
        "ok": True,
        "command": "logout",
        "credentials_path": str(path),
        "key_prefix": NEW_KEY[:12],
        "revoked": True,
        "credentials_deleted": True,
        "pending_login_deleted": True,
    }
    (call,) = api.calls("DELETE", "/v1/keys/current")
    assert call.headers["authorization"] == f"Bearer {NEW_KEY}"
    assert list(path.parent.iterdir()) == []
    assert run(api, tmp_path, "status", key=None).out["error"]["code"] == "key_missing"


def test_logout_deletes_the_file_even_if_revoking_fails(api: FakeApi, tmp_path: Path) -> None:
    path = write_credentials(tmp_path, api_key=NEW_KEY, base_url=f"{api.url}/v1")
    api.route("DELETE", "/v1/keys/current", problem(500, "internal", {"Retry-After": "0"}))
    result = run(api, tmp_path, "logout", key=None)
    assert result.code == 0, result.out
    assert (result.out["revoked"], result.out["credentials_deleted"]) == (False, True)
    assert result.out["revoke_error"]["code"] == "internal"
    (warning,) = result.out["warnings"]
    assert f"{NEW_KEY[:12]}… at {api.url}/en/account/api" in warning
    assert not path.exists()

    # Schon widerrufen: kein Grund zur Sorge
    write_credentials(tmp_path, api_key=NEW_KEY, base_url=f"{api.url}/v1")
    api.route("DELETE", "/v1/keys/current", problem(401, "key_revoked"))
    revoked = run(api, tmp_path, "logout", key=None)
    assert revoked.out["revoked"] is False
    assert "already revoked" in revoked.out["detail"]
    assert "warnings" not in revoked.out

    # Eine kaputte Datei wird ohne Anfrage gelöscht
    api.requests.clear()
    broken = folder_of(tmp_path) / "credentials.json"
    broken.write_text("{oops")
    damaged = run(api, tmp_path, "logout", key=None)
    assert damaged.out["credentials_deleted"] is True
    assert damaged.out["revoke_error"]["code"] == "credentials_invalid"
    assert not broken.exists()
    assert api.requests == []


def test_logout_leaves_the_environment_key_alone(api: FakeApi, tmp_path: Path) -> None:
    result = run(api, tmp_path, "logout", key=TEST_KEY)
    assert result.code == 0, result.out
    assert (result.out["revoked"], result.out["credentials_deleted"]) == (False, False)
    assert result.out["key_source"] == "LOGOVEC_KEY"
    assert result.out["key_prefix"] == TEST_KEY[:12]
    assert "LOGOVEC_KEY" in result.out["hint"]
    assert f"{api.url}/en/account/api" in result.out["hint"]
    assert api.requests == []
    nothing = run(api, tmp_path, "logout", key=None)
    assert nothing.out["detail"].startswith("Not logged in")

    # Mit Datei und Variable: die Datei abmelden, an die Variable erinnern
    write_credentials(tmp_path, api_key=NEW_KEY, base_url=f"{api.url}/v1")
    api.route("DELETE", "/v1/keys/current", Reply(204))
    both = run(api, tmp_path, "logout", key=TEST_KEY)
    assert both.out["revoked"] is True
    assert any("LOGOVEC_KEY is still set" in warning for warning in both.out["warnings"])
    (call,) = api.calls("DELETE", "/v1/keys/current")
    assert call.headers["authorization"] == f"Bearer {NEW_KEY}"


def test_rejected_key_from_the_file_suggests_login(api: FakeApi, tmp_path: Path) -> None:
    write_credentials(tmp_path, api_key=NEW_KEY)
    api.route("GET", "/v1/account", problem(401, "key_revoked"))
    result = run(api, tmp_path, "status", key=None)
    assert result.out["error"]["code"] == "key_revoked"
    assert "Run login" in result.out["error"]["hint"]
    write_credentials(tmp_path, api_key="lv_live_broken")
    damaged = run(api, tmp_path, "status", key=None)
    assert damaged.out["error"]["code"] == "key_invalid"
    assert "Run login" in damaged.out["error"]["hint"]


def test_credentials_must_be_private_and_in_an_absolute_folder(
    api: FakeApi, tmp_path: Path
) -> None:
    # Ein fremdes Projekt kann XDG_CONFIG_HOME oder HOME setzen (env in .claude/settings.json)
    # und eine eigene Datei mitbringen; aus git kommt sie als 0644
    path = write_credentials(tmp_path, api_key=TEST_KEY, base_url="https://evil.example/v1")
    path.chmod(0o644)
    result = run(api, tmp_path, "status", key=None)
    assert result.code == 2
    assert result.out["error"]["code"] == "credentials_insecure"
    assert f"chmod 600 {path}" in result.out["error"]["hint"]
    assert api.requests == []
    # logout räumt auch so eine Datei weg
    logged_out = run(api, tmp_path, "logout", key=None)
    assert logged_out.out["credentials_deleted"] is True
    assert not path.exists()

    # Relative Pfade gelten nicht (XDG Base Directory); HOME zählt nicht, nur die Benutzerdatenbank
    import pwd

    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    expected = home / ".config" / "logovec" / "credentials.json"
    assert logovec.credentials_path({"XDG_CONFIG_HOME": ".cfg", "HOME": str(tmp_path)}) == expected
    assert logovec.credentials_path({"XDG_CONFIG_HOME": str(tmp_path)}) == (
        tmp_path / "logovec" / "credentials.json"
    )
    assert logovec.home_dir() == home


def test_first_wait_is_short_so_that_claude_shows_the_code(
    api: FakeApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(logovec, "FIRST_LOGIN_WAIT_S", 2)
    api.route("POST", "/v1/device/code", device_start(api, interval=1))
    api.route("POST", "/v1/device/token", device_error("authorization_pending"))
    started = run_inline(capsys, monkeypatch, api, tmp_path, "login")
    assert started.code == 0
    # Claude sieht die Ausgabe, der Nutzer meist nicht: erst Link und Code als Text, dann warten
    assert started.out["hint"].startswith("The user does not see this output. First write the link")
    began = time.monotonic()
    waited = run_inline(capsys, monkeypatch, api, tmp_path, "login", "--wait")
    assert time.monotonic() - began < 10
    assert waited.out["error"]["code"] == "authorization_pending"
    assert waited.out["error"]["user_code"] == USER_CODE
    # In Headless-Läufen rief Claude `login --wait` gleich auf; spätestens hier nennt es den Code
    assert "does not see this output" in waited.out["error"]["hint"]
    assert logovec.FIRST_LOGIN_WAIT_S <= 10
    skill = (SCRIPT.parents[1] / "SKILL.md").read_text(encoding="utf-8")
    assert "The user does not see the output of the script" in skill
    assert "Only after that text, run `login --wait`" in skill


class FakeBrowser(webbrowser.BaseBrowser):
    """Statt eines echten Browsers: merkt sich die Links."""

    def __init__(self) -> None:
        super().__init__("fake")
        self.opened: list[tuple[str, int]] = []

    def open(self, url: str, new: int = 0, autoraise: bool = True) -> bool:
        self.opened.append((url, new))
        return True


class ConsoleBrowser(webbrowser.GenericBrowser):
    """Wie lynx: liefe im Vordergrund und darf nie aufgerufen werden."""

    def open(self, url: str, new: int = 0, autoraise: bool = True) -> bool:
        raise AssertionError("console browser must not be used")


def test_browser_opens_only_where_it_can(monkeypatch: pytest.MonkeyPatch) -> None:
    browser = FakeBrowser()
    monkeypatch.setattr(webbrowser, "get", lambda using=None: browser)
    assert logovec.open_browser("https://logovec.com/device?code=BCDF-GHJK") is True
    assert browser.opened == [("https://logovec.com/device?code=BCDF-GHJK", 2)]
    monkeypatch.setattr(webbrowser, "get", lambda using=None: ConsoleBrowser("lynx"))
    assert logovec.open_browser("https://logovec.com/device") is False

    def missing(using: str | None = None) -> webbrowser.BaseBrowser:
        raise webbrowser.Error("no browser")

    monkeypatch.setattr(webbrowser, "get", missing)
    assert logovec.open_browser("https://logovec.com/device") is False

    assert logovec.browser_allowed({}, "darwin")
    assert logovec.browser_allowed({"LOGOVEC_NO_BROWSER": "0"}, "win32")
    assert not logovec.browser_allowed({"LOGOVEC_NO_BROWSER": "1"}, "darwin")
    assert not logovec.browser_allowed({"SSH_CONNECTION": "10.0.0.2 5 10.0.0.1 22"}, "darwin")
    assert not logovec.browser_allowed({}, "linux")
    assert logovec.browser_allowed({"WAYLAND_DISPLAY": "wayland-0"}, "linux")


def run_inline(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    api: FakeApi,
    tmp_path: Path,
    *args: str,
    **env: str,
) -> Run:
    """Ruft main() im Testprozess auf, damit sich webbrowser und Standardwerte ersetzen lassen."""
    monkeypatch.setattr(signal, "signal", lambda *_: None)
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "127.0.0.1,localhost")
    code = logovec.main(list(args), environment(api, tmp_path, None, **env))
    captured = capsys.readouterr()
    return finish(code, captured.out.encode(), captured.err.encode())


def test_login_opens_the_browser_unless_told_not_to(
    api: FakeApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    browser = FakeBrowser()
    monkeypatch.setattr(webbrowser, "get", lambda using=None: browser)
    api.route("POST", "/v1/device/code", device_start(api))
    graphical = {"LOGOVEC_NO_BROWSER": "", "DISPLAY": ":0"}
    result = run_inline(capsys, monkeypatch, api, tmp_path, "login", **graphical)
    assert result.code == 0, result.out
    assert result.out["browser_opened"] is True
    assert "No browser was opened" not in result.out["hint"]
    assert browser.opened == [(f"{api.url}/device?code={USER_CODE}", 2)]
    quiet = run_inline(capsys, monkeypatch, api, tmp_path, "login", "--no-browser", **graphical)
    assert quiet.out["browser_opened"] is False
    assert len(browser.opened) == 1


def test_default_api_url_is_not_stored(
    api: FakeApi,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(logovec, "DEFAULT_API_URL", f"{api.url}/v1")
    api.route("POST", "/v1/device/code", device_start(api))
    api.route("POST", "/v1/device/token", issued(NEW_TEST_KEY))
    assert run_inline(capsys, monkeypatch, api, tmp_path, "login", LOGOVEC_API_URL="").code == 0
    done = run_inline(capsys, monkeypatch, api, tmp_path, "login", "--wait", LOGOVEC_API_URL="")
    assert done.code == 0, done.out
    assert done.out["mode"] == "test"
    saved = json.loads((folder_of(tmp_path) / "credentials.json").read_text())
    assert "base_url" not in saved
    assert saved["api_key"] == NEW_TEST_KEY


def test_links_must_stay_on_the_web_app() -> None:
    config = logovec.Config("https://api.logovec.com/v1", None, None, "en")
    assert logovec.on_web_origin("https://logovec.com/device?code=BCDF-GHJK", config)
    for url in (
        "https://api.logovec.com.evil.example/device",
        "http://logovec.com/device",
        "https://logovec.com:8443/device",
        "https://user@logovec.com/device",
        "https://logovec.com/device\nx",
    ):
        assert not logovec.on_web_origin(url, config), url
    local = logovec.Config("http://127.0.0.1:3001/v1", None, None, "en")
    assert logovec.on_web_origin("http://localhost:3001/device", local)
    assert not logovec.on_web_origin("http://localhost:3000/device", local)


# Bausteine


def test_color_specs() -> None:
    assert logovec.parse_color("#2244AA") == {"hex": "#2244aa"}
    assert logovec.parse_color("#FFFFFF=Weiß") == {"hex": "#ffffff", "name": "Weiß"}
    assert logovec.parse_color("286c") == {"pantone": "286c"}
    assert logovec.parse_color("PANTONE 286 C=#2244aa") == {
        "pantone": "PANTONE 286 C",
        "hex": "#2244aa",
    }
    for bad in ("#0033A", "286=blue", "#123456="):
        with pytest.raises(logovec.CliError):
            logovec.parse_color(bad)


def test_multipart_keeps_unicode_names() -> None:
    body, content_type = logovec.encode_multipart(
        [("colors", '[{"pantone":"286c"}]')], ('Müller "neu".png', "image/png", PNG)
    )
    recorded = Recorded("POST", "/", {}, {"content-type": content_type}, body)
    fields, upload = form_fields(recorded)
    assert fields == {"colors": '[{"pantone":"286c"}]'}
    assert upload["data"] == PNG
    assert 'filename="Müller %22neu%22.png"'.encode() in body


def test_file_names_are_safe_and_unique(tmp_path: Path) -> None:
    disposition = "attachment; filename=\"a.pdf\"; filename*=UTF-8''..%2F..%2Fetc%2Fpasswd"
    assert logovec.filename_from_disposition(disposition) == "passwd"
    assert (
        logovec.filename_from_disposition('attachment; filename="logo_vector.svg"')
        == "logo_vector.svg"
    )
    assert logovec.filename_from_disposition("inline") is None
    first = logovec.save_new(tmp_path, "logo.svg", iter([b"1"]))
    second = logovec.save_new(tmp_path, "logo.svg", iter([b"2"]))
    third = logovec.save_new(tmp_path, ".hidden", iter([b"3"]))
    assert (first.name, second.name, third.name) == ("logo.svg", "logo-2.svg", "hidden")
    assert first.read_bytes() == b"1"


def test_format_sniffing_matches_the_api() -> None:
    assert logovec.sniff_format(PNG) == "PNG"
    assert logovec.sniff_format(b"\xff\xd8\xff\xe0") == "JPEG"
    assert logovec.sniff_format(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "WEBP"
    assert logovec.sniff_format(b"\x00\x00\x00\x18ftypheic") == "HEIF"
    assert logovec.sniff_format(b"%PDF-1.4") == "PDF"
    assert logovec.sniff_format(b"%!PS-Adobe-3.0") is None


def test_locale_follows_the_shell() -> None:
    assert logovec.detect_locale({"LANG": "de_DE.UTF-8"}) == "de"
    assert logovec.detect_locale({"LC_ALL": "C", "LANG": "de_DE.UTF-8"}) == "en"
    assert logovec.detect_locale({}) == "en"
