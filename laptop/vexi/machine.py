from collections import deque
from dataclasses import dataclass
from queue import Empty, Queue
from threading import Event, Lock, Thread
from time import monotonic, sleep
from typing import Callable
import re

from .client import Reply, ServiceError
from .microphone import Cue, Plan
from .wake import WakeHit, remove_phrase

STOP_WORDS = {"stop", "never mind", "nevermind", "forget it", "cancel", "go away"}
UNCERTAIN_WRITE = "I lost the connection, so I don't know if that went through. Check before trying again."
DROPPED_REQUEST = "The new request was dropped because of the interruption."


@dataclass(frozen=True)
class Request:
    turn: int
    text: str
    source: str
    confirmation: bool


@dataclass(frozen=True)
class Result:
    request: Request
    reply: Reply | ServiceError
    previous: str | None
    elapsed: float


class Machine:
    """Only this event loop changes turns, conversation IDs or confirmation state."""
    def __init__(self, microphone, transcriber, client, speaker, show_text=True,
                 clock: Callable[[], float] = monotonic, guard: float = 0.2,
                 wake: bool = True, wake_check=None, phrase: str = "hey jarvis",
                 follow_up: float = 6, interrupt: str = "wake",
                 observe: Callable[[str], None] = lambda _: None):
        self.microphone = microphone
        self.transcriber = transcriber
        self.client = client
        self.speaker = speaker
        self.show_text = show_text
        self.clock = clock
        self.guard = guard
        self.wake = wake
        self.wake_check = wake_check
        self.phrase = phrase
        self.follow_up = follow_up if wake else 0
        self.interrupt = interrupt if wake else "off"
        self.observe = observe
        self.events = Queue()
        self.audio_lock = Lock()
        self.stt_lock = Lock()
        self.state = "idle"
        self.turn = 0
        self.epoch = 0
        self.stop = Event()
        self.turn_cancel = Event()
        self.conversation: str | None = None
        self.last = clock()
        self.pending = False
        self.listen_kind = "direct"
        self.follow_shortcut_epoch: int | None = None
        self.wake_verified = True
        self.recorded = None
        self.strip_wake = False
        self.network_busy = False
        self.active_request: Request | None = None
        self.deferred: Request | None = None
        self.forgets = deque()
        self.late = deque()
        self.playing: int | None = None
        self.play_kind = ""
        self.restart = None
        self.muted_notice = False
        self.closed = False

    def start(self) -> None:
        self.microphone.start(self.events.put)
        self._idle()

    def trigger(self, source: str = "direct") -> None:
        self.events.put(("press", -1, source))

    def toggle_mute(self) -> None:
        self.events.put(("mute", -1, None))

    def quit(self) -> None:
        self.events.put(("quit", -1, None))

    def _job(self, kind: str, work, turn: int | None = None) -> None:
        number = self.turn if turn is None else turn

        def run():
            try:
                result = work()
            except Exception:
                result = RuntimeError("A local audio or model operation failed.")
            self.events.put((kind, number, result))

        Thread(target=run, daemon=True, name=kind).start()

    def _state(self, state: str) -> None:
        self.state = state
        self.observe(state)

    def _mic(self, mode: str, *, reuse: str = "", hit: WakeHit | None = None,
             wait: float = 5, cue: Cue | None = None) -> None:
        self.epoch += 1
        self.microphone.configure(Plan(self.epoch, mode,
                                       0 if reuse else self.clock(), reuse,
                                       hit.capture if hit else None, wait, cue,
                                       keep_open=self.wake))

    def _rest_mode(self) -> str:
        return "wake" if self.wake and self.playing is None else (
            "hold" if self.wake else "closed")

    def _interrupt_mode(self) -> str:
        if self.interrupt in ("wake", "speech"):
            return self.interrupt
        return "hold" if self.wake else "closed"

    def _invalidate(self) -> None:
        self.stop.set()
        self.turn_cancel.set()
        self.turn_cancel = Event()
        self.turn += 1
        self.deferred = None
        self.recorded = None
        self.restart = None
        self.follow_shortcut_epoch = None

    def _cue(self, start: bool) -> Cue:
        cue = Cue(self.clock())
        stop = self.stop

        def play():
            try:
                with self.audio_lock:
                    if not self.closed and not stop.is_set():
                        self.speaker.tone(start, stop)
            except Exception:
                print("Could not play the listening tone.")
            finally:
                cue.end = self.clock()

        Thread(target=play, daemon=True, name="cue").start()
        return cue

    def _begin(self, kind: str, hit: WakeHit | None = None, *,
               keep_hit: bool = False, resume: bool = False,
               verify: bool = False) -> None:
        self._invalidate()
        self.stop = Event()
        self.listen_kind = kind
        self.wake_verified = None if verify else True
        self.strip_wake = kind == "wake" and hit is not None and keep_hit and verify
        self._state("listening")
        cue = None if kind == "follow" or resume else self._cue(True)
        reuse = "hit" if keep_hit else "tail" if resume else ""
        self._mic("listen", reuse=reuse, hit=hit, cue=cue,
                  wait=self.follow_up if kind == "follow" else 5)
        if verify:
            cancelled = self.turn_cancel
            def check():
                with self.stt_lock:
                    if cancelled.is_set():
                        return False
                    return self.wake_check.accepts(hit)
            self._job("verified", check)

    def _idle(self) -> None:
        self.last = self.clock()
        if self.late and self.playing is None:
            self._speak(self.late.popleft(), "late")
            return
        self._state("idle")
        self._mic(self._rest_mode())

    def _forget(self, conversation: str | None) -> None:
        if conversation == self.conversation:
            self.conversation = None
            self.pending = False
        if conversation and conversation not in self.forgets:
            self.forgets.append(conversation)
        self._pump_network()

    def _send(self, text: str) -> None:
        confirmation = self.pending and self.listen_kind == "confirmation"
        if self.pending and not confirmation:
            self._forget(self.conversation)
        source = "direct" if self.listen_kind in ("direct", "confirmation") else "wake"
        self.deferred = Request(self.turn, text, source, confirmation)
        self._pump_network()

    def _pump_network(self) -> None:
        # Serialize forget and ask. Even a failed forget leaves its ID retired.
        if self.network_busy or self.closed:
            return
        if self.forgets:
            conversation = self.forgets.popleft()
            self.network_busy = True
            self._job("forgot", lambda: self.client.forget(conversation))
            return
        request, self.deferred = self.deferred, None
        if request is None or request.turn != self.turn or self.state == "muted":
            return
        previous = self.conversation
        self.pending = False
        self.active_request = request
        self.network_busy = True
        start = self.clock()

        def ask():
            try:
                reply = self.client.ask(request.text, previous, request.source)
            except ServiceError as error:
                reply = error
            except Exception:
                reply = ServiceError("I couldn't reach Vexi's service.")
            return Result(request, reply, previous, self.clock() - start)

        self._job("reply", ask)

    def _speak(self, text: str, kind: str) -> None:
        if kind != "muted_tone":
            self._state("speaking")
        self.stop = stop = Event()
        self.playing = self.turn
        self.play_kind = kind
        if kind != "muted_tone":
            mode = ("hold" if self.wake else "closed") if kind == "tone" else self._interrupt_mode()
            self._mic(mode)
        start = self.clock()
        if self.show_text and text and kind != "late":
            print("Vexi:", text)

        def playback():
            with self.audio_lock:
                try:
                    if self.closed or stop.is_set():
                        return False
                    if kind in ("tone", "muted_tone"):
                        self.speaker.tone(False, stop)
                        return not stop.is_set()
                    return self.speaker.speak(text, stop, lambda:
                        print(f"Reply to first sound: {self.clock() - start:.2f}s"))
                finally:
                    # The completion event is posted only after the output has drained.
                    sleep(self.guard)

        self._job("spoken", playback)

    def _interrupt_turn(self, kind: str, hit: WakeHit | None = None,
                        verify: bool = False) -> None:
        if self.pending:
            self._forget(self.conversation)
        if self.active_request is not None and self.active_request.turn == self.turn:
            # A request still on its way could leave a new pending write.
            self.conversation = None
        self._invalidate()
        if self.playing is not None:
            # During playback the trigger can interrupt, but its audio cannot be a reply.
            self.restart = (kind, hit, verify)
            self._state("thinking")
            self._mic("hold" if self.wake else "closed")
            return
        self._begin(kind, hit, keep_hit=hit is not None, verify=verify)

    def _press(self, source: str) -> None:
        if self.state == "muted":
            if self.playing is None:
                self._speak("", "muted_tone")
            elif self.play_kind != "muted_tone":
                self.muted_notice = True
            return
        if self.state == "listening":
            if self.listen_kind == "follow":
                self.follow_shortcut_epoch = self.epoch
            self.microphone.finish(self.epoch)
            return
        if self.restart is not None:
            self.restart = ("direct", None, False)
            return
        if self.state == "idle" and self.clock() - self.last >= 900:
            self.conversation = None
        self._interrupt_turn("direct" if source == "direct" else "wake")

    def _mute(self) -> None:
        if self.state == "muted":
            self.muted_notice = False
            self.stop.set()
            self._idle()
            return
        if self.pending:
            self._forget(self.conversation)
        if self.active_request is not None and self.active_request.turn == self.turn:
            self.conversation = None
        self._invalidate()
        self.stop = Event()
        self._state("muted")
        self._mic("closed")

    def _reply(self, result: Result) -> None:
        self.network_busy = False
        self.active_request = None
        reply = result.reply
        if isinstance(reply, ServiceError):
            error_text = (UNCERTAIN_WRITE if result.request.confirmation
                          and not reply.definite_refusal else str(reply))
        if result.request.turn != self.turn:
            if result.request.confirmation:
                if isinstance(reply, Reply):
                    text = DROPPED_REQUEST if reply.needs_yes else reply.reply
                else:
                    text = error_text
                if text:
                    print("Vexi (late confirmation):", text)
                    self.late.append(text)
            if isinstance(reply, Reply) and reply.needs_yes:
                self._forget(reply.conversation)
            elif isinstance(reply, ServiceError) and result.previous:
                self._forget(result.previous)
            self._pump_network()
            if self.state == "idle" and self.playing is None:
                self._idle()
            return
        print(f"Text to reply: {result.elapsed:.2f}s")
        if isinstance(reply, ServiceError):
            self._forget(result.previous)
            self._speak(error_text, "error")
        else:
            self.conversation = reply.conversation
            self.pending = reply.needs_yes
            if reply.ignored:
                if self.listen_kind == "follow":
                    self._idle()
                else:
                    self._speak("", "tone")
            else:
                self._speak(reply.reply, "confirmation" if reply.needs_yes else "answer")

    def _transcribe(self) -> None:
        if self.recorded is None or not self.wake_verified:
            return
        audio, ended = self.recorded
        self.recorded = None
        cancelled = self.turn_cancel

        def work():
            with self.stt_lock:
                if cancelled.is_set():
                    return "", 0
                text = self.transcriber.transcribe(audio)
            return text, self.clock() - ended

        self._job("text", work)

    def _nothing(self) -> None:
        if self.pending:
            self._forget(self.conversation)
        if self.listen_kind == "follow":
            self._idle()
        else:
            self._speak("", "tone")

    def _text(self, value) -> None:
        text, elapsed = value
        print(f"Listening end to text: {elapsed:.2f}s")
        if self.strip_wake:
            text, removed = remove_phrase(text, self.phrase)
            if removed and not text:
                self._begin("wake", resume=True)
                return
        elif self.listen_kind == "follow":
            # The detector is off while we record, so a phrase said during a
            # follow-up arrives as text. Alone, it means "listen to me again".
            rest, removed = remove_phrase(text, self.phrase)
            if removed and not rest:
                self._begin("wake")
                return
        if not text:
            self._nothing()
            return
        if self.show_text:
            print("You:", text)
        normalized = re.sub(r"[^\w\s]", " ", text.lower())
        if " ".join(normalized.split()) in STOP_WORDS and not self.pending:
            self._idle()
            return
        self._send(text)

    def _spoken(self, number: int, complete) -> None:
        if number != self.playing:
            return
        self.playing = None
        if self.state == "muted":
            if self.muted_notice:
                self.muted_notice = False
                self._speak("", "muted_tone")
            return
        if self.restart is not None:
            kind, hit, verify = self.restart
            self._begin(kind, hit, verify=verify)
            return
        if number != self.turn:
            self._idle()
            return
        if complete is not True:
            if self.pending:
                self._forget(self.conversation)
            if isinstance(complete, Exception):
                print(str(complete))
            self._idle()
        elif self.play_kind == "confirmation" and self.pending:
            # Fresh plan, fresh timestamp and empty ring after the playback guard.
            self._begin("confirmation")
        elif self.play_kind == "answer" and self.follow_up and not self.late:
            self._begin("follow")
        else:
            self._idle()

    def step(self, timeout: float = 0.1) -> None:
        try:
            kind, number, value = self.events.get(timeout=timeout)
        except Empty:
            if self.state == "idle" and self.clock() - self.last >= 900:
                self.conversation = None
            return
        if kind == "quit":
            self.close()
        elif kind == "press":
            self._press(value)
        elif kind == "mute":
            self._mute()
        elif kind == "reply":
            self._reply(value)
        elif kind == "forgot":
            self.network_busy = False
            if isinstance(value, Exception):
                print("Could not forget the old conversation. Starting fresh.")
            self._pump_network()
        elif kind == "spoken":
            self._spoken(number, value)
        elif kind.startswith("mic_"):
            if number != self.epoch or self.state == "muted":
                return
            if kind in ("mic_wake", "mic_speech"):
                self._interrupt_turn("wake", value, verify=kind == "mic_wake")
            elif kind == "mic_failed":
                self._invalidate()
                if self.pending:
                    self._forget(self.conversation)
                self._idle()
            elif kind == "mic_record" and self.state == "listening":
                # The microphone returns an empty clip exactly when its VAD
                # heard no speech, even if the recording ended before our press.
                if number == self.follow_shortcut_epoch and not len(value[0]):
                    self._begin("direct")
                    return
                self.follow_shortcut_epoch = None
                self.stop.set()  # Cancel a cue that has not yet reached the speaker.
                self._state("thinking")
                self._mic(self._interrupt_mode(), reuse="tail" if self.strip_wake else "")
                self.recorded = value
                self._transcribe()
        elif number == self.turn:
            if kind == "verified":
                if value is True:
                    self.wake_verified = True
                    self._transcribe()
                else:
                    self._invalidate()
                    self._speak("", "tone")
            elif kind == "text":
                if isinstance(value, Exception):
                    print(str(value))
                    self._nothing()
                else:
                    self._text(value)

    def run(self) -> None:
        while not self.closed:
            self.step()

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._invalidate()
        self.microphone.close()
        # The cue and playback share the output lock, so no sound survives shutdown.
        with self.audio_lock:
            pass

