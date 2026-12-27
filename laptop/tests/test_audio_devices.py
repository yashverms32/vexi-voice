from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from types import SimpleNamespace
import sys

import numpy as np
import pytest

from vexi.audio_devices import OUTPUT_LOCK, refresh_devices
from vexi.settings import Settings
from vexi.speaking import Speaker


@pytest.mark.parametrize("kind", ["tone", "speech"])
def test_refresh_skips_open_output_and_runs_after_close(monkeypatch, kind):
    opened = Event()
    release = Event()
    calls = []

    class Stream:
        def __init__(self, **kwargs):
            assert OUTPUT_LOCK.locked()

        def __enter__(self):
            calls.append("open")
            opened.set()
            return self

        def write(self, samples):
            assert release.wait(2)

        def __exit__(self, *args):
            assert OUTPUT_LOCK.locked()
            calls.append("close")

    sd = SimpleNamespace(OutputStream=Stream, _initialized=1)

    def terminate():
        assert OUTPUT_LOCK.locked()
        calls.append("terminate")
        sd._initialized -= 1

    def initialize():
        assert OUTPUT_LOCK.locked()
        calls.append("initialize")
        sd._initialized += 1

    sd._terminate = terminate
    sd._initialize = initialize
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    # Skip model loading. Both playback paths use only this fake stream.
    speaker = Speaker.__new__(Speaker)
    speaker.settings = Settings("", "")
    speaker.synthesize = lambda text: (np.zeros(480, dtype=np.float32), 24000)
    audio_lock = Lock()

    def playback():
        # Machine holds this outer lock during playback.
        with audio_lock:
            if kind == "tone":
                speaker.tone(True, Event())
            else:
                assert speaker.speak("Hello.", Event(), lambda: None)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(playback)
        try:
            assert opened.wait(2)
            assert not refresh_devices()
            assert calls == ["open"]
        finally:
            release.set()
        future.result(timeout=2)
    assert refresh_devices()
    assert calls == ["open", "close", "terminate", "initialize"]


def test_refresh_recovers_from_failed_initialize(monkeypatch):
    calls = []
    sd = SimpleNamespace(_initialized=1)

    def terminate():
        calls.append("terminate")
        sd._initialized -= 1

    def initialize():
        calls.append("initialize")
        if calls.count("initialize") == 1:
            raise OSError("fake initialization failure")
        sd._initialized += 1

    sd._terminate = terminate
    sd._initialize = initialize
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    assert not refresh_devices()
    assert refresh_devices()
    assert calls == ["terminate", "initialize", "initialize"]


def test_cancelled_cue_does_not_play_after_slow_open(monkeypatch):
    stop = Event()

    class Stream:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            stop.set()
            return self

        def write(self, samples):
            pytest.fail("A cancelled cue reached the output.")

        def __exit__(self, *args):
            pass

    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(OutputStream=Stream))
    speaker = Speaker.__new__(Speaker)
    speaker.settings = Settings("", "")
    speaker.tone(True, stop)
