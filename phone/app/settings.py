from dataclasses import dataclass, field
from pathlib import Path
import ipaddress
import os
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
NAME = re.compile(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?")


def parse_env(path):
    values = {}
    if path.is_file():
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError):
            raise ValueError("Cannot read .env settings") from None
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key.strip()):
                raise ValueError("Invalid settings in .env")
            value = value.strip()
            if value and value[0] in "'\"":
                if len(value) < 2 or value[0] != value[-1]:
                    raise ValueError(f"{key.strip()} is invalid")
                value = value[1:-1]
            values[key.strip()] = value
    return values


def hostname(value):
    return len(value) <= 253 and all(NAME.fullmatch(part) for part in value.split("."))


def validate_url(value):
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        port = url.port
        try:
            ipaddress.ip_address(host)
            valid_host = True
        except ValueError:
            valid_host = hostname(host)
        if (not valid_host or url.username is not None or url.password is not None
                or url.query or url.fragment or url.path not in ("", "/")
                or any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in value) or port == 0):
            raise ValueError()
        if url.scheme == "https" or (url.scheme == "http" and
                (host == "127.0.0.1" or host.endswith(".ts.net") or NAME.fullmatch(host))):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("VOICE_URL is invalid")


@dataclass(frozen=True)
class Settings:
    auth: str
    host: str
    port: int
    hosts: frozenset
    team: str
    aud: str = field(repr=False)
    email: str = field(repr=False)
    url: str = field(repr=False)
    token: str = field(repr=False)
    hints: str
    voice: str
    speed: float
    threads: int
    models: Path
    whisper: Path

    @classmethod
    def load(cls, values=None):
        if values is None:
            values = {**parse_env(ROOT / ".env"), **os.environ}

        def get(key, default="", valid=lambda value: bool(value)):
            value = values.get(key, default)
            if not valid(value):
                raise ValueError(f"{key} is invalid or missing")
            return value

        def number(key, default, convert, low, high):
            try:
                value = convert(values.get(key, default))
                if low <= value <= high:
                    return value
            except ValueError:
                pass
            raise ValueError(f"{key} is invalid")

        auth = get("AUTH", "access", lambda v: v in ("access", "local"))
        host = get("HOST", "127.0.0.1")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if host != "localhost":
                raise ValueError("HOST is invalid") from None
            host = "127.0.0.1"
            ip = ipaddress.ip_address("127.0.0.1")
        if auth == "local" and not ip.is_loopback:
            raise ValueError("HOST must be loopback for AUTH=local")
        hosts = {v.strip().lower() for v in values.get("ALLOWED_HOSTS", "").split(",") if v.strip()}
        if any(not hostname(v) and v != "::1" for v in hosts) or (auth == "access" and not hosts):
            raise ValueError("ALLOWED_HOSTS is invalid or missing")
        if auth == "local":
            hosts.update(("localhost", "127.0.0.1", "::1"))
        required = auth == "access"
        team = get("ACCESS_TEAM", valid=lambda v: bool(NAME.fullmatch(v)) if v or required else True)
        aud = get("ACCESS_AUD", valid=lambda v: bool(v) and all(33 <= ord(c) <= 126 for c in v)
                  if v or required else True)
        email = get("ACCESS_EMAIL", valid=lambda v: bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v))
                    if v or required else True)
        token = get("VOICE_TOKEN", valid=lambda v: bool(v) and all(33 <= ord(c) <= 126 for c in v))
        models = ROOT / get("MODELS_DIR", "/models")
        whisper = ROOT / get("WHISPER_DIR", str(models / "whisper"))
        return cls(auth, host, number("PORT", "3200", int, 1, 65535), frozenset(hosts),
                   team, aud, email, validate_url(get("VOICE_URL")), token,
                   values.get("HINT_WORDS", ""), get("VOICE", "af_heart", lambda v: bool(NAME.fullmatch(v.replace("_", "-")))),
                   number("SPEED", "1.0", float, 0.5, 2), number("THREADS", "4", int, 1, 64),
                   models, whisper)
