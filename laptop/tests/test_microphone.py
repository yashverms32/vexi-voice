from queue import Queue, Empty
from time import monotonic, sleep
from threading import Event
import numpy as np
import pytest
from vexi.microphone import Frame, Microphone, Plan, CHUNK, Cue, Capture


class Vad:
    def reset(self):
        pass

    def __call__(self, audio):
        return float(bool(np.any(audio)))


class Detector:
    def __init__(self):
        self.resets = 0
        self.seen = []

    def reset(self):
        self.resets += 1

    def score(self, audio):
        self.seen.append(int(audio[0]))
        return 0.9 if audio[0] == 7 else 0


class Sources:
    def __init__(self):
        self.frames = Queue()
        self.opens = []
        self.closes = 0
        self.fail_opens = 0
        self.active = False

    def __call__(self):
        return self

    def __enter__(self):
        self.opens.append(monotonic())
        if self.fail_opens:
            self.fail_opens -= 1
            raise OSError()
        assert not self.active
        self.active = True
        return self

    def __exit__(self, *_):
        if self.active:
            self.closes += 1
            self.active = False

    def read(self, timeout):
        try:
            frame = self.frames.get(timeout=timeout)
        except Empty:
            return None
        if frame is None:
            raise OSError()
        return frame

    def feed(self, value, count=1, start=None):
        for _ in range(count):
            self.frames.put(Frame(np.full(CHUNK, value, dtype=np.int16),
                                  monotonic() if start is None else start))


def wait_for(predicate, timeout=2):
    until = monotonic() + timeout
    while not predicate():
        assert monotonic() < until
        sleep(.005)


@pytest.fixture
def parts():
    source, detector, events = Sources(), Detector(), Queue()
    mic = Microphone(source, Vad(), detector, cooldown=0,
                     retry_min=.04, retry_max=.16)
    mic.start(events.put)
    yield mic, source, detector, events
    mic.close()
    assert not source.active


def test_one_stream_one_breath(parts):
    mic, source, detector, events = parts
    mic.configure(Plan(1, "wake"))
    wait_for(lambda: source.active)
    source.feed(0, 4)
    source.feed(7)
    kind, epoch, hit = events.get(timeout=2)
    assert (kind, epoch) == ("mic_wake", 1)
    # First question word arrives before the state loop acknowledges the wake.
    source.feed(9)
    source.feed(8, 4)
    mic.configure(Plan(2, "listen", reuse="hit", capture=hit.capture))
    source.feed(0, 15)
    kind, epoch, (audio, _) = events.get(timeout=2)
    assert (kind, epoch) == ("mic_record", 2)
    assert 7 in audio and 9 in audio and 8 in audio
    assert len(source.opens) == 1 and source.closes == 0


def test_after_playback_cutoff_and_reset(parts):
    mic, source, detector, events = parts
    mic.configure(Plan(1, "wake"))
    wait_for(lambda: source.active)
    source.feed(2, 4)
    wait_for(lambda: len(detector.seen) == 4)
    boundary = monotonic()
    mic.configure(Plan(2, "listen", after=boundary))
    # These frames arrive late but were captured during playback.
    source.feed(7, 10, start=boundary - 1)
    source.feed(3, 5, start=boundary + .01)
    source.feed(0, 15, start=boundary + .02)
    kind, epoch, payload = events.get(timeout=2)
    if epoch == 1:
        # A read already in progress may post an old event. The machine discards it.
        kind, epoch, payload = events.get(timeout=2)
    audio, _ = payload
    assert (kind, epoch) == ("mic_record", 2)
    assert 7 not in audio and 3 in audio
    resets = detector.resets
    mic.configure(Plan(3, "wake", after=monotonic()))
    wait_for(lambda: detector.resets > resets)
    source.feed(7)
    _, _, hit = events.get(timeout=2)
    assert set(hit.audio) == {7}


def test_tone_does_not_count_as_speech():
    cue = Cue(0, 1)
    capture = Capture(Vad(), 1, cue)
    for _ in range(13):
        done = capture.feed(Frame(np.ones(CHUNK, dtype=np.int16), .5))
    assert done and not len(capture.result())


def test_cue_suppression_expires_even_when_output_is_still_opening():
    audio = np.ones(CHUNK, dtype=np.int16)
    cue = Cue(10)
    assert cue.overlaps(Frame(audio, 11.49))
    assert not cue.overlaps(Frame(audio, 11.5))
    capture = Capture(Vad(), 5, cue)
    capture.feed(Frame(audio, 9.8))
    for index in range(18):
        assert not capture.feed(Frame(audio, 10 + index * .08))
    # The cue expires and subsequent actual speech is detected.
    assert not capture.feed(Frame(audio, 11.6))
    assert capture.detector.heard
    cue.end = 10.2
    assert not cue.overlaps(Frame(audio, 10.29))


def test_refresh_after_failed_open_and_lost_stream():
    source = Sources()
    source.fail_opens = 2
    refreshed = []

    def refresh():
        assert not source.active
        refreshed.append(len(source.opens))
        # The first refresh is skipped because output is busy.
        return len(refreshed) > 1

    mic = Microphone(source, Vad(), Detector(), retry_min=.04, refresh=refresh)
    mic.start(lambda event: None)
    try:
        mic.configure(Plan(1, "wake"))
        wait_for(lambda: source.active)
        assert refreshed == [1, 2]
        source.frames.put(None)
        wait_for(lambda: source.active and len(source.opens) == 4)
        assert refreshed == [1, 2, 3]
    finally:
        mic.close()


def test_mute_during_device_refresh_prevents_reopening():
    source = Sources()
    source.fail_opens = 1
    refreshing = Event()
    release = Event()

    def refresh():
        refreshing.set()
        return release.wait(2)

    mic = Microphone(source, Vad(), Detector(), retry_min=.04, refresh=refresh)
    mic.start(lambda event: None)
    try:
        mic.configure(Plan(1, "wake"))
        assert refreshing.wait(2)
        mic.configure(Plan(2, "closed"))
        release.set()
        wait_for(lambda: mic.plan.mode == "closed")
        assert len(source.opens) == 1 and not source.active
        mic.configure(Plan(3, "wake"))
        wait_for(lambda: source.active)
        assert len(source.opens) == 2
    finally:
        release.set()
        mic.close()


@pytest.mark.parametrize("heard", [False, True])
def test_early_finish_distinguishes_silence_from_speech(parts, heard):
    mic, source, detector, events = parts
    mic.configure(Plan(1, "listen"))
    wait_for(lambda: source.active)
    source.feed(3 if heard else 0, 2)
    wait_for(lambda: source.frames.empty())
    mic.finish(1)
    kind, epoch, (audio, _) = events.get(timeout=2)
    assert (kind, epoch) == ("mic_record", 1)
    assert bool(len(audio)) is heard


def test_mute_closes_stream_and_survives_reconnect(parts):
    mic, source, detector, events = parts
    mic.configure(Plan(1, "wake"))
    wait_for(lambda: source.active)
    source.frames.put(None)
    wait_for(lambda: not source.active)
    mic.configure(Plan(2, "closed"))
    sleep(.2)
    assert not source.active
    assert len(source.opens) == 1
    mic.configure(Plan(3, "wake"))
    wait_for(lambda: source.active)
    mic.configure(Plan(4, "closed"))
    wait_for(lambda: not source.active)
    assert source.closes == 2


def test_reconnect_backoff(parts, capsys):
    mic, source, detector, events = parts
    source.fail_opens = 3
    mic.configure(Plan(1, "wake"))
    wait_for(lambda: source.active)
    differences = np.diff(source.opens)
    assert len(differences) == 3
    assert differences[0] >= .04
    assert differences[1] >= .08
    assert differences[2] >= .16
    assert capsys.readouterr().out.count("Microphone unavailable") == 1


def test_recording_failure_discards_audio(parts):
    mic, source, detector, events = parts
    mic.configure(Plan(1, "listen"))
    wait_for(lambda: source.active)
    source.feed(3, 3)
    source.frames.put(None)
    assert events.get(timeout=2) == ("mic_failed", 1, None)


def test_wake_off_stream_only_during_listen(parts):
    mic, source, detector, events = parts
    sleep(.06)
    assert not source.opens
    mic.configure(Plan(1, "listen"))
    wait_for(lambda: source.active)
    source.feed(3, 4)
    source.feed(0, 14)
    assert events.get(timeout=2)[0] == "mic_record"
    mic.configure(Plan(2, "closed"))
    wait_for(lambda: not source.active)


def test_sleep_gap_reopens_stream():
    source, detector = Sources(), Detector()
    offset = 0
    mic = Microphone(source, Vad(), detector,
                     clock=lambda: monotonic() + offset, retry_min=.04)
    mic.start(lambda event: None)
    try:
        mic.configure(Plan(1, "wake"))
        wait_for(lambda: source.active)
        source.feed(0)
        wait_for(lambda: detector.seen)
        # Simulate monotonic time advancing during sleep, even if audio resumes.
        offset = 5
        source.feed(0)
        wait_for(lambda: len(source.opens) == 2 and source.active)
    finally:
        mic.close()

