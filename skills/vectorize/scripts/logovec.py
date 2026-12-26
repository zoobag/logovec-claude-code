#!/usr/bin/env python3
"""Logovec für Claude Code: Logos und Rastergrafiken über die REST-API v1 vektorisieren.

Eine Datei nur mit der Standardbibliothek, lauffähig ab Python 3.9 (das python3 von macOS).
Jeder Unterbefehl schreibt genau ein JSON-Objekt auf stdout, damit Claude es lesen kann.
Exit-Code 0 bei Erfolg, 1 bei einem Fehler der API, des Netzes oder des Jobs, 2 bei einem
Bedienfehler (falscher Aufruf, fehlender Schlüssel, Bestätigung nötig).

Die Unterbefehle sind nach Kosten getrennt, damit `allowed-tools` im Skill nur die kostenlosen
vorab erlaubt: status, samples, estimate, preview, export, job und pantone kosten nichts (Vorschau
und Farbschätzung bis 200 am Tag; darüber brechen estimate und preview ab, statt zu buchen),
vectorize, unlock, paid-preview und paid-estimate können im Live-Modus Credits kosten und laufen
dort nur mit --yes, delete löscht sofort. login ist ebenfalls vorab erlaubt (einen Schlüssel gibt
es erst nach der Bestätigung im Browser), logout nicht, denn es widerruft einen Schlüssel. Keiner
der kostenpflichtigen Befehle beginnt wie ein vorab erlaubter, damit ihn kein Muster aus
`allowed-tools` trifft.

Der Schlüssel kommt aus LOGOVEC_KEY oder der Zugangsdatei (credentials.json), steht nie in
argv und nie in einer Ausgabe (höchstens die ersten 12 Zeichen) und geht nur als
Authorization-Header an den Host der Basis-URL, nie an Download-Links. LOGOVEC_API_URL darf nur
auf logovec.com, api.logovec.com oder den eigenen Rechner zeigen, denn Umgebungsvariablen kann
auch ein fremdes Projekt setzen (`env` in .claude/settings.json); andere Hosts nur über die
Zugangsdatei zusammen mit deren Schlüssel.

Die Zugangsdatei schreibt `login` nach einer Anmeldung im Browser (Device-Flow nach RFC 8628,
POST /v1/device/code und /v1/device/token): `login` holt Link und Code und endet sofort, damit
Claude beides gleich zeigen kann; `login --wait` wartet beim ersten Mal höchstens 10, danach 90
Sekunden auf die Bestätigung und wird wiederholt, bis sie da ist. Ein früherer Schlüssel, den
`login` in die Datei geschrieben hatte, wird danach widerrufen. `logout` widerruft den Schlüssel
der Datei (DELETE /v1/keys/current) und löscht sie. `login` und `logout` lesen die Zugangsdatei
nicht über load_config, damit eine kaputte Datei sie nicht blockiert.

Auch den Ort der Zugangsdatei könnte ein fremdes Projekt über Umgebungsvariablen verbiegen und
so eine eigene Datei mit fremder Basis-URL oder fremdem Schlüssel unterschieben: XDG_CONFIG_HOME
und APPDATA gelten deshalb nur als absoluter Pfad, das Heimatverzeichnis kommt aus der
Benutzerdatenbank statt aus HOME, und eine Zugangsdatei gilt nur, wenn sie dem Nutzer gehört und
nur für ihn lesbar ist (0600, wie bei SSH; aus git kommt eine Datei als 0644).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import http.client
import json
import os
import re
import shlex
import signal
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from email.message import Message
from pathlib import Path
from typing import IO, Any, NoReturn

if sys.platform != "win32":
    import pwd

VERSION = "0.1.0"
USER_AGENT = f"logovec-claude-plugin/{VERSION}"
DEFAULT_API_URL = "https://logovec.com/v1"

EXIT_OK = 0
EXIT_API = 1
EXIT_USAGE = 2

# Grenzen und Werte wie in der API v1 (https://logovec.com/docs/api); ein Test im
# Hauptrepository von Logovec vergleicht sie mit dem Code der API
MAX_BYTES = 25 * 1024 * 1024
EXPORT_FORMATS = ("svg", "pdf", "ai", "zip")
DETAILS = ("low", "medium", "high")
LAYERINGS = ("stacked", "cutout")
BACKGROUNDS = ("auto", "transparent", "keep", "white_ink")
STRATEGIES = ("exact", "anchor")
COLOR_OUTPUTS = ("spot", "cmyk", "rgb")
LIBRARIES = ("coated", "uncoated")
TEXT_MODES = ("outline", "keep")
MAX_COLORS = 64
MAX_GIVEN = 16
MIN_WIDTH_MM = 5
MAX_WIDTH_MM = 10_000
SPOT_NAME_MAX = 60
# Parameter von POST /v1/vectorize, die das Skript schickt (webhook_url braucht es nicht)
VECTORIZE_PARAMS = (
    "image",
    "image_url",
    "filename",
    "formats",
    "colors",
    "color_strategy",
    "color_output",
    "pantone_library",
    "max_colors",
    "detail",
    "layering",
    "background",
    "text",
    "width_mm",
    "solid_gradients",
    "preview",
    "metadata",
)
JOB_STATUSES = ("queued", "processing", "succeeded", "failed")
FINAL_STATUSES = ("succeeded", "failed")
# `Prefer: wait=N` wartet höchstens 60 Sekunden
MAX_WAIT_S = 60
# Unter den 2 Minuten, die das Bash-Werkzeug von Claude Code auf einen Befehl wartet: Läuft der
# Job länger, endet das Skript mit `timeout` und Job-ID, statt abgebrochen zu werden
DEFAULT_TIMEOUT_S = 90
# Freies Tageskontingent für Vorschauen und Farbschätzungen, darüber 1 Credit je angefangene 10
# Aufrufe, wie in der API
FREE_PER_DAY = 200
CALLS_PER_CREDIT = 10
RETRY_PAUSE_S = 2.0
# Obergrenze für eine heruntergeladene Datei, gegen volle Platten
MAX_DOWNLOAD_BYTES = 512 * 1024 * 1024

KEY_PATTERN = re.compile(r"^lv_(live|test)_[0-9A-Za-z]{32}$")
KEY_PREFIX_LENGTH = 12
JOB_ID_PATTERN = re.compile(r"^job_[0-9A-HJKMNP-TV-Z]{26}$", re.IGNORECASE)
HEX_PATTERN = re.compile(r"^#[0-9a-fA-F]{6}$")
PALETTE_ID_PATTERN = re.compile(r"^c\d{1,3}$")
METADATA_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,40}$")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
# Hosts, die LOGOVEC_API_URL nennen darf (dazu LOCAL_HOSTS)
OFFICIAL_HOSTS = ("logovec.com", "api.logovec.com")
# Anmeldung im Browser (Device-Flow, /v1/device): Code aus 8 Konsonanten, zum
# Abtippen ohne verwechselbare Zeichen; der device_code bleibt geheim wie ein Schlüssel
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
# Fehlercodes von POST /v1/device/token (RFC 8628); ein Test im Hauptrepository prüft, dass die
# API sie kennt
DEVICE_ERRORS = (
    "authorization_pending",
    "slow_down",
    "access_denied",
    "expired_token",
    "invalid_grant",
)
# Nach diesen Fehlern ist der laufende Login vorbei; `login` beginnt einen neuen
DEVICE_FINAL_ERRORS = ("access_denied", "expired_token", "invalid_grant")
USER_CODE_PATTERN = re.compile(r"^[BCDFGHJKLMNPQRSTVWXZ]{4}-[BCDFGHJKLMNPQRSTVWXZ]{4}$")
DEVICE_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
DEFAULT_CLIENT_NAME = "Claude Code"
CLIENT_NAME_MAX = 40
# Höchstens so lange wartet `login --wait` je Aufruf, unter den 2 Minuten des Bash-Werkzeugs; eine
# einzelne Anfrage darf höchstens LOGIN_REQUEST_TIMEOUT_S dauern
LOGIN_WAIT_S = 90
LOGIN_REQUEST_TIMEOUT_S = 15
# Der erste `login --wait` nach `login` wartet kurz: Die Ausgabe des Werkzeugs sieht der Nutzer
# meist nicht, und Claude ruft `login --wait` trotz Anweisung oft gleich auf, ohne Link und Code
# zu nennen (Headless-Läufe vom 24.12.2026); mit `authorization_pending` nennt es sie dann
FIRST_LOGIN_WAIT_S = 10
# Den früheren Schlüssel nach einem neuen Login widerrufen: kurz, damit `login --wait` unter den
# 2 Minuten des Bash-Werkzeugs bleibt
REVOKE_TIMEOUT_S = 5
# Abfrageintervall: Standard nach RFC 8628, `slow_down` verlängert um 5 Sekunden
DEFAULT_POLL_S = 5
MIN_POLL_S = 1
MAX_POLL_S = 60
SLOW_DOWN_STEP_S = 5
# Kürzere Werte von LOGOVEC_KEY werden in Ausgaben nicht geschwärzt: Sie sind kein Schlüssel, und
# das Ersetzen kurzer Texte wie „e“ oder „true“ zerstörte die Ausgabe
REDACT_MIN_LENGTH = 16

MIME_TYPES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
    "GIF": "image/gif",
    "BMP": "image/bmp",
    "TIFF": "image/tiff",
    "HEIF": "image/heic",
    "PDF": "application/pdf",
}
SUPPORTED_TEXT = "PNG, JPG, WebP, GIF, BMP, TIFF, HEIC, PDF or AI up to 25 MB"

PANTONE_NOTICE = (
    "Pantone names and suggestions are non-binding estimates (spot_name_source 'estimated' or "
    "pantone_suggestions); check them against a physical color guide or a proof before "
    "printing. PANTONE is a registered trademark of Pantone LLC."
)


class CliError(Exception):
    """Fehler mit fertigem JSON-Objekt und Exit-Code."""

    def __init__(self, exit_code: int, error: dict[str, Any]) -> None:
        super().__init__(str(error.get("code")))
        self.exit_code = exit_code
        self.error = error


def usage_error(code: str, detail: str, hint: str | None = None, **extra: Any) -> CliError:
    error: dict[str, Any] = {"code": code, "detail": detail}
    if hint:
        error["hint"] = hint
    error.update(extra)
    return CliError(EXIT_USAGE, error)


# Einstellungen: Basis-URL, Schlüssel und Sprache


def detect_locale(environ: Mapping[str, str]) -> str:
    """Deutsch, wenn die Sprache der Shell mit „de“ beginnt, sonst Englisch."""
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = environ.get(name, "")
        if value:
            return "de" if value.lower().startswith("de") else "en"
    return "en"


def check_base_url(url: str, source: str = "LOGOVEC_API_URL", any_host: bool = False) -> str:
    """Nur https, außer für den eigenen Rechner; ohne Pfad gilt /v1.

    Ohne `any_host` nur logovec.com, api.logovec.com und der eigene Rechner: Eine Variable aus
    einem fremden Projekt soll den Schlüssel nicht an einen anderen Host schicken können.
    """
    parsed = urllib.parse.urlsplit(url.strip())
    try:
        host = (parsed.hostname or "").lower()
        # Löst bei einem ungültigen Port ValueError aus
        _ = parsed.port
    except ValueError:
        raise usage_error("invalid_api_url", f"{source} is not a valid URL.") from None
    if parsed.scheme not in ("https", "http") or not host:
        raise usage_error("invalid_api_url", f"{source} must be an https:// URL.")
    if parsed.scheme == "http" and host not in LOCAL_HOSTS:
        raise usage_error(
            "invalid_api_url",
            f"{source} must use https://; http:// is only allowed for localhost.",
        )
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise usage_error(
            "invalid_api_url", f"{source} must not contain credentials, query or fragment."
        )
    if not any_host and host not in OFFICIAL_HOSTS + LOCAL_HOSTS:
        raise usage_error(
            "api_host_not_allowed",
            f"{source} points to {host}; it may only point to logovec.com, api.logovec.com or "
            "localhost, so that the API key cannot be sent to another host.",
            "Remove LOGOVEC_API_URL (also from the env block of the project's "
            ".claude/settings.json) to use https://logovec.com/v1. For another host, put "
            "base_url together with api_key into the credentials file.",
        )
    path = parsed.path.rstrip("/") or "/v1"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _absolute(value: str | None) -> str | None:
    """Ein Ordner aus der Umgebung nur als absoluter Pfad (so verlangt es auch XDG Base
    Directory); ein relativer zeigte in das Projekt, in dem Claude Code gerade läuft."""
    return value if value and os.path.isabs(value) else None


def home_dir() -> Path:
    """Heimatverzeichnis aus der Benutzerdatenbank, nicht aus HOME, das ein Projekt setzen kann."""
    if sys.platform != "win32":
        try:
            home = pwd.getpwuid(os.getuid()).pw_dir
        except (KeyError, OSError):
            home = ""
        if home and os.path.isabs(home):
            return Path(home)
    return Path.home()


def credentials_path(environ: Mapping[str, str]) -> Path:
    """Zugangsdatei: %APPDATA%\\logovec unter Windows, sonst $XDG_CONFIG_HOME bzw. ~/.config."""
    if os.name == "nt":
        base = _absolute(environ.get("APPDATA")) or str(home_dir() / "AppData" / "Roaming")
    else:
        base = _absolute(environ.get("XDG_CONFIG_HOME")) or str(home_dir() / ".config")
    return Path(base) / "logovec" / "credentials.json"


def pending_path(environ: Mapping[str, str]) -> Path:
    """Laufender Login (device_code, Link und Code) im selben Ordner wie die Zugangsdatei."""
    return credentials_path(environ).with_name("pending-login.json")


def _text(value: Any, limit: int = 200) -> str | None:
    """Ein kurzer Text aus einer Datei oder Antwort, sonst None."""
    if isinstance(value, str) and value.strip() and len(value) <= limit and value.isprintable():
        return value.strip()
    return None


@dataclass
class Credentials:
    api_key: str
    base_url: str | None
    path: Path
    key_id: str | None = None
    key_prefix: str | None = None
    mode: str | None = None
    name: str | None = None
    created_at: str | None = None
    approved_by: str | None = None


def check_private(path: Path) -> None:
    """Eine Zugangsdatei gilt nur, wenn sie dem Nutzer gehört und kein anderer sie lesen oder
    ändern kann (unter Windows entscheiden die Rechte von %APPDATA%)."""
    if os.name == "nt":
        return
    info = path.stat()
    if info.st_uid == os.getuid() and not info.st_mode & 0o077:
        return
    raise usage_error(
        "credentials_insecure",
        f"The credentials file {path} can be read or changed by other users or belongs to "
        "another user, so the script does not use it.",
        f"If the user wrote this file themselves, they run: chmod 600 {shlex.quote(str(path))}. "
        "Otherwise run login to replace it, or logout to delete it.",
    )


def read_credentials(path: Path, strict: bool = True) -> Credentials | None:
    """Liest die Zugangsdatei: api_key, optional base_url und die Angaben zum Schlüssel.

    Mit `strict` (immer außer bei logout) nur eine private Datei des Nutzers (check_private).
    """
    if not path.is_file():
        return None
    if strict:
        try:
            check_private(path)
        except OSError:
            return None
    try:
        # utf-8-sig: Der Editor von Windows schreibt gern ein BOM an den Anfang
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        # Den Inhalt nie zeigen, er enthält den Schlüssel
        raise usage_error(
            "credentials_invalid",
            f"The credentials file {path} could not be read as JSON.",
            "Run login to replace it, logout to delete it, or set LOGOVEC_KEY instead.",
        ) from None
    key = data.get("api_key") if isinstance(data, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise usage_error(
            "credentials_invalid",
            f"The credentials file {path} has no api_key.",
            "Run login to replace it, logout to delete it, or set LOGOVEC_KEY instead.",
        )
    assert isinstance(data, dict)
    base_url = data.get("base_url")
    return Credentials(
        api_key=key.strip(),
        base_url=base_url if isinstance(base_url, str) and base_url.strip() else None,
        path=path,
        key_id=_text(data.get("key_id"), 64),
        key_prefix=_text(data.get("key_prefix"), KEY_PREFIX_LENGTH),
        mode=_text(data.get("mode"), 10),
        name=_text(data.get("name"), 60),
        created_at=_text(data.get("created_at"), 40),
        approved_by=_text(data.get("approved_by"), 120),
    )


def write_private(path: Path, data: Mapping[str, Any]) -> None:
    """Schreibt JSON atomar nur für den Nutzer: Ordner 0700, Datei 0600 (Windows bestmöglich).

    Erst in eine neue Datei im selben Ordner, dann umbenennen: Bricht das Schreiben ab, bleibt
    die alte Datei ganz, und kein anderer Nutzer kann die neue zwischendurch lesen.
    """
    folder = path.parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(folder, 0o700)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    # mkstemp legt die Datei mit 0600 an
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def remove_file(path: Path) -> bool:
    """Löscht eine Datei; True, wenn es sie gab."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


@dataclass
class Config:
    base_url: str
    api_key: str | None
    key_source: str | None
    locale: str
    key_name: str | None = None
    # Wer die Anmeldung im Browser erlaubt hat, gekürzt (aus der Zugangsdatei)
    approved_by: str | None = None

    @property
    def web_origin(self) -> str:
        """Adresse der Web-App: api.logovec.com liefert außer /v1 nur 404, die Seiten liegen
        ohne „api.“ davor."""
        parsed = urllib.parse.urlsplit(self.base_url)
        netloc = parsed.netloc
        if self.host.startswith("api."):
            netloc = netloc[len("api.") :]
        return f"{parsed.scheme}://{netloc}"

    @property
    def host(self) -> str:
        return (urllib.parse.urlsplit(self.base_url).hostname or "").lower()

    def page(self, path: str) -> str:
        """Seite der Web-App in der Sprache des Nutzers, etwa /credits."""
        return f"{self.web_origin}/{self.locale}{path}"

    @property
    def mode(self) -> str | None:
        match = KEY_PATTERN.match(self.api_key or "")
        return match.group(1) if match else None

    @property
    def key_prefix(self) -> str | None:
        return self.api_key[:KEY_PREFIX_LENGTH] if self.api_key else None

    @property
    def key_from_file(self) -> bool:
        return self.key_source is not None and self.key_source != "LOGOVEC_KEY"


def load_config(environ: Mapping[str, str]) -> Config:
    key = environ.get("LOGOVEC_KEY", "").strip() or None
    source: str | None = "LOGOVEC_KEY" if key else None
    file_url: str | None = None
    name: str | None = None
    approved_by: str | None = None
    if key is None:
        credentials = read_credentials(credentials_path(environ))
        if credentials:
            key, file_url, source = credentials.api_key, credentials.base_url, str(credentials.path)
            name, approved_by = credentials.name, credentials.approved_by
    env_url = environ.get("LOGOVEC_API_URL", "").strip()
    if env_url:
        base_url = check_base_url(env_url)
    elif file_url:
        # Basis-URL und Schlüssel stammen aus derselben Datei des Nutzers: jeder https-Host
        base_url = check_base_url(file_url, "base_url in the credentials file", any_host=True)
    else:
        base_url = DEFAULT_API_URL
    return Config(
        base_url=base_url,
        api_key=key,
        key_source=source,
        locale=detect_locale(environ),
        key_name=name,
        approved_by=approved_by,
    )


def login_config(environ: Mapping[str, str]) -> Config:
    """Für login und logout: Basis-URL wie sonst, aber ohne die Zugangsdatei zu lesen.

    Der Login geht an LOGOVEC_API_URL (nur logovec.com, api.logovec.com oder der eigene
    Rechner) oder an den Standard, nie an eine Adresse aus einer alten Zugangsdatei.
    """
    key = environ.get("LOGOVEC_KEY", "").strip() or None
    env_url = environ.get("LOGOVEC_API_URL", "").strip()
    return Config(
        base_url=check_base_url(env_url) if env_url else DEFAULT_API_URL,
        api_key=key,
        key_source="LOGOVEC_KEY" if key else None,
        locale=detect_locale(environ),
    )


def key_setup_hint(config: Config) -> str:
    """Wie der Nutzer zu einem Schlüssel kommt: zuerst die Anmeldung im Browser."""
    return (
        "Run the login command: it shows a link and a code, the user checks the code in the "
        "browser and confirms, and the key is saved in the credentials file. Alternatively (for "
        f"servers and CI) create an API key at {config.page('/account/api')} and set it as the "
        'environment variable LOGOVEC_KEY (shell profile, or the "env" block of '
        "~/.claude/settings.json), then restart Claude Code. Never paste the key into the chat."
    )


def key_rejected_hint(config: Config, revoked: bool) -> str:
    """Hinweis, wenn die API den Schlüssel ablehnt (unbekannt oder widerrufen)."""
    state = "was revoked" if revoked else "is not known to the API"
    keys = config.page("/account/api")
    if config.key_from_file:
        return (
            f"The key in the credentials file {config.key_source} {state}. Run login to connect "
            "again in the browser (the new key replaces it), or logout to delete the file."
        )
    return (
        f"The key in LOGOVEC_KEY {state}. Create a new one at {keys} and update LOGOVEC_KEY, or "
        "remove the variable, restart Claude Code and run login."
    )


def require_key(config: Config) -> str:
    if not config.api_key:
        raise usage_error("key_missing", "No Logovec API key found.", key_setup_hint(config))
    if not KEY_PATTERN.match(config.api_key):
        if config.key_from_file:
            hint = (
                f"The api_key in {config.key_source} is damaged. Run login to replace the file, "
                "or logout to delete it."
            )
        else:
            setup = key_setup_hint(config)
            hint = f"Check LOGOVEC_KEY for missing characters, quotes or spaces. {setup}"
        raise usage_error(
            "key_invalid",
            "The API key does not look like a Logovec key (lv_live_… or lv_test_… with 32 "
            "letters and digits).",
            hint,
        )
    return config.api_key


# Fehlertexte: was der Nutzer tun kann; die Erklärung steht in `detail` der API


def hint_for(code: str, config: Config) -> str | None:
    """Hinweis zu einem Fehlercode der API oder eines Jobs."""
    keys = config.page("/account/api")
    credits = config.page("/credits")
    hints = {
        "unauthorized": key_rejected_hint(config, revoked=False),
        "key_revoked": key_rejected_hint(config, revoked=True),
        "insufficient_credits": (
            f"Not enough credits. Credits can be bought at {credits} (business customers only). "
            f"Previews and color estimates stay free up to {FREE_PER_DAY} per day."
        ),
        "test_mode_restricted": (
            "Test keys produce vector files only for the sample images (see the samples "
            "command); your own images give a preview and palette. Use a live key for files; "
            "jobs of a test key cannot be unlocked with a live key, so start with a new preview."
        ),
        "free_quota_exceeded": (
            f"The {FREE_PER_DAY} free previews and color estimates per day are used up for this "
            "test key. The allowance restarts 24 hours after the first call (resets_at in "
            "status); do not retry before."
        ),
        "rate_limited": "Too many requests per minute. Wait retry_after_s seconds, then retry.",
        "too_many_jobs": (
            "At most 5 jobs run at once per key. Wait until one has finished (job <id> --wait), "
            "then retry."
        ),
        "job_not_unlocked": (
            "This job is a preview. Unlock it first with the unlock command "
            "(1 credit in live mode, ask the user)."
        ),
        "job_not_ready": "The job has not finished or has failed. Check it with: job <id> --wait",
        "not_found": (
            "Unknown or expired job (previews last 24 hours, results 30 days), or it belongs to "
            "the other key mode: jobs of a test key cannot be read or unlocked with a live key "
            "and vice versa."
        ),
        "unknown_pantone": (
            "This Pantone name is not in the library. Use one of `suggestions` or search with "
            "the pantone command."
        ),
        "hex_required": 'Give a hex value with the color, e.g. --color "PANTONE 286 C=#2244AA".',
        "invalid_name": f"Spot color names: letters, digits and . , + - / & ' ( ) #, at most "
        f"{SPOT_NAME_MAX} characters.",
        "too_large": f"Files may be at most {MAX_BYTES // (1024 * 1024)} MB.",
        "unsupported_image": f"Supported: {SUPPORTED_TEXT}.",
        "image_fetch_failed": (
            "Logovec could not load the URL. Download the image and pass the local file instead."
        ),
        "blocked_url": "The URL points to an internal network. Pass a local file instead.",
        "estimate_timeout": (
            "The estimate took too long. Try again in a few seconds (each try counts towards the "
            "free allowance)."
        ),
        "internal": "Server error. Try again later.",
        "idempotency_mismatch": (
            "The request key belongs to another request. Run the same command again."
        ),
        "unavailable": (
            "This job lacks the intermediate data for this change. Upload the image again "
            "(preview, then unlock, or vectorize) and make the change on the new job; the same "
            "image costs nothing again while its unlocked result is valid."
        ),
        # Fehler eines Jobs aus dem Eingang der Engine (engine.intake)
        "font_missing": (
            "A font is not embedded (name in error_detail). Save the PDF with embedded fonts or "
            "with text converted to outlines."
        ),
        "vector_unsupported": (
            "The PDF or AI contains something Logovec cannot convert yet (see error_detail). "
            "Export the logo as a high-resolution PNG and vectorize that instead."
        ),
        "too_many_pages": (
            "The file has too many pages (limit in error_detail). Save only the page with the "
            "logo as a PDF and try again."
        ),
        "too_many_images": (
            "The PDF or AI embeds too many different images (limit in error_detail). Save only "
            "the logo, or export it as PNG and vectorize that."
        ),
        "ai_without_pdf": "Save the AI file in Illustrator with “Create PDF Compatible File”.",
        "too_many_pixels": "The image has more than 40 megapixels. Scale it down first.",
        "too_complex": (
            "Too complex for automatic vectorization. Try a smaller crop or fewer colors "
            "(--max-colors)."
        ),
        "unreadable": "The file is damaged or cannot be read.",
        "unsupported": f"Supported: {SUPPORTED_TEXT}.",
        "aspect_ratio": "The long side may be at most 1,000 times the short side.",
        # Anmeldung im Browser (POST /v1/device/token)
        "authorization_pending": (
            "The user has not confirmed the code in the browser yet and does not see this output. "
            "Write the link verification_uri_complete and the code user_code as plain text in "
            "your reply first, then run login --wait again (until expires_at)."
        ),
        "slow_down": "Logovec asked to poll less often. Run login --wait again.",
        "access_denied": (
            "The login was denied in the browser or could not be completed (see detail; for "
            "example the account already has the maximum number of active keys, unused ones can "
            f"be revoked at {keys}). If that was a mistake or is solved, run login again for a "
            "new code."
        ),
        "expired_token": (
            "The code has expired (codes are valid for 10 minutes). Run login again for a new code."
        ),
        "invalid_grant": (
            "The code is unknown or was already used. Run login again. If the user had confirmed "
            "it, a key may exist that never reached this computer; it can be revoked at "
            f"{keys}."
        ),
    }
    return hints.get(code)


# Fehler einer einzelnen Datei eines Jobs (files.<format>.error); `unavailable` heißt dort etwas
# anderes als als Fehler der API (409 bei export: Zwischenstand fehlt)
FILE_HINTS = {
    "unavailable": (
        "This format is not available for this job (for PDF or AI with text or vectors there "
        "is no SVG). Choose pdf, ai or zip."
    ),
}


def file_hint(code: str, config: Config) -> str | None:
    return FILE_HINTS.get(code) or hint_for(code, config)


# HTTP


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Die API leitet nie um; eine Umleitung wäre ein Fehler der Basis-URL."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """Downloads folgen Umleitungen nur zu https (oder zum eigenen Rechner)."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if not _allowed_file_url(newurl):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _allowed_file_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    return parsed.scheme == "https" or (parsed.scheme == "http" and host in LOCAL_HOSTS)


def network_error(error: BaseException, config: Config) -> CliError:
    reason = getattr(error, "reason", error)
    text = str(reason) or type(reason).__name__
    host = config.host
    if "Tunnel connection failed" in text or isinstance(reason, PermissionError):
        code = "network_blocked"
        hint = (
            f"A proxy or the Claude Code sandbox blocked {host}. Allow it in "
            f'~/.claude/settings.json under sandbox.network.allowedDomains (["{host}"]).'
        )
    elif "CERTIFICATE_VERIFY_FAILED" in text:
        code = "tls_error"
        hint = (
            "The TLS certificate could not be verified. With Python from python.org on macOS, "
            "run “Install Certificates.command” once."
        )
    else:
        code = "network_error"
        hint = (
            f"Could not reach {host}. Check the internet connection; in the Claude Code sandbox "
            f"allow {host} under sandbox.network.allowedDomains."
        )
    return CliError(
        EXIT_API, {"code": code, "detail": f"{type(reason).__name__}: {text}", "hint": hint}
    )


def _retry_pause(headers: Message | None) -> float:
    value = headers.get("Retry-After") if headers is not None else None
    if value and value.strip().isdigit():
        return float(min(int(value.strip()), 30))
    return RETRY_PAUSE_S


def api_error(status: int, headers: Message | None, data: bytes, config: Config) -> CliError:
    """Problem Details (RFC 9457) der API als Fehler, mit Hinweis für die wichtigen Codes."""
    problem: dict[str, Any] = {}
    try:
        parsed = json.loads(data.decode("utf-8")) if data else {}
        if isinstance(parsed, dict):
            problem = parsed
    except ValueError:
        problem = {}
    error: dict[str, Any] = {"status": status}
    if 300 <= status < 400:
        location = headers.get("Location", "") if headers is not None else ""
        target = urllib.parse.urlsplit(location).hostname or location or "?"
        error.update(
            code="unexpected_redirect",
            detail=f"The API answered with a redirect to {target}; it was not followed and the "
            "key was not sent there.",
            hint="Check LOGOVEC_API_URL; the default is https://logovec.com/v1.",
        )
        return CliError(EXIT_API, error)
    # `error` steht bei OAuth-Antworten (Device-Flow) mit demselben Wert wie `code` da
    code = problem.get("code") or problem.get("error")
    error["code"] = code if isinstance(code, str) and code else f"http_{status}"
    for name in ("title", "detail", "errors", "param", "value", "suggestions", "interval"):
        if name in problem:
            error[name] = problem[name]
    if "detail" not in error:
        error["detail"] = f"HTTP {status} without problem details."
    if status == 429 and error["code"] == "rate_limited" and headers is not None:
        # Nur beim Minutenlimit: RateLimit-Reset steht an jeder Antwort und gilt nur dafür, nicht
        # für das Tageskontingent (free_quota_exceeded) oder laufende Jobs (too_many_jobs)
        retry = headers.get("Retry-After") or headers.get("RateLimit-Reset")
        if retry and retry.strip().isdigit():
            error["retry_after_s"] = int(retry.strip())
    hint = hint_for(error["code"], config)
    if hint:
        error["hint"] = hint
    return CliError(EXIT_API, error)


def encode_multipart(
    fields: list[tuple[str, str]], file: tuple[str, str, bytes]
) -> tuple[bytes, str]:
    """multipart/form-data wie ein Browser: Textfelder und eine Datei unter `image`."""
    boundary = f"----logovec-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        )
        chunks.append(value.encode("utf-8") + b"\r\n")
    filename, content_type, data = file
    # Anführungszeichen und Zeilenumbrüche wie in HTML5 maskieren; der Rest bleibt UTF-8
    quoted = filename.replace('"', "%22").replace("\r", "%0D").replace("\n", "%0A")
    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{quoted}"'
            f"\r\nContent-Type: {content_type}\r\n\r\n"
        ).encode()
    )
    chunks.append(data + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


@dataclass
class Body:
    data: bytes
    content_type: str


def json_body(value: Mapping[str, Any]) -> Body:
    return Body(json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json")


class Client:
    """Anfragen an die API; der Schlüssel geht nur an den Host der Basis-URL."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._api = urllib.request.build_opener(_NoRedirect())
        self._files = urllib.request.build_opener(_SafeRedirect())

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Body | None = None,
        wait: int = 0,
        idempotency_key: str | None = None,
        auth: bool = True,
        retries: int | None = None,
        timeout_s: float | None = None,
    ) -> Any:
        """Antwort als JSON; Fehler als CliError."""
        return self.call(
            method,
            path,
            query=query,
            body=body,
            wait=wait,
            idempotency_key=idempotency_key,
            auth=auth,
            retries=retries,
            timeout_s=timeout_s,
        )[1]

    def call(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Body | None = None,
        wait: int = 0,
        idempotency_key: str | None = None,
        auth: bool = True,
        retries: int | None = None,
        timeout_s: float | None = None,
    ) -> tuple[int, Any]:
        """HTTP-Status und JSON der Antwort.

        Nach einem Netz- oder Serverfehler einmal wiederholt werden nur Anfragen, die das
        gefahrlos vertragen: GET und DELETE, POST mit Idempotency-Key oder mit ausdrücklichem
        `retries` (unlock bucht nie doppelt, export ist kostenlos). Eine Farbschätzung zählt
        dagegen jedes Mal aufs Tageskontingent und wird nicht wiederholt.
        """
        if retries is None:
            retries = 1 if method in ("GET", "DELETE") or idempotency_key else 0
        url = self.config.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Language": self.config.locale,
        }
        if body is not None:
            headers["Content-Type"] = body.content_type
        if wait > 0:
            headers["Prefer"] = f"wait={min(wait, MAX_WAIT_S)}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        key = require_key(self.config) if auth else None
        attempt = 0
        while True:
            request = urllib.request.Request(
                url, data=body.data if body else None, method=method, headers=headers
            )
            if key:
                # Nicht an Umleitungen weitergeben (die ohnehin nicht verfolgt werden)
                request.add_unredirected_header("Authorization", f"Bearer {key}")
            response_headers: Message | None = None
            try:
                timeout = timeout_s if timeout_s is not None else wait + 30
                with self._api.open(request, timeout=timeout) as response:
                    status, response_headers, data = (
                        response.status,
                        response.headers,
                        response.read(),
                    )
            except urllib.error.HTTPError as error:
                status, response_headers = error.code, error.headers
                try:
                    data = error.read()
                except (OSError, http.client.HTTPException):
                    data = b""
            except (OSError, http.client.HTTPException) as error:
                # Verbindungsfehler und Zeitüberschreitung; POST /vectorize mit demselben
                # Idempotency-Key
                if attempt < retries:
                    attempt += 1
                    time.sleep(RETRY_PAUSE_S)
                    continue
                raise network_error(error, self.config) from None
            if status >= 500 and attempt < retries:
                attempt += 1
                time.sleep(_retry_pause(response_headers))
                continue
            if status >= 300:
                raise api_error(status, response_headers, data, self.config)
            if not data:
                return status, {}
            try:
                return status, json.loads(data.decode("utf-8"))
            except ValueError:
                raise CliError(
                    EXIT_API,
                    {
                        "code": "invalid_response",
                        "status": status,
                        "detail": "The API answered without JSON.",
                    },
                ) from None

    def download(
        self, url: str, directory: Path, fallback_name: str, sha256: str | None = None
    ) -> Path:
        """Lädt einen signierten Link ohne Schlüssel herunter; überschreibt nie eine Datei."""
        if not _allowed_file_url(url):
            raise CliError(
                EXIT_API, {"code": "download_failed", "detail": "The file link does not use https."}
            )
        attempt = 0
        while True:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                with self._files.open(request, timeout=120) as response:
                    name = filename_from_disposition(response.headers.get("Content-Disposition"))
                    # Mit Prüfsumme nicht zusammenlegen: Bei falscher Prüfsumme wird die Datei
                    # gelöscht, und das darf nie eine schon vorhandene sein
                    path = save_new(
                        directory,
                        name or fallback_name,
                        _chunks(response),
                        dedupe=sha256 is None,
                    )
            except urllib.error.HTTPError as error:
                if error.code >= 500 and attempt < 1:
                    attempt += 1
                    time.sleep(RETRY_PAUSE_S)
                    continue
                raise CliError(
                    EXIT_API,
                    {
                        "code": "download_failed",
                        "status": error.code,
                        "detail": f"Download failed with HTTP {error.code}.",
                        "hint": "Links expire with the job (expires_at). Check the job with "
                        "the job command.",
                    },
                ) from None
            except (OSError, http.client.HTTPException) as error:
                if isinstance(error, FileTooLarge):
                    raise CliError(
                        EXIT_API, {"code": "download_failed", "detail": "The file is too large."}
                    ) from None
                if attempt < 1 and not isinstance(error, PermissionError):
                    attempt += 1
                    time.sleep(RETRY_PAUSE_S)
                    continue
                if isinstance(error, PermissionError) or getattr(error, "filename", None):
                    raise usage_error(
                        "write_failed",
                        f"Could not write to {directory}: {error}",
                        "Choose a writable folder with --out (inside the working directory "
                        "when the sandbox is on).",
                    ) from None
                raise network_error(error, self.config) from None
            if sha256 and file_sha256(path) != sha256:
                path.unlink()
                raise CliError(
                    EXIT_API,
                    {
                        "code": "download_failed",
                        "detail": "The downloaded file has the wrong checksum.",
                    },
                )
            return path


class FileTooLarge(OSError):
    pass


def _chunks(response: IO[bytes]) -> Iterator[bytes]:
    total = 0
    while True:
        chunk = response.read(64 * 1024)
        if not chunk:
            return
        total += len(chunk)
        if total > MAX_DOWNLOAD_BYTES:
            raise FileTooLarge("download too large")
        yield chunk


# Dateien


def safe_filename(name: str) -> str:
    """Nur der Dateiname, ohne Pfad und ohne Zeichen, die Dateisysteme ablehnen."""
    base = re.split(r"[\\/]", name)[-1]
    base = re.sub(r'[\x00-\x1f\x7f:*?"<>|]+', "_", base).strip().lstrip(".")
    return base[:150]


def filename_from_disposition(header: str | None) -> str | None:
    """Dateiname aus Content-Disposition, bevorzugt filename* (RFC 6266)."""
    if not header:
        return None
    match = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", header, re.IGNORECASE)
    if match:
        name = urllib.parse.unquote(match.group(1).strip())
    else:
        match = re.search(r'filename\s*=\s*"([^"]*)"', header, re.IGNORECASE) or re.search(
            r"filename\s*=\s*([^;]+)", header, re.IGNORECASE
        )
        name = match.group(1).strip() if match else ""
    return safe_filename(name) or None


def save_new(directory: Path, filename: str, chunks: Iterator[bytes], dedupe: bool = False) -> Path:
    """Schreibt in eine neue Datei; gibt es den Namen schon, mit -2, -3 … davor.

    Mit `dedupe` bleibt eine schon vorhandene Datei gleichen Namens und gleichen Inhalts die
    einzige: Ein zweiter Download desselben Ergebnisses legt dann kein -2 an.
    """
    directory.mkdir(parents=True, exist_ok=True)
    name = safe_filename(filename) or "logovec"
    stem, dot, suffix = name.rpartition(".")
    if not dot or not stem:
        stem, suffix = name, ""
    taken: list[Path] = []
    for number in range(1, 1000):
        candidate = name if number == 1 else f"{stem}-{number}" + (f".{suffix}" if suffix else "")
        path = directory / candidate
        try:
            handle = path.open("xb")
        except FileExistsError:
            taken.append(path)
            continue
        try:
            with handle:
                for chunk in chunks:
                    handle.write(chunk)
        except BaseException:
            path.unlink()
            raise
        same = identical_file(path, taken) if dedupe else None
        if same is not None:
            path.unlink()
            return same.resolve()
        return path.resolve()
    raise usage_error("write_failed", f"Too many files named {name} in {directory}.")


def identical_file(path: Path, candidates: list[Path]) -> Path | None:
    """Eine der Dateien mit demselben Inhalt wie `path`, sonst None."""
    size = path.stat().st_size
    digest: str | None = None
    for candidate in candidates:
        try:
            if not candidate.is_file() or candidate.stat().st_size != size:
                continue
            digest = digest or file_sha256(path)
            if file_sha256(candidate) == digest:
                return candidate
        except OSError:
            continue
    return None


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sniff_format(head: bytes) -> str | None:
    """Format an den ersten Bytes, wie die API es erkennt; AI ist PDF."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if head.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if head[0:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    if head[0:6] in (b"GIF87a", b"GIF89a"):
        return "GIF"
    if head[0:2] == b"BM":
        return "BMP"
    if head[0:4] in (b"II*\x00", b"MM\x00*"):
        return "TIFF"
    if head[4:8] == b"ftyp" and head[8:12] in (
        b"heic",
        b"heix",
        b"heim",
        b"heis",
        b"hevc",
        b"hevx",
        b"mif1",
        b"msf1",
    ):
        return "HEIF"
    if head.startswith(b"%PDF-"):
        return "PDF"
    return None


@dataclass
class ImageInput:
    """Bild als lokale Datei oder als http(s)-Adresse, die Logovec selbst lädt."""

    stem: str
    path: Path | None = None
    url: str | None = None
    data: bytes | None = None
    mime: str | None = None


def load_image(argument: str) -> ImageInput:
    if re.match(r"^https?://", argument, re.IGNORECASE):
        parsed = urllib.parse.urlsplit(argument)
        if not parsed.hostname:
            raise usage_error("invalid_url", f"Not a valid image URL: {argument}")
        stem = Path(urllib.parse.unquote(parsed.path)).stem
        return ImageInput(stem=safe_filename(stem) or "image", url=argument)
    path = Path(argument).expanduser()
    if not path.is_file():
        raise usage_error(
            "file_not_found",
            f"No such file: {path}",
            "Check the path; a relative path starts in the working directory. Quote paths with "
            "spaces.",
        )
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise usage_error(
            "too_large",
            f"The file has {size / 1024 / 1024:.1f} MB; Logovec accepts at most "
            f"{MAX_BYTES // (1024 * 1024)} MB.",
            "Save the image smaller or more strongly compressed (for example as PNG with fewer "
            "pixels), then try again.",
        )
    data = path.read_bytes()
    kind = sniff_format(data[:16])
    if kind is None:
        raise usage_error(
            "unsupported_image",
            f"Unsupported file format. Supported: {SUPPORTED_TEXT}.",
            "Convert the file to PNG first (EPS, SVG and office documents are not accepted).",
        )
    return ImageInput(stem=path.stem, path=path.resolve(), data=data, mime=MIME_TYPES[kind])


def request_key(image: ImageInput, fields: Mapping[str, Any]) -> str:
    """Idempotency-Key aus Bild, Dateiname und Parametern.

    Derselbe Befehl ergibt denselben Key: Wird ein Lauf abgebrochen (Esc, Zeitgrenze des
    Bash-Werkzeugs) und wiederholt, findet die API binnen 24 Stunden denselben Job wieder und
    bucht nichts doppelt. Der Server prüft dazu Bild und Felder (requestHash); der Dateiname
    steht nur hier drin, damit ein umbenanntes Bild seine eigenen Downloads bekommt.
    """
    if image.url is not None:
        source = {"url": image.url}
    else:
        assert image.path is not None and image.data is not None
        source = {"sha256": hashlib.sha256(image.data).hexdigest(), "name": image.path.name}
    material = json.dumps(
        {"v": 1, "image": source, "fields": fields}, sort_keys=True, ensure_ascii=False
    )
    return "lvcc-" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def output_dir(out: str | None, image: ImageInput | None, fallback: str) -> Path:
    """--out, sonst ein Ordner <name>-logovec neben dem Bild bzw. im Arbeitsordner."""
    if out:
        return Path(out).expanduser().resolve()
    if image is not None and image.path is not None:
        return image.path.parent / f"{image.path.stem}-logovec"
    name = safe_filename(fallback) or "logovec"
    return Path.cwd().resolve() / f"{name}-logovec"


# Optionen


def parse_formats(value: str) -> list[str]:
    formats: list[str] = []
    for part in value.split(","):
        name = part.strip().lower()
        if not name:
            continue
        if name not in EXPORT_FORMATS:
            raise usage_error(
                "invalid_option", f"Unknown format {name!r}; possible: {', '.join(EXPORT_FORMATS)}."
            )
        if name not in formats:
            formats.append(name)
    if not formats:
        raise usage_error("invalid_option", "--formats needs at least one format.")
    return formats


def parse_color(value: str) -> dict[str, str]:
    """--color: „#RRGGBB“, „#RRGGBB=Name“, Pantone-Name oder „Pantone-Name=#RRGGBB“."""
    text = value.strip()
    left, sep, right = text.partition("=")
    left, right = left.strip(), right.strip()
    if left.startswith("#"):
        if not HEX_PATTERN.match(left):
            raise usage_error("invalid_option", f"Invalid hex color {left!r}; use #RRGGBB.")
        color = {"hex": left.lower()}
        if sep:
            if not right or len(right) > SPOT_NAME_MAX:
                raise usage_error(
                    "invalid_option", f"Color name must have 1 to {SPOT_NAME_MAX} characters."
                )
            color["name"] = right
        return color
    if not left or len(left) > SPOT_NAME_MAX:
        raise usage_error("invalid_option", f"Invalid color {value!r}.")
    color = {"pantone": left}
    if sep:
        if not HEX_PATTERN.match(right):
            raise usage_error("invalid_option", f"Invalid hex color {right!r}; use #RRGGBB.")
        color["hex"] = right.lower()
    return color


def parse_metadata(values: list[str]) -> dict[str, str]:
    metadata: dict[str, str] = {}
    for item in values:
        key, sep, value = item.partition("=")
        if not sep or not METADATA_KEY_PATTERN.match(key) or len(value) > 500:
            raise usage_error(
                "invalid_option",
                f"Invalid --metadata {item!r}; use key=value (key: letters, digits, _ . -, "
                "up to 40 characters; value up to 500).",
            )
        metadata[key] = value
    if len(metadata) > 20:
        raise usage_error("invalid_option", "At most 20 --metadata keys.")
    return metadata


def vectorize_fields(args: argparse.Namespace, preview: bool) -> dict[str, Any]:
    """Parameter für POST /v1/vectorize; fehlende gelten als Standard der API."""
    fields: dict[str, Any] = {}
    if args.filename:
        if len(args.filename) > 120:
            raise usage_error("invalid_option", "--filename may have at most 120 characters.")
        fields["filename"] = args.filename
    if args.formats:
        fields["formats"] = parse_formats(args.formats)
    if args.color:
        if len(args.color) > MAX_GIVEN:
            raise usage_error("invalid_option", f"At most {MAX_GIVEN} --color values.")
        fields["colors"] = [parse_color(value) for value in args.color]
    for name in (
        "color_strategy",
        "color_output",
        "pantone_library",
        "detail",
        "layering",
        "background",
        "text",
    ):
        if getattr(args, name):
            fields[name] = getattr(args, name)
    if args.max_colors is not None:
        fields["max_colors"] = args.max_colors
    if args.width_mm is not None:
        fields["width_mm"] = args.width_mm
    if args.solid_gradients:
        fields["solid_gradients"] = True
    if args.metadata:
        fields["metadata"] = parse_metadata(args.metadata)
    if preview:
        fields["preview"] = True
    unknown = set(fields) - set(VECTORIZE_PARAMS)
    if unknown:  # pragma: no cover - Schutz gegen Tippfehler im Skript
        raise AssertionError(f"unknown parameters {sorted(unknown)}")
    return fields


def as_form_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return ",".join(value)
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def image_body(image: ImageInput, fields: Mapping[str, Any]) -> Body:
    """Datei als multipart/form-data, eine Adresse als JSON mit `image_url`."""
    if image.url is not None:
        return json_body({"image_url": image.url, **fields})
    assert image.path is not None and image.data is not None and image.mime is not None
    form = [(name, as_form_value(value)) for name, value in fields.items()]
    data, content_type = encode_multipart(form, (image.path.name, image.mime, image.data))
    return Body(data, content_type)


# Jobs


def check_job_id(value: str) -> str:
    if not JOB_ID_PATTERN.match(value):
        raise usage_error(
            "invalid_job_id", f"Not a Logovec job id: {value!r} (job_ followed by 26 characters)."
        )
    return value


def job_summary(job: Mapping[str, Any]) -> dict[str, Any]:
    """Der Job ohne signierte Links; Dateien stehen nach dem Download mit Pfad da."""
    keys = (
        "id",
        "mode",
        "status",
        "preview",
        "credits_charged",
        "created_at",
        "finished_at",
        "expires_at",
        "error",
        "error_detail",
        "image",
        "image_kind",
        "upscale",
        "quality",
        "gradients",
        "detected_colors",
        "document",
        "palette",
        "settings",
        "output",
        "metadata",
    )
    summary = {key: job[key] for key in keys if key in job}
    files = job.get("files") or {}
    summary["files"] = {
        name: {"status": info.get("status"), "error": info.get("error")}
        for name, info in files.items()
        if isinstance(info, dict)
    }
    return summary


def resume_command(job_id: str, directory: Path | None) -> str:
    """Befehl, mit dem ein noch laufender Job später weitergeht (kostenlos)."""
    command = f"job {job_id} --wait --download"
    return command + (f" --out {shlex.quote(str(directory))}" if directory is not None else "")


def wait_for_job(
    client: Client,
    job: dict[str, Any],
    deadline: float,
    timeout_s: int,
    directory: Path | None = None,
) -> dict[str, Any]:
    """Fragt mit `Prefer: wait` nach, bis der Job fertig ist oder die Zeit um ist."""
    job_id = str(job.get("id", ""))
    while job.get("status") not in FINAL_STATUSES:
        if job.get("status") not in JOB_STATUSES:
            raise CliError(
                EXIT_API,
                {
                    "code": "invalid_response",
                    "detail": f"Unknown job status {job.get('status')!r}.",
                },
            )
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            error: dict[str, Any] = {
                "code": "timeout",
                "detail": f"Job {job_id} is still {job.get('status')} after {timeout_s} s.",
                "job_id": job_id,
                "hint": f"The job keeps running at Logovec. Continue with: "
                f"{resume_command(job_id, directory)} (free; do not start the job again).",
            }
            if directory is not None:
                error["out_dir"] = str(directory)
            raise CliError(EXIT_API, error)
        started = time.monotonic()
        try:
            job = client.request(
                "GET", f"/jobs/{job_id}", wait=max(1, min(MAX_WAIT_S, int(remaining)))
            )
        except CliError as error:
            error.error.setdefault("job_id", job_id)
            raise
        if job.get("status") not in FINAL_STATUSES and time.monotonic() - started < 1:
            # Der Server hat nicht gewartet; nicht im Takt nachfragen
            time.sleep(min(2.0, max(0.0, deadline - time.monotonic())))
    return job


def job_failure(job: Mapping[str, Any], config: Config) -> CliError:
    error = job.get("error")
    code = str(error.get("code") or "internal") if isinstance(error, dict) else "internal"
    failure: dict[str, Any] = {
        "code": code,
        "job_id": job.get("id"),
        "detail": job.get("error_detail"),
    }
    hint = hint_for(code, config)
    if hint:
        failure["hint"] = hint
    return CliError(EXIT_API, failure)


def collect_files(
    client: Client, job: Mapping[str, Any], directory: Path, download: bool = True
) -> tuple[list[dict[str, Any]], list[str]]:
    """Lädt Vorschau oder Dateien des fertigen Jobs; liefert Pfade und Warnungen."""
    downloads: list[dict[str, Any]] = []
    warnings: list[str] = []
    image = job.get("image") if isinstance(job.get("image"), dict) else {}
    stem = safe_filename(str((image or {}).get("filename") or "")) or "logovec"
    if job.get("preview"):
        url = job.get("preview_url")
        if download and isinstance(url, str):
            path = client.download(url, directory, f"{stem}_preview.png")
            downloads.append({"kind": "preview", "path": str(path)})
        return downloads, warnings
    for name, info in (job.get("files") or {}).items():
        if not isinstance(info, dict):
            continue
        if info.get("status") == "failed":
            error = info.get("error") or "internal"
            hint = file_hint(str(error), client.config)
            warnings.append(f"{name}: failed ({error})" + (f" – {hint}" if hint else ""))
            continue
        url = info.get("url")
        if download and info.get("status") == "succeeded" and isinstance(url, str):
            fallback = f"{stem}.zip" if name == "zip" else f"{stem}_vector.{name}"
            path = client.download(url, directory, fallback)
            downloads.append({"kind": "file", "format": name, "path": str(path)})
    return downloads, warnings


def job_result(
    command: str,
    client: Client,
    job: dict[str, Any],
    directory: Path,
    download: bool = True,
) -> dict[str, Any]:
    if job.get("status") == "failed":
        raise job_failure(job, client.config)
    # Nur fertige Jobs laden: Sonst lüde `job --wait --download` danach dieselben Dateien noch
    # einmal
    finished = job.get("status") in FINAL_STATUSES
    try:
        downloads, warnings = collect_files(client, job, directory, download and finished)
    except CliError as error:
        error.error.setdefault("job_id", job.get("id"))
        raise
    result: dict[str, Any] = {"ok": True, "command": command, "job": job_summary(job)}
    if downloads:
        result["out_dir"] = str(directory)
        result["downloads"] = downloads
    if warnings:
        result["warnings"] = warnings
    job_id = job.get("id")
    steps: list[str] = []
    if not finished:
        steps.append(f"Wait and download: {resume_command(str(job_id), directory)}")
    elif job.get("preview"):
        if not download:
            steps.append(f"Download the preview PNG: job {job_id} --download")
        if job.get("mode") == "test":
            steps.append(
                "Test key: own images only give a preview and palette; vector files are only "
                "available for the sample images (samples command). A live key cannot unlock "
                "this job; with a live key, run preview again."
            )
        else:
            steps.append(
                f"For vector files: unlock {job_id} --yes (1 credit in live mode; ask the user "
                "first)."
            )
    else:
        if not download:
            steps.append(f"Download the files: job {job_id} --download")
        steps.append(f"Change colors, formats or width for free: export {job_id} …")
    result["next"] = steps
    if job.get("palette"):
        result["pantone_notice"] = PANTONE_NOTICE
    return result


# Befehle


@dataclass
class Context:
    config: Config
    client: Client
    environ: Mapping[str, str] = field(default_factory=dict)
    # Für die Meldung bei einem Abbruch: der Job, sobald es ihn gibt, und sein Ordner
    job_id: str | None = None
    out_dir: Path | None = None
    # Weitere Geheimnisse dieses Laufs (device_code, neuer Schlüssel), in Ausgaben geschwärzt
    secrets: list[str] = field(default_factory=list)
    # Hinweis bei einem Abbruch statt des Hinweises zu Jobs
    resume: str | None = None


def account(ctx: Context) -> dict[str, Any]:
    data = ctx.client.request("GET", "/account")
    return data if isinstance(data, dict) else {}


def available_credits(data: Mapping[str, Any]) -> Any:
    credits = data.get("credits")
    return credits.get("available") if isinstance(credits, dict) else None


def confirm_cost(ctx: Context, args: argparse.Namespace, action: str) -> None:
    """Im Live-Modus kostet `action` 1 Credit: ohne --yes abbrechen, mit Guthaben in der Meldung."""
    require_key(ctx.config)
    if ctx.config.mode != "live" or args.yes:
        return
    data = account(ctx)
    available = available_credits(data)
    raise usage_error(
        "confirmation_required",
        f"{action} costs 1 credit in live mode (no charge if the same image was already unlocked "
        f"in this account and its result has not expired). Available credits: {available}.",
        "Tell the user the cost and balance and ask for explicit confirmation; only then run "
        "the same command again with --yes.",
        mode="live",
        cost_credits=1,
        credits_available=available,
        buy_credits=ctx.config.page("/credits"),
    )


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def confirm_quota(ctx: Context, args: argparse.Namespace, paid_command: str) -> list[str]:
    """Vorschau und Farbschätzung: über dem freien Tageskontingent kosten sie im Live-Modus.

    `preview` und `estimate` buchen nie wissentlich: Ist das Kontingent aufgebraucht oder lässt
    es sich nicht lesen, brechen sie ab (fail-closed). Mit Credits geht es nur über
    `paid-preview` bzw. `paid-estimate` mit --yes; diese Befehle erlaubt der Skill nicht vorab.
    Das Kontingent teilen sich alle Live-Schlüssel des Kontos; zwischen Prüfung und Aufruf kann
    ein anderer Schlüssel es aufbrauchen, deshalb die Warnung kurz vor der Grenze.
    """
    require_key(ctx.config)
    if ctx.config.mode != "live":
        return []
    if getattr(args, "paid", False):
        if getattr(args, "yes", False):
            return []
        data = account(ctx)
        raise usage_error(
            "confirmation_required",
            f"{paid_command} may cost credits in live mode: beyond the {FREE_PER_DAY} free "
            f"previews and color estimates per day, each started block of {CALLS_PER_CREDIT} "
            "calls costs 1 credit.",
            "Tell the user the cost and balance and ask for explicit confirmation; only then run "
            "the same command again with --yes.",
            mode="live",
            cost_credits=1,
            credits_available=available_credits(data),
            buy_credits=ctx.config.page("/credits"),
        )
    data = account(ctx)
    limits = data.get("limits") if isinstance(data.get("limits"), dict) else {}
    per_day = _count((limits or {}).get("free_previews_per_day"))
    used = _count((limits or {}).get("free_previews_used"))
    command = "preview" if paid_command == "paid-preview" else "estimate"
    hint = (
        "Tell the user that further previews and color estimates cost 1 credit per started "
        f"block of {CALLS_PER_CREDIT} calls, with the balance; only after a clear yes run the "
        f"same arguments with {paid_command} instead of {command}, plus --yes. Or wait until "
        "free_previews_reset."
    )
    if per_day is None or used is None:
        raise usage_error(
            "confirmation_required",
            "The free allowance for previews and color estimates could not be read from "
            "/v1/account, so this call might cost credits.",
            hint,
            mode="live",
            credits_available=available_credits(data),
        )
    if used >= per_day:
        raise usage_error(
            "confirmation_required",
            f"The {per_day} free previews and color estimates of the day are used up; each "
            f"further block of {(limits or {}).get('extra_previews_per_credit')} calls costs "
            "1 credit.",
            hint,
            mode="live",
            cost_credits=1,
            credits_available=available_credits(data),
            free_previews_reset=(limits or {}).get("free_previews_reset"),
        )
    left = per_day - used
    if left <= CALLS_PER_CREDIT:
        return [
            f"Only {left} free previews and color estimates are left today (shared by all live "
            f"keys of the account). Beyond that, {command} stops and asks before credits are "
            "used."
        ]
    return []


def cmd_status(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    data = account(ctx)
    limits = data.get("limits") or {}
    per_day = limits.get("free_previews_per_day")
    used = limits.get("free_previews_used")
    mode = data.get("mode")
    if mode == "test":
        costs = {
            "all": "Test key: no credits are ever charged.",
            "vectorize": "Vector files only for the sample images; own images give a preview "
            "and palette.",
            "preview_and_estimate": f"Free up to {per_day} per day, then blocked until the "
            "allowance restarts.",
        }
    else:
        costs = {
            "preview_and_estimate": f"Free up to {per_day} per day; beyond that preview and "
            "estimate stop and ask, and only paid-preview or paid-estimate with --yes go on at "
            f"1 credit per started block of {limits.get('extra_previews_per_credit')} calls.",
            "vectorize": "1 credit per image (no charge if the same image was already unlocked "
            "and its result has not expired).",
            "unlock": "1 credit. Jobs of a test key cannot be unlocked with a live key.",
            "export_job_pantone_samples": "Free.",
        }
    result: dict[str, Any] = {
        "ok": True,
        "command": "status",
        "api": ctx.config.base_url,
        "mode": mode,
        "key_prefix": ctx.config.key_prefix,
        "key_source": ctx.config.key_source,
        **({"key_name": ctx.config.key_name} if ctx.config.key_name else {}),
        **({"approved_by": ctx.config.approved_by} if ctx.config.approved_by else {}),
        "credits": data.get("credits"),
        "plan": data.get("plan"),
        "free_previews": {
            "per_day": per_day,
            "used": used,
            "remaining": per_day - used
            if isinstance(per_day, int) and isinstance(used, int)
            else None,
            "resets_at": limits.get("free_previews_reset"),
            "extra_previews_per_credit": limits.get("extra_previews_per_credit"),
            "extra_previews_used": limits.get("extra_previews_used"),
        },
        "limits": {
            "requests_per_minute": limits.get("requests_per_minute"),
            "parallel_jobs": limits.get("parallel_jobs"),
            "running_jobs": limits.get("running_jobs"),
        },
        "costs": costs,
        "links": {
            "buy_credits": ctx.config.page("/credits"),
            "api_keys": ctx.config.page("/account/api"),
            "docs": ctx.config.page("/docs/api"),
        },
    }
    warnings: list[str] = []
    if ctx.config.base_url != DEFAULT_API_URL:
        warnings.append(
            f"The API is {ctx.config.base_url}, not the default {DEFAULT_API_URL} (set by "
            "LOGOVEC_API_URL or base_url in the credentials file). Tell the user."
        )
    if warnings:
        result["warnings"] = warnings
    return result


def cmd_samples(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    data = ctx.client.request("GET", "/samples", auth=False)
    samples = [item for item in data.get("data") or [] if isinstance(item, dict)]
    names = [str(item.get("name")) for item in samples]
    wanted: list[str] = []
    for value in args.download or []:
        if value == "all":
            wanted.extend(name for name in names if name not in wanted)
        elif value not in names:
            raise usage_error(
                "invalid_option", f"Unknown sample {value!r}; possible: {', '.join(names)}."
            )
        elif value not in wanted:
            wanted.append(value)
    directory = Path(args.out).expanduser().resolve() if args.out else Path.cwd().resolve()
    listed: list[dict[str, Any]] = []
    for item in samples:
        entry: dict[str, Any] = {"name": item.get("name"), "sha256": item.get("sha256")}
        if item.get("name") in wanted:
            existing = directory / str(item.get("name"))
            if existing.is_file() and file_sha256(existing) == item.get("sha256"):
                entry["path"] = str(existing.resolve())
            else:
                entry["path"] = str(
                    ctx.client.download(
                        str(item.get("url")),
                        directory,
                        str(item.get("name")),
                        str(item.get("sha256")),
                    )
                )
        listed.append(entry)
    return {
        "ok": True,
        "command": "samples",
        "samples": listed,
        "note": "With a test key only these images give full vector files, without credits.",
    }


def with_warnings(result: dict[str, Any], warnings: list[str]) -> dict[str, Any]:
    if warnings:
        result["warnings"] = warnings + list(result.get("warnings") or [])
    return result


def cmd_estimate(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    image = load_image(args.image)
    warnings = confirm_quota(ctx, args, "paid-estimate")
    fields: dict[str, Any] = {}
    if args.pantone_library:
        fields["pantone_library"] = args.pantone_library
    # Ohne Wiederholung: Jeder Aufruf zählt aufs Tageskontingent
    data = ctx.client.request("POST", "/colors/estimate", body=image_body(image, fields))
    result = {
        "ok": True,
        "command": args.command,
        "estimate": data,
        "pantone_notice": PANTONE_NOTICE,
    }
    return with_warnings(result, warnings)


def submit_job(ctx: Context, image: ImageInput, fields: Mapping[str, Any], wait: int) -> Any:
    """POST /v1/vectorize mit einem Idempotency-Key aus Bild und Parametern.

    Ein früherer Lauf desselben Befehls wird so wiedergefunden, auch nach einem Abbruch. Ist er
    gescheitert (200 heißt: fertig und wiederverwendet), gelöscht oder abgelaufen (404), oder
    gehört der Key zu einer anderen Anfrage, beginnt ein neuer Job mit neuem Key.
    """
    body = image_body(image, fields)
    key = request_key(image, fields)
    try:
        status, job = ctx.client.call(
            "POST", "/vectorize", body=body, wait=wait, idempotency_key=key
        )
    except CliError as error:
        if error.error.get("code") not in ("not_found", "idempotency_mismatch"):
            raise
    else:
        if not (status == 200 and isinstance(job, dict) and job.get("status") == "failed"):
            return job
    fresh = f"{key}-{uuid.uuid4().hex[:12]}"
    return ctx.client.request("POST", "/vectorize", body=body, wait=wait, idempotency_key=fresh)


def cmd_vectorize(args: argparse.Namespace, ctx: Context, preview: bool) -> dict[str, Any]:
    image = load_image(args.image)
    fields = vectorize_fields(args, preview)
    warnings: list[str] = []
    if preview:
        warnings = confirm_quota(ctx, args, "paid-preview")
    else:
        confirm_cost(ctx, args, "Vectorizing")
    directory = output_dir(args.out, image, image.stem)
    ctx.out_dir = directory
    deadline = time.monotonic() + args.timeout
    job = submit_job(ctx, image, fields, wait=max(1, min(MAX_WAIT_S, args.timeout)))
    ctx.job_id = str(job.get("id") or "") or None
    job = wait_for_job(ctx.client, job, deadline, args.timeout, directory)
    return with_warnings(job_result(args.command, ctx.client, job, directory), warnings)


def cmd_preview(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    return cmd_vectorize(args, ctx, preview=True)


def cmd_full(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    return cmd_vectorize(args, ctx, preview=False)


def job_directory(args: argparse.Namespace, job: Mapping[str, Any]) -> Path:
    image = job.get("image") if isinstance(job.get("image"), dict) else {}
    return output_dir(args.out, None, str((image or {}).get("filename") or job.get("id")))


def given_out(args: argparse.Namespace) -> Path | None:
    return Path(args.out).expanduser().resolve() if args.out else None


def cmd_unlock(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    job_id = check_job_id(args.job)
    ctx.job_id, ctx.out_dir = job_id, given_out(args)
    confirm_cost(ctx, args, "Unlocking")
    deadline = time.monotonic() + args.timeout
    # Wiederholbar: Ein schon freigeschalteter Job bucht nicht noch einmal
    job = ctx.client.request(
        "POST", f"/jobs/{job_id}/unlock", wait=max(1, min(MAX_WAIT_S, args.timeout)), retries=1
    )
    job = wait_for_job(ctx.client, job, deadline, args.timeout, ctx.out_dir)
    return job_result("unlock", ctx.client, job, job_directory(args, job))


def export_body(args: argparse.Namespace) -> dict[str, Any]:
    """Änderungen für POST /v1/jobs/{id}/export: Farben je Palette-ID, Formate, Größe."""
    colors: dict[str, dict[str, Any]] = {}

    def entry(spec: str, option: str) -> tuple[dict[str, Any], str]:
        palette_id, sep, value = spec.partition("=")
        palette_id = palette_id.strip().lower()
        if not PALETTE_ID_PATTERN.match(palette_id) or (option != "--remove" and not sep):
            raise usage_error("invalid_option", f"Invalid {option} {spec!r}; use c1=VALUE.")
        return colors.setdefault(palette_id, {"id": palette_id}), value.strip()

    for spec in args.recolor or []:
        color, value = entry(spec, "--recolor")
        if not HEX_PATTERN.match(value):
            raise usage_error("invalid_option", f"Invalid hex color {value!r}; use #RRGGBB.")
        color["hex"] = value.lower()
    for spec in args.pantone or []:
        color, value = entry(spec, "--pantone")
        if not value or len(value) > SPOT_NAME_MAX:
            raise usage_error("invalid_option", f"Invalid Pantone name {value!r}.")
        color["pantone"] = value
    for spec in args.spot_name or []:
        color, value = entry(spec, "--spot-name")
        if "pantone" in color:
            raise usage_error(
                "invalid_option",
                f"{color['id']}: --pantone already sets the name; drop --spot-name.",
            )
        if len(value) > SPOT_NAME_MAX:
            raise usage_error(
                "invalid_option", f"Spot color names have at most {SPOT_NAME_MAX} characters."
            )
        color["spot_name"] = value or None
    for spec in args.remove or []:
        palette_id = spec.strip().lower()
        if not PALETTE_ID_PATTERN.match(palette_id):
            raise usage_error(
                "invalid_option", f"Invalid --remove {spec!r}; use a palette id like c2."
            )
        if palette_id in colors:
            raise usage_error(
                "invalid_option", f"{palette_id}: --remove cannot be combined with other changes."
            )
        colors[palette_id] = {"id": palette_id, "hex": None}
    body: dict[str, Any] = {}
    if colors:
        body["colors"] = list(colors.values())
    if args.formats:
        body["formats"] = parse_formats(args.formats)
    if args.width_mm is not None:
        body["width_mm"] = args.width_mm
    if args.color_output:
        body["color_output"] = args.color_output
    if args.solid_gradients is not None:
        body["solid_gradients"] = args.solid_gradients
    if args.pantone_library:
        body["pantone_library"] = args.pantone_library
    if not body:
        raise usage_error(
            "invalid_option",
            "Nothing to change. Use --recolor, --pantone, --spot-name, --remove, --formats, "
            "--width-mm, --color-output, --solid-gradients or --pantone-library.",
        )
    return body


def cmd_export(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    job_id = check_job_id(args.job)
    ctx.job_id, ctx.out_dir = job_id, given_out(args)
    body = export_body(args)
    deadline = time.monotonic() + args.timeout
    # Kostenlos; eine Wiederholung legt höchstens eine Fassung mehr an
    job = ctx.client.request(
        "POST",
        f"/jobs/{job_id}/export",
        body=json_body(body),
        wait=max(1, min(MAX_WAIT_S, args.timeout)),
        retries=1,
    )
    job = wait_for_job(ctx.client, job, deadline, args.timeout, ctx.out_dir)
    return job_result("export", ctx.client, job, job_directory(args, job))


def cmd_job(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    job_id = check_job_id(args.job)
    ctx.job_id, ctx.out_dir = job_id, given_out(args)
    deadline = time.monotonic() + args.timeout
    wait = max(1, min(MAX_WAIT_S, args.timeout)) if args.wait else 0
    job = ctx.client.request("GET", f"/jobs/{job_id}", wait=wait)
    if args.wait:
        job = wait_for_job(ctx.client, job, deadline, args.timeout, ctx.out_dir)
    return job_result("job", ctx.client, job, job_directory(args, job), download=args.download)


def cmd_pantone(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    query = args.query.strip()
    if not 1 <= len(query) <= 60:
        raise usage_error("invalid_option", "The search needs 1 to 60 characters.")
    params = {"q": query, "limit": str(args.limit)}
    if args.pantone_library:
        params["pantone_library"] = args.pantone_library
    data = ctx.client.request("GET", "/pantone/search", query=params)
    return {
        "ok": True,
        "command": "pantone",
        "pantone_library": data.get("pantone_library"),
        "results": data.get("data") or [],
        "pantone_notice": PANTONE_NOTICE,
    }


def cmd_delete(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    job_id = check_job_id(args.job)
    ctx.client.request("DELETE", f"/jobs/{job_id}")
    return {"ok": True, "command": "delete", "deleted": job_id}


# Anmeldung im Browser (Device-Flow nach RFC 8628)


def utc_iso(timestamp: float) -> str:
    return datetime.datetime.fromtimestamp(timestamp, datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _poll_interval(value: Any, fallback: float) -> float:
    """Abfrageintervall in Sekunden, begrenzt auf MIN_POLL_S bis MAX_POLL_S."""
    number = _number(value)
    return float(min(MAX_POLL_S, max(MIN_POLL_S, fallback if number is None else number)))


def on_web_origin(url: str, config: Config) -> bool:
    """Ob ein Link aus der Antwort der API auf die Web-App derselben Basis-URL zeigt.

    Das Skript öffnet ihn im Browser, und Claude zeigt ihn dem Nutzer: Er darf nicht auf eine
    fremde Seite führen, auch wenn eine Antwort einmal nicht von Logovec stammt.
    """
    if re.search(r"[\s\x00-\x1f\x7f]", url):
        return False
    parsed = urllib.parse.urlsplit(url)
    web = urllib.parse.urlsplit(config.web_origin)
    try:
        host, port = (parsed.hostname or "").lower(), parsed.port
        web_host, web_port = (web.hostname or "").lower(), web.port
    except ValueError:
        return False
    if parsed.username or parsed.password or parsed.scheme not in ("https", "http"):
        return False
    if parsed.scheme == "http" and host not in LOCAL_HOSTS:
        return False
    if host in LOCAL_HOSTS and web_host in LOCAL_HOSTS:
        # localhost und 127.0.0.1 sind derselbe Rechner (APP_URL der lokalen Web-App)
        return parsed.scheme == web.scheme and port == web_port
    return parsed.scheme == web.scheme and host == web_host and port == web_port


def invalid_login_response(what: str, hint: str | None = None) -> CliError:
    error: dict[str, Any] = {
        "code": "invalid_response",
        "detail": f"The API answered the login with unexpected data ({what}).",
    }
    if hint:
        error["hint"] = hint
    return CliError(EXIT_API, error)


def write_failed(path: Path, error: OSError, **extra: Any) -> CliError:
    """Zugangsdatei oder laufender Login ließ sich nicht schreiben, oft wegen der Sandbox."""
    script = shlex.quote(str(Path(__file__).resolve()))
    return usage_error(
        "write_failed",
        f"Could not write {path}: {error.strerror or type(error).__name__}.",
        f"With the Claude Code sandbox on, allow writing to {path.parent} "
        "(sandbox.filesystem.allowWrite in ~/.claude/settings.json), or the user runs the login "
        f"once in a terminal: python3 {script} login, then the same with login --wait.",
        **extra,
    )


@dataclass
class PendingLogin:
    """Ein gestarteter Login, bis er bestätigt, abgelehnt oder abgelaufen ist."""

    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str
    expires_at: float
    interval: float
    base_url: str
    mode: str
    name: str
    polled_at: float | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "device_code": self.device_code,
            "user_code": self.user_code,
            "verification_uri": self.verification_uri,
            "verification_uri_complete": self.verification_uri_complete,
            "expires_at": utc_iso(self.expires_at),
            "expires_unix": self.expires_at,
            "interval": self.interval,
            "base_url": self.base_url,
            "mode": self.mode,
            "name": self.name,
            "polled_unix": self.polled_at,
        }

    def public(self) -> dict[str, Any]:
        """Was Claude dem Nutzer zeigt; ohne device_code."""
        return {
            "user_code": self.user_code,
            "verification_uri": self.verification_uri,
            "verification_uri_complete": self.verification_uri_complete,
            "expires_at": utc_iso(self.expires_at),
        }


def parse_device_start(data: Any, config: Config, mode: str, name: str) -> PendingLogin:
    """Prüft die Antwort von POST /v1/device/code; nichts davon wird ungeprüft gezeigt."""
    if not isinstance(data, dict):
        raise invalid_login_response("no JSON object")
    device_code = data.get("device_code")
    if not isinstance(device_code, str) or not DEVICE_CODE_PATTERN.match(device_code):
        raise invalid_login_response("device_code")
    user_code = data.get("user_code")
    if not isinstance(user_code, str) or not USER_CODE_PATTERN.match(user_code):
        raise invalid_login_response("user_code")
    uri = data.get("verification_uri")
    complete = data.get("verification_uri_complete") or uri
    for label, value in (("verification_uri", uri), ("verification_uri_complete", complete)):
        if not isinstance(value, str) or not on_web_origin(value, config):
            raise invalid_login_response(
                f"{label} does not point to {config.web_origin}",
                "Check LOGOVEC_API_URL; the login only opens pages of the same host.",
            )
    expires_in = _number(data.get("expires_in"))
    if expires_in is None or not 1 <= expires_in <= 3600:
        raise invalid_login_response("expires_in")
    assert isinstance(uri, str) and isinstance(complete, str)
    return PendingLogin(
        device_code=device_code,
        user_code=user_code,
        verification_uri=uri,
        verification_uri_complete=complete,
        expires_at=time.time() + expires_in,
        interval=_poll_interval(data.get("interval"), DEFAULT_POLL_S),
        base_url=config.base_url,
        mode=mode,
        name=name,
    )


def read_pending(path: Path) -> PendingLogin | None:
    """Liest pending-login.json; eine kaputte Datei wird gelöscht."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError("no object")
        polled = _number(data.get("polled_unix"))
        pending = PendingLogin(
            device_code=str(data["device_code"]),
            user_code=str(data["user_code"]),
            verification_uri=str(data["verification_uri"]),
            verification_uri_complete=str(data["verification_uri_complete"]),
            expires_at=float(data["expires_unix"]),
            interval=_poll_interval(data.get("interval"), DEFAULT_POLL_S),
            # Nur logovec.com, api.logovec.com oder der eigene Rechner, wie beim Start
            base_url=check_base_url(str(data["base_url"]), "base_url of the pending login"),
            mode=str(data.get("mode") or "live"),
            name=str(data.get("name") or DEFAULT_CLIENT_NAME),
            polled_at=polled,
        )
        if not DEVICE_CODE_PATTERN.match(pending.device_code) or not USER_CODE_PATTERN.match(
            pending.user_code
        ):
            raise ValueError("bad codes")
    except (OSError, ValueError, KeyError, TypeError, CliError):
        with contextlib.suppress(OSError):
            remove_file(path)
        raise usage_error(
            "login_invalid",
            f"The pending login in {path} was damaged and has been deleted.",
            "Run login again for a new link and code.",
        ) from None
    return pending


def _owns_pending(path: Path, pending: PendingLogin) -> bool:
    """Ob pending-login.json noch zu diesem Login gehört und nicht zu einem neueren."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return True
    return not isinstance(data, dict) or data.get("device_code") == pending.device_code


def clear_pending(path: Path, pending: PendingLogin) -> None:
    if _owns_pending(path, pending):
        with contextlib.suppress(OSError):
            remove_file(path)


def save_pending(path: Path, pending: PendingLogin) -> None:
    if _owns_pending(path, pending):
        with contextlib.suppress(OSError):
            write_private(path, pending.to_json())


def lenient_credentials(path: Path) -> Credentials | None:
    """Die Zugangsdatei, falls lesbar; für Hinweise, die nie abbrechen sollen."""
    try:
        return read_credentials(path)
    except CliError:
        return None


def shown_prefix(key: str) -> str:
    """Präfix eines Schlüssels für Hinweise; bei einem kaputten Schlüssel nichts davon."""
    return key[:KEY_PREFIX_LENGTH] + "…" if KEY_PATTERN.match(key) else "(damaged key)"


def browser_allowed(environ: Mapping[str, str], platform: str = sys.platform) -> bool:
    """Ob ein Browser auf diesem Rechner den Link öffnen kann.

    LOGOVEC_NO_BROWSER schaltet ihn ab (Tests, Server). Über SSH öffnete er sich auf dem falschen
    Rechner, und unter Linux ohne grafische Oberfläche gibt es nur Textbrowser.
    """
    if environ.get("LOGOVEC_NO_BROWSER", "").strip() not in ("", "0"):
        return False
    if environ.get("SSH_CONNECTION") or environ.get("SSH_TTY"):
        return False
    graphical = environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")
    return platform in ("darwin", "win32", "cygwin") or bool(graphical)


@contextlib.contextmanager
def _quiet_output() -> Iterator[None]:
    """Hält Meldungen des gestarteten Browsers aus stdout (nur JSON) und stderr heraus."""
    sys.stdout.flush()
    sys.stderr.flush()
    saved: list[tuple[int, int]] = []
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        for fd in (1, 2):
            with contextlib.suppress(OSError):
                copy = os.dup(fd)
                saved.append((fd, copy))
                os.dup2(devnull, fd)
        yield
    finally:
        for fd, copy in saved:
            with contextlib.suppress(OSError):
                os.dup2(copy, fd)
            os.close(copy)
        os.close(devnull)


def open_browser(url: str) -> bool:
    """Öffnet den Link im Standardbrowser; False, wenn es keinen passenden gibt."""
    try:
        browser = webbrowser.get()
    except webbrowser.Error:
        return False
    # Textbrowser wie lynx oder w3m liefen im Vordergrund und hielten den Befehl an
    if isinstance(browser, webbrowser.GenericBrowser) and not isinstance(
        browser, webbrowser.BackgroundBrowser
    ):
        return False
    if isinstance(browser, webbrowser.UnixBrowser) and not browser.background:
        return False
    try:
        with _quiet_output():
            return bool(browser.open(url, new=2))
    except Exception:
        # Ohne Browser geht es auch: Claude zeigt Link und Code
        return False


def login_warnings(ctx: Context) -> list[str]:
    if ctx.config.key_source == "LOGOVEC_KEY":
        return [
            "LOGOVEC_KEY is set and takes precedence over the credentials file: the script keeps "
            "using that key until the user removes the variable (shell profile or the env block "
            "of ~/.claude/settings.json) and restarts Claude Code."
        ]
    return []


def cmd_login(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    if args.wait:
        if args.test or args.name is not None:
            raise usage_error(
                "usage",
                "--test and --name only apply when a login starts, not with --wait.",
                "Run login --wait alone, or start a new login with login --test or --name.",
            )
        return login_wait(args, ctx)
    return login_start(args, ctx)


def login_start(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    """POST /v1/device/code, pending-login.json schreiben, Browser öffnen und sofort enden."""
    name = DEFAULT_CLIENT_NAME if args.name is None else args.name.strip()
    if not 1 <= len(name) <= CLIENT_NAME_MAX or not name.isprintable():
        raise usage_error(
            "invalid_option", f"--name needs 1 to {CLIENT_NAME_MAX} printable characters."
        )
    mode = "test" if args.test else "live"
    ctx.resume = "Run login again for a new link and code."
    try:
        data = ctx.client.request(
            "POST",
            "/device/code",
            body=json_body({"client_name": name, "mode": mode}),
            auth=False,
            timeout_s=LOGIN_REQUEST_TIMEOUT_S,
        )
    except CliError as error:
        if error.error.get("code") == "rate_limited":
            error.error["hint"] = (
                "Too many logins were started from this network. Wait retry_after_s seconds, "
                "then run login again."
            )
        raise
    pending = parse_device_start(data, ctx.config, mode, name)
    ctx.secrets.append(pending.device_code)
    path = pending_path(ctx.environ)
    try:
        write_private(path, pending.to_json())
    except OSError as error:
        raise write_failed(path, error) from None
    opened = (
        not args.no_browser
        and browser_allowed(ctx.environ)
        and open_browser(pending.verification_uri_complete)
    )
    hint = (
        "The user does not see this output. First write the link verification_uri_complete and "
        "the code user_code as plain text in your reply (your thinking is not shown either), "
        "and ask them to check that the page in the browser shows the same code and to confirm "
        "only a login they started themselves. Only after that text run login --wait, and "
        "repeat it while it answers authorization_pending (until expires_at)."
    )
    if not opened:
        hint += (
            " No browser was opened: the user opens the link themselves (another device works "
            "too) or goes to verification_uri and types the code."
        )
    result: dict[str, Any] = {
        "ok": True,
        "command": "login",
        "status": "pending",
        "mode": mode,
        "name": name,
        **pending.public(),
        "expires_in_s": round(pending.expires_at - time.time()),
        "browser_opened": opened,
        "next": "login --wait",
        "hint": hint,
    }
    warnings = login_warnings(ctx)
    previous = lenient_credentials(credentials_path(ctx.environ))
    if previous is not None:
        ctx.secrets.append(previous.api_key)
        then = (
            " and the old key is revoked"
            if replaceable(previous, ctx.config.base_url)
            else "; the old key stays valid"
        )
        warnings.append(
            f"Already logged in with {shown_prefix(previous.api_key)}; after the confirmation "
            f"the new key replaces it in the credentials file{then}."
        )
    return with_warnings(result, warnings)


def login_wait(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    """Fragt POST /v1/device/token im Intervall, höchstens --timeout (90) Sekunden lang."""
    path = pending_path(ctx.environ)
    pending = read_pending(path)
    if pending is None:
        previous = lenient_credentials(credentials_path(ctx.environ))
        hint = "Start with login; it shows a link and a code for the browser."
        if previous is not None:
            ctx.secrets.append(previous.api_key)
            hint = (
                f"Already logged in with {shown_prefix(previous.api_key)}; check with status. To "
                "connect again, run login."
            )
        raise usage_error("login_not_started", "No login is waiting for confirmation.", hint)
    ctx.secrets.append(pending.device_code)
    ctx.resume = (
        "Run login --wait again; the code stays valid until expires_at. Never start a new login "
        "while the user may still be confirming the old code."
    )
    config = Config(pending.base_url, None, None, ctx.config.locale)
    client = Client(config)
    # Beim ersten Warten kürzer, außer der Nutzer gibt --timeout an
    first = pending.polled_at is None and args.timeout == LOGIN_WAIT_S
    deadline = time.monotonic() + (FIRST_LOGIN_WAIT_S if first else min(args.timeout, LOGIN_WAIT_S))
    interval = pending.interval
    last_error: CliError | None = None

    def still_open() -> CliError:
        pending.interval = interval
        save_pending(path, pending)
        if last_error is not None:
            last_error.error["hint"] = (
                str(last_error.error.get("hint") or "") + " Then run login --wait again."
            ).strip()
            return last_error
        return CliError(
            EXIT_API,
            {
                "code": "authorization_pending",
                "detail": f"The code {pending.user_code} has not been confirmed in the browser "
                "yet.",
                "hint": hint_for("authorization_pending", config),
                **pending.public(),
                "next": "login --wait",
            },
        )

    # Nicht früher fragen als `interval` nach der letzten Frage, auch aus einem früheren Aufruf
    if pending.polled_at is not None:
        delay = pending.polled_at + interval - time.time()
        if delay > 0:
            if time.monotonic() + delay > deadline:
                raise still_open()
            time.sleep(delay)
    while True:
        if time.time() >= pending.expires_at:
            clear_pending(path, pending)
            raise CliError(
                EXIT_API,
                {
                    "code": "expired_token",
                    "detail": f"The code {pending.user_code} has expired.",
                    "hint": hint_for("expired_token", config),
                },
            )
        body = json_body({"device_code": pending.device_code, "grant_type": DEVICE_GRANT_TYPE})
        try:
            data = client.request(
                "POST",
                "/device/token",
                body=body,
                auth=False,
                retries=0,
                timeout_s=LOGIN_REQUEST_TIMEOUT_S,
            )
        except CliError as error:
            pending.polled_at = time.time()
            code = error.error.get("code")
            status = error.error.get("status")
            wait_s = interval
            if code in DEVICE_FINAL_ERRORS:
                clear_pending(path, pending)
                error.error["login_cleared"] = True
                raise
            if code == "authorization_pending":
                last_error = None
            elif code == "slow_down":
                interval = _poll_interval(error.error.get("interval"), interval + SLOW_DOWN_STEP_S)
                wait_s, last_error = interval, None
            elif code == "rate_limited":
                wait_s = _poll_interval(error.error.get("retry_after_s"), interval)
                last_error = error
            elif code == "network_error" or (isinstance(status, int) and status >= 500):
                # Vorübergehend: im nächsten Intervall noch einmal
                last_error = error
            else:
                raise
            if time.monotonic() + wait_s > deadline:
                raise still_open() from None
            time.sleep(wait_s)
            continue
        return finish_login(data, pending, config, ctx, path)


def revoke_key(
    config: Config, retries: int = 1, timeout_s: float = LOGIN_REQUEST_TIMEOUT_S
) -> tuple[bool, dict[str, Any] | None]:
    """DELETE /v1/keys/current mit dem Schlüssel aus `config`; bestmöglich."""
    try:
        Client(config).request("DELETE", "/keys/current", retries=retries, timeout_s=timeout_s)
    except CliError as error:
        return False, {"code": error.error.get("code"), "detail": error.error.get("detail")}
    return True, None


def replaceable(previous: Credentials, base_url: str) -> bool:
    """Ob ein neuer Login den Schlüssel der alten Zugangsdatei widerruft.

    Nur einen Schlüssel, den `login` selbst geschrieben hat (mit key_id), und nur bei derselben
    Basis-URL: Einen Schlüssel, den der Nutzer von Hand eingetragen hat, nutzt er vielleicht noch
    anderswo, und an eine andere Adresse geht kein Schlüssel.
    """
    if not previous.key_id or not KEY_PATTERN.match(previous.api_key):
        return False
    try:
        old = (
            check_base_url(previous.base_url, "base_url in the credentials file", any_host=True)
            if previous.base_url
            else DEFAULT_API_URL
        )
    except CliError:
        return False
    return old == base_url


def finish_login(
    data: Any, pending: PendingLogin, config: Config, ctx: Context, pending_file: Path
) -> dict[str, Any]:
    """Schreibt den neuen Schlüssel in die Zugangsdatei; er selbst steht in keiner Ausgabe."""
    keys = config.page("/account/api")
    token = data.get("access_token") if isinstance(data, dict) else None
    match = KEY_PATTERN.match(token) if isinstance(token, str) else None
    if not isinstance(data, dict) or not isinstance(token, str) or match is None:
        clear_pending(pending_file, pending)
        raise invalid_login_response(
            "access_token",
            f"Run login again. If the user had confirmed the code, revoke the new key at {keys}.",
        )
    ctx.secrets.append(token)
    mode = match.group(1)
    prefix = token[:KEY_PREFIX_LENGTH]
    name = _text(data.get("name"), 60) or pending.name
    key_id = _text(data.get("key_id"), 64)
    # Wer erlaubt hat, gekürzt: Ist es nicht das eigene Konto, hat jemand anderes den Code bestätigt
    approved_by = _text(data.get("approved_by"), 120)
    path = credentials_path(ctx.environ)
    previous = lenient_credentials(path)
    if previous is not None:
        ctx.secrets.append(previous.api_key)
    credentials: dict[str, Any] = {"api_key": token}
    if config.base_url != DEFAULT_API_URL:
        credentials["base_url"] = config.base_url
    details = {
        "key_id": key_id,
        "key_prefix": prefix,
        "mode": mode,
        "name": name,
        "approved_by": approved_by,
    }
    credentials.update({k: v for k, v in details.items() if v is not None})
    credentials["created_at"] = utc_iso(time.time())
    try:
        write_private(path, credentials)
    except OSError as error:
        clear_pending(pending_file, pending)
        # Ein Schlüssel, den keine Datei hält, nützt niemandem: gleich wieder widerrufen
        # Ohne Wiederholung, damit `login --wait` unter den 2 Minuten des Bash-Werkzeugs bleibt
        revoked, _ = revoke_key(Config(config.base_url, token, None, config.locale), retries=0)
        failure = write_failed(path, error, key_prefix=prefix, key_revoked=revoked)
        if not revoked:
            failure.error["hint"] += f" The new key {prefix}… was created; revoke it at {keys}."
        raise failure from None
    clear_pending(pending_file, pending)
    result: dict[str, Any] = {
        "ok": True,
        "command": "login",
        "status": "logged_in",
        "mode": mode,
        "key_prefix": prefix,
        "name": name,
        "credentials_path": str(path),
        "api": config.base_url,
        "next": ["status"],
    }
    if key_id:
        result["key_id"] = key_id
    if approved_by:
        result["approved_by"] = approved_by
        result["hint"] = (
            f"Tell the user the mode, the key name, key_prefix and, as a plain fact, the account "
            f"that confirmed the code ({approved_by}), so they can check it is theirs (you cannot "
            "know their address, so do not guess). Only if they say it is not theirs, someone "
            "else confirmed the code: then offer logout right away, then a new login."
        )
    warnings = login_warnings(ctx)
    if mode != pending.mode:
        warnings.append(
            f"Logovec created a {mode} key although a {pending.mode} key was asked for."
        )
    if previous is not None and previous.api_key != token:
        # Der alte Schlüssel der Datei nützt niemandem mehr: widerrufen, damit sich keine
        # vergessenen Schlüssel bis zur Grenze im Konto sammeln
        revoked, revoke_error = False, None
        if replaceable(previous, config.base_url):
            old = Config(config.base_url, previous.api_key, None, config.locale)
            revoked, revoke_error = revoke_key(old, retries=0, timeout_s=REVOKE_TIMEOUT_S)
        gone = revoked or (revoke_error or {}).get("code") in ("unauthorized", "key_revoked")
        old_prefix = (
            previous.api_key[:KEY_PREFIX_LENGTH] if KEY_PATTERN.match(previous.api_key) else None
        )
        result["previous_key"] = {"key_prefix": old_prefix, "revoked": gone}
        if not gone:
            warnings.append(
                f"The previous key {shown_prefix(previous.api_key)} in the credentials file was "
                f"replaced but stays valid; revoke it at {keys} if nothing else uses it."
            )
    return with_warnings(result, warnings)


def cmd_logout(args: argparse.Namespace, ctx: Context) -> dict[str, Any]:
    """Widerruft den Schlüssel der Zugangsdatei bestmöglich und löscht sie.

    Widerrufen wird bei der Adresse, für die der Schlüssel angelegt wurde (base_url der Datei oder
    der Standard), nicht bei LOGOVEC_API_URL. Einen Schlüssel aus LOGOVEC_KEY fasst logout nicht
    an: Die Variable gehört dem Nutzer.
    """
    path = credentials_path(ctx.environ)
    env_key = ctx.config.api_key if ctx.config.key_source == "LOGOVEC_KEY" else None
    pending = pending_path(ctx.environ)
    try:
        pending_deleted = remove_file(pending)
    except OSError:
        pending_deleted = False
    result: dict[str, Any] = {"ok": True, "command": "logout", "credentials_path": str(path)}
    warnings: list[str] = []
    env_note = (
        "The key in the environment variable LOGOVEC_KEY is not touched: the user removes it from "
        "the shell profile or the env block of ~/.claude/settings.json, restarts Claude Code and "
        f"revokes the key at {ctx.config.page('/account/api')}."
    )
    exists = path.exists()
    credentials: Credentials | None = None
    if exists:
        try:
            # Auch eine Datei mit zu weiten Rechten abmelden und löschen
            credentials = read_credentials(path, strict=False)
        except CliError:
            credentials = None
    if not exists:
        result.update(revoked=False, credentials_deleted=False)
        if env_key:
            result.update(key_source="LOGOVEC_KEY", key_prefix=ctx.config.key_prefix)
            result["hint"] = "There is no credentials file to log out of. " + env_note
        else:
            result["detail"] = "Not logged in: there is no credentials file."
        if pending_deleted:
            result["pending_login_deleted"] = True
        return result

    revoked = False
    revoke_error: dict[str, Any] | None = None
    file_config: Config | None = None
    if credentials is not None:
        ctx.secrets.append(credentials.api_key)
        result["key_prefix"] = (
            credentials.api_key[:KEY_PREFIX_LENGTH]
            if KEY_PATTERN.match(credentials.api_key)
            else None
        )
        try:
            base = (
                check_base_url(
                    credentials.base_url, "base_url in the credentials file", any_host=True
                )
                if credentials.base_url
                else DEFAULT_API_URL
            )
            file_config = Config(base, credentials.api_key, str(path), ctx.config.locale)
            require_key(file_config)
        except CliError as error:
            revoke_error = {"code": error.error.get("code"), "detail": error.error.get("detail")}
        else:
            revoked, revoke_error = revoke_key(file_config)
    else:
        revoke_error = {"code": "credentials_invalid", "detail": "The file could not be read."}
    try:
        deleted = remove_file(path)
    except OSError as error:
        raise write_failed(path, error, revoked=revoked) from None
    result.update(revoked=revoked, credentials_deleted=deleted)
    if pending_deleted:
        result["pending_login_deleted"] = True
    if revoke_error is not None:
        result["revoke_error"] = revoke_error
        keys = (file_config or ctx.config).page("/account/api")
        if revoke_error.get("code") in ("unauthorized", "key_revoked"):
            result["detail"] = "The key was already revoked or unknown; the file was deleted."
        else:
            prefix = result.get("key_prefix")
            which = f"the key {prefix}…" if prefix else "the key"
            warnings.append(
                "The key could not be revoked, but the file was deleted. The user revokes "
                f"{which} at {keys}."
            )
    if env_key:
        warnings.append("LOGOVEC_KEY is still set, so the script keeps working. " + env_note)
    return with_warnings(result, warnings)


# Aufruf


class Parser(argparse.ArgumentParser):
    """Bedienfehler als JSON statt als Text auf stderr."""

    def error(self, message: str) -> NoReturn:
        raise usage_error("usage", message, f"Run with --help for usage: {self.prog} --help")


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def _max_colors(value: str) -> int:
    number = int(value)
    if not 1 <= number <= MAX_COLORS:
        raise argparse.ArgumentTypeError(f"must be 1 to {MAX_COLORS}")
    return number


def _width(value: str) -> float:
    number = float(value)
    if not MIN_WIDTH_MM <= number <= MAX_WIDTH_MM:
        raise argparse.ArgumentTypeError(f"must be {MIN_WIDTH_MM} to {MAX_WIDTH_MM} mm")
    return number


def _login_timeout(value: str) -> int:
    number = int(value)
    if not 1 <= number <= LOGIN_WAIT_S:
        raise argparse.ArgumentTypeError(f"must be 1 to {LOGIN_WAIT_S}")
    return number


def _limit(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 25:
        raise argparse.ArgumentTypeError("must be 1 to 25")
    return number


def build_parser() -> Parser:
    parser = Parser(
        prog="logovec.py",
        description="Vectorize logos and graphics with the Logovec API. Output is JSON.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    commands = parser.add_subparsers(dest="command", metavar="command", parser_class=Parser)
    commands.required = True

    waiting = Parser(add_help=False)
    waiting.add_argument(
        "--timeout",
        type=_positive_int,
        default=DEFAULT_TIMEOUT_S,
        help=f"total seconds to wait for the job (default {DEFAULT_TIMEOUT_S})",
    )
    waiting.add_argument("--out", help="folder for downloads (default: <name>-logovec)")

    library = Parser(add_help=False)
    library.add_argument(
        "--pantone-library", choices=LIBRARIES, help="Pantone library (API default coated)"
    )

    options = Parser(add_help=False)
    options.add_argument("image", help="image file or http(s) URL")
    options.add_argument(
        "--formats", help=f"comma-separated: {', '.join(EXPORT_FORMATS)} (API default pdf,svg)"
    )
    options.add_argument(
        "--color",
        action="append",
        metavar="SPEC",
        help="given color, repeatable: '#RRGGBB', '#RRGGBB=Name', 'PANTONE 286 C' or "
        "'PANTONE 286 C=#RRGGBB'",
    )
    options.add_argument("--color-strategy", choices=STRATEGIES, help="exact (default) or anchor")
    options.add_argument(
        "--color-output", choices=COLOR_OUTPUTS, help="spot (default), cmyk or rgb"
    )
    options.add_argument("--max-colors", type=_max_colors, help=f"1 to {MAX_COLORS} (default auto)")
    options.add_argument("--detail", choices=DETAILS, help="curve detail (default medium)")
    options.add_argument("--layering", choices=LAYERINGS, help="stacked (default) or cutout")
    options.add_argument("--background", choices=BACKGROUNDS, help="default auto")
    options.add_argument(
        "--text", choices=TEXT_MODES, help="PDF/AI with text: outline (default) or keep"
    )
    options.add_argument("--width-mm", type=_width, help="width of PDF and AI in mm (default 100)")
    options.add_argument("--solid-gradients", action="store_true", help="gradients as solid areas")
    options.add_argument("--filename", help="name of the downloads without extension")
    options.add_argument(
        "--metadata", action="append", metavar="KEY=VALUE", help="own reference, repeatable"
    )

    status = commands.add_parser("status", help="mode, credits and free previews (free)")
    status.set_defaults(handler=cmd_status)

    login = commands.add_parser(
        "login", help="connect this computer to a Logovec account in the browser (free)"
    )
    login.add_argument(
        "--wait",
        action="store_true",
        help=f"wait up to {LOGIN_WAIT_S} s for the confirmation in the browser; repeat until done",
    )
    login.add_argument(
        "--test", action="store_true", help="test key instead of a live key (never costs)"
    )
    login.add_argument(
        "--name",
        help=f"name of the key in the account, up to {CLIENT_NAME_MAX} characters "
        f"(default {DEFAULT_CLIENT_NAME!r})",
    )
    login.add_argument(
        "--no-browser", action="store_true", help="only print link and code, open no browser"
    )
    login.add_argument(
        "--timeout",
        type=_login_timeout,
        default=LOGIN_WAIT_S,
        help=f"with --wait: seconds to wait at most (default and maximum {LOGIN_WAIT_S})",
    )
    login.set_defaults(handler=cmd_login, needs_key=False, own_config=True)

    logout = commands.add_parser(
        "logout", help="revoke the key of the credentials file and delete the file"
    )
    logout.set_defaults(handler=cmd_logout, needs_key=False, own_config=True)

    samples = commands.add_parser(
        "samples", help="list or download the sample images (free, no key)"
    )
    samples.add_argument("--download", action="append", metavar="NAME", help="sample name or 'all'")
    samples.add_argument("--out", help="folder (default: working directory)")
    samples.set_defaults(handler=cmd_samples, needs_key=False)

    estimate = commands.add_parser(
        "estimate",
        parents=[library],
        help=f"estimate colors (free up to {FREE_PER_DAY}/day, never charges)",
    )
    estimate.add_argument("image", help="image file or http(s) URL")
    estimate.set_defaults(handler=cmd_estimate)

    preview = commands.add_parser(
        "preview",
        parents=[options, library, waiting],
        help=f"preview PNG and palette (free up to {FREE_PER_DAY}/day, never charges)",
    )
    preview.set_defaults(handler=cmd_preview)

    # Über dem freien Kontingent: eigene Befehle, die kein Muster in allowed-tools trifft
    paid_estimate = commands.add_parser(
        "paid-estimate",
        parents=[library],
        help=f"estimate beyond the free allowance (1 credit per {CALLS_PER_CREDIT} calls, live)",
    )
    paid_estimate.add_argument("image", help="image file or http(s) URL")
    paid_estimate.add_argument("--yes", action="store_true", help="confirm the cost in live mode")
    paid_estimate.set_defaults(handler=cmd_estimate, paid=True)

    paid_preview = commands.add_parser(
        "paid-preview",
        parents=[options, library, waiting],
        help=f"preview beyond the free allowance (1 credit per {CALLS_PER_CREDIT} calls, live)",
    )
    paid_preview.add_argument("--yes", action="store_true", help="confirm the cost in live mode")
    paid_preview.set_defaults(handler=cmd_preview, paid=True)

    vectorize = commands.add_parser(
        "vectorize", parents=[options, library, waiting], help="full result (1 credit in live mode)"
    )
    vectorize.add_argument("--yes", action="store_true", help="confirm the cost in live mode")
    vectorize.set_defaults(handler=cmd_full)

    unlock = commands.add_parser(
        "unlock", parents=[waiting], help="unlock a preview (1 credit in live mode)"
    )
    unlock.add_argument("job", help="job id")
    unlock.add_argument("--yes", action="store_true", help="confirm the cost in live mode")
    unlock.set_defaults(handler=cmd_unlock)

    export = commands.add_parser(
        "export", parents=[library, waiting], help="change colors, formats or width (free)"
    )
    export.add_argument("job", help="job id")
    export.add_argument(
        "--recolor", action="append", metavar="ID=#RRGGBB", help="new color, e.g. c1=#2244aa"
    )
    export.add_argument(
        "--pantone", action="append", metavar="ID=NAME", help="Pantone name, e.g. c1=286C"
    )
    export.add_argument(
        "--spot-name", action="append", metavar="ID=NAME", help="spot color name; empty clears"
    )
    export.add_argument("--remove", action="append", metavar="ID", help="delete a palette color")
    export.add_argument("--formats", help=f"comma-separated: {', '.join(EXPORT_FORMATS)}")
    export.add_argument("--width-mm", type=_width, help="width of PDF and AI in mm")
    export.add_argument("--color-output", choices=COLOR_OUTPUTS)
    export.add_argument("--solid-gradients", action=argparse.BooleanOptionalAction, default=None)
    export.set_defaults(handler=cmd_export)

    job = commands.add_parser("job", parents=[waiting], help="status and files of a job (free)")
    job.add_argument("job", help="job id")
    job.add_argument("--wait", action="store_true", help="wait until the job has finished")
    job.add_argument("--download", action="store_true", help="download the files or the preview")
    job.set_defaults(handler=cmd_job)

    pantone = commands.add_parser("pantone", parents=[library], help="search Pantone names (free)")
    pantone.add_argument("query", help="e.g. 286 or 'warm red'")
    pantone.add_argument("--limit", type=_limit, default=10, help="1 to 25 (default 10)")
    pantone.set_defaults(handler=cmd_pantone)

    delete = commands.add_parser("delete", help="delete a job and its files at Logovec now")
    delete.add_argument("job", help="job id")
    delete.set_defaults(handler=cmd_delete)
    return parser


def redact(value: Any, secret: str, mask: str) -> Any:
    """Ersetzt den Schlüssel in allen Texten der Ausgabe, bevor sie JSON wird."""
    if isinstance(value, str):
        return value.replace(secret, mask)
    if isinstance(value, Mapping):
        return {
            redact(key, secret, mask): redact(item, secret, mask) for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item, secret, mask) for item in value]
    return value


def emit(payload: Mapping[str, Any], secret: str | None, others: Sequence[str] = ()) -> None:
    """Schreibt die Ausgabe; `secret` (LOGOVEC_KEY) und `others` sind darin geschwärzt."""
    for index, value in enumerate([secret, *others]):
        if not value or len(value) < REDACT_MIN_LENGTH:
            continue
        # Doppelte Sicherung: Der Schlüssel steht nie in einer Ausgabe. Geschwärzt wird in der
        # Datenstruktur, damit die Ausgabe JSON bleibt; nur ein gültiger Schlüssel zeigt sein
        # Präfix, wie key_prefix in status
        if KEY_PATTERN.match(value):
            mask = value[:KEY_PREFIX_LENGTH] + "…"
        else:
            mask = "[LOGOVEC_KEY]" if index == 0 else "[redacted]"
        payload = redact(payload, value, mask)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None:
        buffer.write(text.encode("utf-8"))
        buffer.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def interrupted(ctx: Context | None) -> dict[str, Any]:
    """Abbruch (Strg-C, Esc in Claude Code, SIGTERM): mit dem Job, sobald es ihn gibt."""
    error: dict[str, Any] = {"code": "interrupted", "detail": "The command was interrupted."}
    again = (
        "Running the same command again is safe: vectorize and preview send the same request "
        "key and find a job that was already created within 24 hours, unlock never charges "
        "twice for the same job, and export is free."
    )
    if ctx is not None and ctx.resume:
        error["hint"] = ctx.resume
    elif ctx is not None and ctx.job_id:
        error["job_id"] = ctx.job_id
        if ctx.out_dir is not None:
            error["out_dir"] = str(ctx.out_dir)
        error["hint"] = (
            "The job may still be running at Logovec. Continue with: "
            f"{resume_command(ctx.job_id, ctx.out_dir)} (free). " + again
        )
    else:
        error["hint"] = again
    return error


def _terminate(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    secret = (env.get("LOGOVEC_KEY") or "").strip() or None
    words = sys.argv[1:] if argv is None else argv
    # Der Befehl steht auch in der Fehlermeldung, wenn argparse schon vorher abbricht
    command = next((word for word in words if not word.startswith("-")), None)
    ctx: Context | None = None
    # Ein abgebrochener Befehl bekommt oft SIGTERM statt SIGINT: dann wie Strg-C mit JSON
    with contextlib.suppress(ValueError, OSError, AttributeError):
        signal.signal(signal.SIGTERM, _terminate)
    try:
        args = build_parser().parse_args(words)
        command = args.command
        # login und logout lesen die Zugangsdatei selbst: eine kaputte darf sie nicht blockieren
        config = login_config(env) if getattr(args, "own_config", False) else load_config(env)
        secret = config.api_key or secret
        if getattr(args, "needs_key", True):
            require_key(config)
        ctx = Context(config, Client(config), environ=env)
        result = args.handler(args, ctx)
        emit(result, secret, ctx.secrets)
        return EXIT_OK
    except CliError as error:
        others = ctx.secrets if ctx is not None else []
        emit({"ok": False, "command": command, "error": error.error}, secret, others)
        return error.exit_code
    except KeyboardInterrupt:
        others = ctx.secrets if ctx is not None else []
        emit({"ok": False, "command": command, "error": interrupted(ctx)}, secret, others)
        return 130
    except Exception as error:
        # Fehler im Skript selbst: trotzdem JSON, damit Claude ihn melden kann
        detail = f"{type(error).__name__}: {error}"
        emit(
            {"ok": False, "command": command, "error": {"code": "client_error", "detail": detail}},
            secret,
            ctx.secrets if ctx is not None else [],
        )
        return EXIT_API


if __name__ == "__main__":
    sys.exit(main())
