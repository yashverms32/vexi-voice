from dataclasses import dataclass, field
from pathlib import Path
import os
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def parse_env(path: Path) -> dict[str, str]:
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep:
                raise ValueError("Invalid line in settings file.")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key.strip()] = value
    return values


def validate_url(value: str) -> str:
    try:
        url = urlsplit(value)
        host = url.hostname or ""
        port = url.port
        if (not host or url.username or url.password or url.query or url.fragment
                or url.path not in ("", "/") or any(c.isspace() for c in value)):
            raise ValueError()
        if url.scheme == "https" or (url.scheme == "http" and
                (host in ("localhost", "127.0.0.1") or host.endswith(".ts.net"))):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("VOICE_URL must use HTTPS, or HTTP on localhost, 127.0.0.1 or a Tailscale .ts.net host.")


@dataclass(frozen=True)
class Settings:
    url: str = field(repr=False)
    token: str = field(repr=False)
    hotkey: str = "Ctrl+Alt+V"
    model: str = "base.en"
    hints: str = ""
    voice: str = "af_heart"
    speed: float = 1.0
    show_text: bool = True
    input_device: int | str | None = None
    output_device: int | str | None = None
    mute_hotkey: str = "Ctrl+Alt+M"
    wake: bool = True
    wake_model: Path = Path("models/wake/hey_jarvis_v0.1.onnx")
    wake_phrase: str = "hey jarvis"
    wake_threshold: float = 0.5
    wake_cooldown: float = 2.0
    follow_up_seconds: float = 6.0
    interrupt: str = "wake"

    @classmethod
    def load(cls, path: Path = ROOT / ".env", require_service: bool = True) -> "Settings":
        values = {**parse_env(path), **os.environ}
        def device(key: str) -> int | str | None:
            value = values.get(key, "")
            return int(value) if value.isdecimal() else value or None
        url = values.get("VOICE_URL", "")
        token = values.get("VOICE_TOKEN", "")
        if require_service or url:
            url = validate_url(url)
        if require_service and not token:
            raise ValueError("VOICE_TOKEN is required.")
        if token and (not token.isascii() or any(c.isspace() for c in token)):
            raise ValueError("VOICE_TOKEN is invalid.")
        try:
            speed = float(values.get("SPEED", "1.0"))
        except ValueError:
            raise ValueError("SPEED must be between 0.5 and 2.0.") from None
        if not 0.5 <= speed <= 2.0:
            raise ValueError("SPEED must be between 0.5 and 2.0.")
        model = values.get("WHISPER_MODEL", "base.en")
        if model not in ("base.en", "small.en"):
            raise ValueError("WHISPER_MODEL must be base.en or small.en.")
        def number(key: str, default: str, low: float, high: float) -> float:
            try:
                result = float(values.get(key, default))
                if low <= result <= high:
                    return result
            except ValueError:
                pass
            raise ValueError(f"{key} must be between {low} and {high}.")
        wake = values.get("WAKE", "1")
        if wake not in ("0", "1"):
            raise ValueError("WAKE must be 0 or 1.")
        interrupt = values.get("INTERRUPT", "wake").lower()
        if interrupt not in ("wake", "speech", "off"):
            raise ValueError("INTERRUPT must be wake, speech or off.")
        phrase = values.get("WAKE_PHRASE", "hey jarvis").strip()
        if not any(character.isalnum() for character in phrase):
            raise ValueError("WAKE_PHRASE must contain words.")
        return cls(url, token, values.get("HOTKEY", "Ctrl+Alt+V"), model,
                   values.get("HINT_WORDS", ""), values.get("VOICE", "af_heart"),
                   speed, values.get("SHOW_TEXT", "1") != "0",
                   device("INPUT_DEVICE"), device("OUTPUT_DEVICE"),
                   values.get("MUTE_HOTKEY", "Ctrl+Alt+M"), wake == "1",
                   Path(values.get("WAKE_MODEL", "models/wake/hey_jarvis_v0.1.onnx")),
                   phrase, number("WAKE_THRESHOLD", "0.5", 0, 1),
                   number("WAKE_COOLDOWN", "2", 0, 60),
                   number("FOLLOW_UP_SECONDS", "6", 0, 30), interrupt)

