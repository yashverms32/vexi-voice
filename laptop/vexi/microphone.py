"""The microphone thread owns the stream, detector, ring and current capture."""
from collections import deque
from dataclasses import dataclass
from queue import Empty, Full, Queue
from threading import Event, Thread
from time import monotonic
from typing import Callable
import numpy as np

from .recording import BLOCK, RATE, EndOfSpeech
from .wake import WakeHit

CHUNK = 1280
RING_CHUNKS = 32  # 2.56 seconds


@dataclass(frozen=True)
class Frame:
    audio: np.ndarray
    start: float


class SoundSource:
    """The callback just copies samples. All processing happens on the owner thread."""
    def __init__(self, device):
        self.device = device
        self.frames = Queue(maxsize=32)
        self.failed = Event()

    def __enter__(self):
        import sounddevice as sd

        def callback(data, frames, timing, status):
            if status.input_overflow:
                self.failed.set()
                return
            duration = frames / RATE
            latency = timing.currentTime - timing.inputBufferAdcTime
            # Some drivers do not supply useful ADC timestamps.
            if not 0 <= latency <= 5:
                latency = duration
            start = monotonic() - max(duration, latency)
            try:
                self.frames.put_nowait(Frame(data[:, 0].copy(), start))
            except Full:
                self.failed.set()

        self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="int16",
                                     blocksize=CHUNK, device=self.device,
                                     callback=callback, finished_callback=self.failed.set)
        try:
            self.stream.start()
        except Exception:
            self.stream.close()
            raise
        return self

    def read(self, timeout: float) -> Frame | None:
        if self.failed.is_set():
            raise OSError("Microphone interrupted.")
        try:
            return self.frames.get(timeout=timeout)
        except Empty:
            return None

    def __exit__(self, *args):
        try:
            self.stream.abort()
        finally:
            self.stream.close()


@dataclass
class Cue:
    start: float
    end: float = float("inf")

    def overlaps(self, frame: Frame) -> bool:
        # A slow or failed output device cannot suppress speech indefinitely.
        end = min(self.end + 0.08, self.start + 1.5)
        return (frame.start + len(frame.audio) / RATE > self.start
                and frame.start < end)


@dataclass(frozen=True)
class Plan:
    epoch: int
    mode: str
    after: float = 0.0
    reuse: str = ""  # "hit" retains the detected phrase; "tail" resumes after a recording.
    capture: int | None = None
    wait: float = 5.0
    cue: Cue | None = None
    keep_open: bool = True


class Capture:
    def __init__(self, vad, wait: float, cue: Cue | None):
        vad.reset()
        self.detector = EndOfSpeech(vad, wait)
        self.cue = cue
        self.remainder = np.empty(0, dtype=np.int16)
        self.suppressed = False

    def feed(self, frame: Frame) -> bool:
        suppress = self.cue is not None and self.cue.overlaps(frame)
        audio = np.concatenate((self.remainder, frame.audio))
        done = False
        for offset in range(0, len(audio) - BLOCK + 1, BLOCK):
            done = self.detector.feed(audio[offset:offset + BLOCK],
                                      suppress or (offset == 0 and self.suppressed))
        used = len(audio) // BLOCK * BLOCK
        self.remainder = audio[used:]
        self.suppressed = suppress
        return done

    def result(self) -> np.ndarray:
        audio = self.detector.result()
        return np.concatenate((audio, self.remainder)) if len(audio) else audio


class Microphone:
    def __init__(self, source: Callable, vad, detector=None, threshold: float = 0.5,
                 cooldown: float = 2.0, clock: Callable[[], float] = monotonic,
                 retry_min: float = 0.5, retry_max: float = 30,
                 refresh: Callable[[], bool] | None = None):
        self.source = source
        self.vad = vad
        self.detector = detector
        self.threshold = threshold
        self.cooldown = cooldown
        self.clock = clock
        self.retry_min = retry_min
        self.retry_max = retry_max
        self.refresh = refresh
        self.commands = Queue()
        self.stopping = Event()
        self.plan = Plan(0, "closed")
        self.ring = deque(maxlen=RING_CHUNKS)
        self.hit_frames = deque(maxlen=RING_CHUNKS + 375)
        self.hit_id = None
        self.hit_preroll = 0
        self.next_hit = 0
        self.last_hit = -float("inf")
        self.capture = None
        self.speech_remainder = np.empty(0, dtype=np.int16)
        self.speech_count = 0
        self.thread = None

    def start(self, emit: Callable) -> None:
        self.emit = emit
        self.thread = Thread(target=self._run, name="microphone")
        self.thread.start()

    def configure(self, plan: Plan) -> None:
        self.commands.put(plan)

    def finish(self, epoch: int) -> None:
        self.commands.put(epoch)

    def close(self) -> None:
        self.stopping.set()
        self.commands.put(Plan(-1, "closed"))
        if self.thread:
            self.thread.join()

    def _clear(self) -> None:
        self.ring.clear()
        self.hit_frames.clear()
        self.hit_id = None
        self.hit_preroll = 0
        self.capture = None
        self.speech_remainder = np.empty(0, dtype=np.int16)
        self.speech_count = 0

    def _reset(self) -> None:
        # Clear the model's own audio/features as well as our ring on transitions.
        if self.detector is not None:
            self.detector.reset()
        if self.vad is not None:
            self.vad.reset()

    def _apply(self, plan: Plan) -> None:
        seed = []
        preroll = 0
        if plan.reuse == "hit" and plan.capture == self.hit_id:
            seed = list(self.hit_frames)
            preroll = self.hit_preroll
        elif plan.reuse == "tail":
            seed = list(self.ring)
        self._clear()
        self.plan = plan
        self._reset()
        if plan.mode == "listen":
            self.capture = Capture(self.vad, plan.wait, plan.cue)
            # Replay the ring and the frames that arrived while the event was in flight.
            for frame in seed:
                self.capture.feed(frame)
            # The no-speech and hard limits start at detection, not before it.
            self.capture.detector.total = max(0, self.capture.detector.total - preroll)
        elif plan.reuse == "tail":
            self.ring.extend(seed)

    def _finish(self) -> None:
        if self.capture is None:
            return
        result = self.capture.result()
        epoch = self.plan.epoch
        self._clear()
        # Retain post-recording audio while the first wake transcription is evaluated.
        mode = "hold" if self.plan.keep_open else "closed"
        # Subsequent frames are already ordered by the stream. A wall-clock
        # cutoff here could drop the next word due to input device latency.
        self.plan = Plan(epoch, mode)
        self.emit(("mic_record", epoch, (result, self.clock())))

    def _command(self, command: Plan | int) -> None:
        if isinstance(command, Plan):
            self._apply(command)
        elif command == self.plan.epoch:
            self._finish()

    def _speech(self, frame: Frame) -> bool:
        audio = np.concatenate((self.speech_remainder, frame.audio))
        used = len(audio) // BLOCK * BLOCK
        for offset in range(0, used, BLOCK):
            probability = self.vad(audio[offset:offset + BLOCK])
            self.speech_count = self.speech_count + 1 if probability >= 0.5 else 0
        self.speech_remainder = audio[used:]
        return self.speech_count >= 2

    def _frame(self, frame: Frame) -> None:
        # A whole frame must have been captured after the boundary. In particular,
        # a queued callback from playback can never enter confirmation listening.
        if frame.start < self.plan.after:
            return
        if self.capture is not None:
            if self.capture.feed(frame):
                self._finish()
            return
        if self.plan.mode == "closed":
            return
        self.ring.append(frame)
        if self.hit_id is not None:
            self.hit_frames.append(frame)
            return
        if self.plan.mode == "wake":
            score = self.detector.score(frame.audio)
            detected = score >= self.threshold
        elif self.plan.mode == "speech":
            score = 1.0
            detected = self._speech(frame)
        else:
            return
        if detected and self.clock() - self.last_hit >= self.cooldown:
            self.last_hit = self.clock()
            self.next_hit += 1
            self.hit_id = self.next_hit
            self.hit_frames.extend(self.ring)
            self.hit_preroll = sum(len(item.audio) for item in self.ring)
            audio = np.concatenate([item.audio for item in self.ring])
            kind = "mic_wake" if self.plan.mode == "wake" else "mic_speech"
            self.emit((kind, self.plan.epoch, WakeHit(audio, score, self.hit_id)))

    def _run(self) -> None:
        stream = None
        delay = self.retry_min
        retry_at = 0.0
        warned = False
        refresh_needed = False
        last_frame = self.clock()
        opened_at = last_frame
        try:
            while not self.stopping.is_set():
                # Commands wake backoff immediately, including mute and quit.
                try:
                    timeout = 0.0
                    if stream is None:
                        timeout = (None if self.plan.mode == "closed"
                                   else max(0, retry_at - self.clock()))
                    command = self.commands.get(timeout=timeout)
                    while True:
                        # Even a quick mute/unmute must close the old stream.
                        if (isinstance(command, Plan) and command.mode == "closed"
                                and stream is not None):
                            self._close_stream(stream)
                            stream = None
                        self._command(command)
                        command = self.commands.get_nowait()
                except Empty:
                    pass
                if self.stopping.is_set():
                    break
                if self.plan.mode == "closed":
                    if stream is not None:
                        self._close_stream(stream)
                        stream = None
                    continue
                if stream is None and self.clock() < retry_at:
                    continue
                try:
                    if stream is None:
                        if refresh_needed and self.refresh is not None:
                            # The input has closed. Refresh may skip this attempt
                            # if the speaker is using PortAudio.
                            refresh_needed = not self.refresh()
                        # Mute or quit may have arrived during PortAudio reinitialization.
                        if self.stopping.is_set() or not self.commands.empty():
                            continue
                        refresh_needed = False
                        stream = self.source()
                        stream.__enter__()
                        opened_at = last_frame = self.clock()
                    frame = stream.read(0.05)
                    now = self.clock()
                    if now - last_frame > 1.5:
                        raise OSError("Microphone stopped delivering audio.")
                    if frame is None:
                        continue
                    last_frame = now
                    if last_frame - opened_at >= 3:
                        delay = self.retry_min
                        warned = False
                    self._frame(frame)
                except Exception:
                    if stream is not None:
                        self._close_stream(stream)
                        stream = None
                    refresh_needed = True
                    if not warned:
                        print("Microphone unavailable. Waiting to reconnect.")
                        warned = True
                    if self.capture is not None:
                        self.emit(("mic_failed", self.plan.epoch, None))
                        mode = "hold" if self.plan.keep_open else "closed"
                        self.plan = Plan(self.plan.epoch, mode)
                    self._clear()
                    self._reset()
                    retry_at = self.clock() + delay
                    delay = min(self.retry_max, delay * 2)
        finally:
            if stream is not None:
                self._close_stream(stream)
            self._clear()

    @staticmethod
    def _close_stream(stream) -> None:
        try:
            stream.__exit__(None, None, None)
        except Exception:
            pass

