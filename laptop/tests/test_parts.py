import numpy as np
import pytest
from vexi.settings import Settings, validate_url
from vexi.recording import EndOfSpeech, BLOCK
from vexi.speaking import sentences
from vexi.hotkey import parse_hotkey


def test_settings(tmp_path, monkeypatch):
    path = tmp_path / "settings"
    path.write_text("VOICE_URL=http://localhost:3100\nVOICE_TOKEN='secret'\nSPEED=1.2\n")
    monkeypatch.setenv("SPEED", "1.5")
    monkeypatch.delenv("VOICE_TOKEN", raising=False)
    monkeypatch.delenv("VOICE_URL", raising=False)
    settings = Settings.load(path)
    assert settings.speed == 1.5
    assert settings.token == "secret"
    assert "secret" not in repr(settings)
    monkeypatch.setenv("VOICE_URL", "http://secret@example.com")
    with pytest.raises(ValueError) as error:
        Settings.load(path)
    assert "secret" not in str(error.value)


@pytest.mark.parametrize("url", ["https://example.com", "http://localhost:3100",
                                "http://127.0.0.1", "http://foo.ts.net"])
def test_url_allowed(url):
    assert validate_url(url) == url


@pytest.mark.parametrize("url", ["http://example.com", "http://foo.ts.net.evil.com",
                                "https://user:secret@example.com", "ftp://localhost"])
def test_url_rejected(url):
    with pytest.raises(ValueError):
        validate_url(url)


def test_silence():
    block = np.zeros(BLOCK, dtype=np.int16)
    detector = EndOfSpeech(lambda _: 0.)
    for i in range(157):
        done = detector.feed(block)
    assert done and not len(detector.result())


def test_speech_preroll():
    block = np.ones(BLOCK, dtype=np.int16)
    detector = EndOfSpeech(lambda b: float(b[0]))
    for _ in range(20):
        detector.feed(block * 0)
    detector.feed(block)
    for _ in range(32):
        done = detector.feed(block * 0)
    assert done
    assert detector.result().size == 45 * BLOCK


def test_suppressed_audio_preserves_quiet_counter_and_hard_limit():
    speech = np.ones(BLOCK, dtype=np.int16)
    silence = np.zeros_like(speech)
    detector = EndOfSpeech(lambda block: float(bool(np.any(block))))
    detector.feed(speech)
    for _ in range(10):
        assert not detector.feed(silence)
    for _ in range(50):
        assert not detector.feed(speech, suppress=True)
    assert detector.quiet == 10 * BLOCK
    for _ in range(21):
        assert not detector.feed(silence)
    assert detector.feed(silence)

    detector = EndOfSpeech(lambda block: float(bool(np.any(block))))
    detector.feed(speech)
    for _ in range(936):
        assert not detector.feed(speech, suppress=True)
    assert detector.feed(speech, suppress=True)


def test_sentences():
    assert sentences("Dr. Smith paid 3.50 at 9 a.m. today. Good! Okay?") == [
        "Dr. Smith paid 3.50 at 9 a.m. today.", "Good!", "Okay?"]


def test_hotkey():
    assert parse_hotkey("Ctrl+Alt+V") == (0x4003, 86)

