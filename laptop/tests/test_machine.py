from threading import Event
from time import monotonic
import numpy as np
import pytest
from vexi.client import Reply, ServiceError
from vexi.machine import Machine, UNCERTAIN_WRITE, DROPPED_REQUEST
from vexi.wake import WakeHit


class FakeMic:
    def __init__(self):
        self.plans = []
        self.closed = False
        self.finish_calls = []

    def start(self, emit):
        self.emit = emit

    def configure(self, plan):
        self.plans.append(plan)

    @property
    def plan(self):
        return self.plans[-1]

    def record(self, text):
        self.emit(("mic_record", self.plan.epoch, (text, monotonic())))

    def finish(self, epoch):
        self.finish_calls.append(epoch)

    def wake(self, kind="mic_wake"):
        self.emit((kind, self.plan.epoch, WakeHit(np.zeros(1280), .7, 1)))

    def close(self):
        self.closed = True


class Parts:
    def __init__(self):
        self.log = []
        self.answers = [Reply("c", "Hello.")]
        self.ask_gate = Event()
        self.ask_gate.set()
        self.play_gate = Event()
        self.play_gate.set()
        self.verify_gate = Event()
        self.verify_gate.set()
        self.accept = True
        self.end_times = []

    def tone(self, start, stop):
        self.log.append(("tone", start))

    def transcribe(self, audio):
        return audio

    def accepts(self, hit):
        self.log.append("verify")
        self.verify_gate.wait(2)
        return self.accept

    def ask(self, text, conversation, source):
        self.log.append(("ask", text, conversation, source))
        self.ask_gate.wait(2)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def forget(self, conversation):
        self.log.append(("forget", conversation))

    def speak(self, text, stop, first):
        self.log.append(("speak", text))
        first()
        while not self.play_gate.wait(.005) and not stop.is_set():
            pass
        self.log.append(("ended", text))
        self.end_times.append(monotonic())
        return not stop.is_set()


def reach(machine, predicate):
    deadline = monotonic() + 3
    while not predicate():
        assert monotonic() < deadline, (machine.state, machine.turn)
        machine.step(.01)


@pytest.fixture
def build():
    machines = []
    def make(**kwargs):
        parts = Parts()
        mic = FakeMic()
        options = {"guard": 0, "follow_up": 0, "wake_check": parts}
        options.update(kwargs)
        machine = Machine(mic, parts, parts, parts, **options)
        machines.append(machine)
        machine.start()
        return machine, parts, mic
    yield make
    for machine in machines:
        machine.close()


def press(m):
    m.trigger()
    m.step()


def record(m, mic, text="question"):
    mic.record(text)
    reach(m, lambda: m.state != "listening" or mic.plan.reuse == "tail")


def asked(parts):
    return [item for item in parts.log if isinstance(item, tuple) and item[0] == "ask"]


def turn(m, mic, text="question"):
    press(m)
    record(m, mic, text)


def test_normal(build):
    m, p, mic = build()
    turn(m, mic)
    reach(m, lambda: m.state == "idle")
    assert m.conversation == "c"
    assert asked(p) == [("ask", "question", None, "direct")]
    assert ("speak", "Hello.") in p.log


def test_silence_and_early_finish(build):
    m, p, mic = build()
    press(m)
    press(m)
    assert mic.finish_calls == [mic.plan.epoch]
    record(m, mic, "")
    reach(m, lambda: m.state == "idle")
    assert not asked(p)
    assert ("tone", False) in p.log


@pytest.mark.parametrize("trigger", ["shortcut", "wake", "speech"])
def test_thinking_interrupt(build, trigger):
    m, p, mic = build(interrupt="speech" if trigger == "speech" else "wake")
    p.answers = [Reply("old", "Approve?", True), Reply("new", "New answer")]
    p.ask_gate.clear()
    turn(m, mic)
    reach(m, lambda: len(asked(p)) == 1)
    if trigger == "shortcut":
        press(m)
    else:
        mic.wake("mic_speech" if trigger == "speech" else "mic_wake")
        m.step()
    record(m, mic, "another")
    p.ask_gate.set()
    reach(m, lambda: m.state == "idle")
    assert ("speak", "Approve?") not in p.log
    second = ("ask", "another", None, "direct" if trigger == "shortcut" else "wake")
    assert p.log.index(("forget", "old")) < p.log.index(second)
    assert m.conversation == "new"


@pytest.mark.parametrize("trigger", ["shortcut", "wake"])
def test_speaking_interrupt_confirmation(build, trigger):
    m, p, mic = build()
    p.answers = [Reply("old", "Approve?", True), Reply("new", "New answer")]
    p.play_gate.clear()
    turn(m, mic)
    reach(m, lambda: ("speak", "Approve?") in p.log)
    if trigger == "shortcut":
        press(m)
    else:
        mic.wake()
        m.step()
    p.play_gate.set()
    reach(m, lambda: m.state == "listening")
    assert mic.plan.reuse == ""
    assert mic.plan.after >= p.end_times[0]
    record(m, mic, "yes")
    reach(m, lambda: m.state == "idle")
    second = asked(p)[1]
    assert p.log.index(("forget", "old")) < p.log.index(second)
    assert second[2] is None


def test_confirmation_order_and_guard(build):
    m, p, mic = build(guard=.08)
    p.answers = [Reply("c", "Approve?", True), Reply("c", "Done.")]
    p.play_gate.clear()
    turn(m, mic)
    reach(m, lambda: ("speak", "Approve?") in p.log)
    playback_epoch = mic.plan.epoch
    # Simulate a frame/record event from the microphone during the question.
    m.events.put(("mic_record", playback_epoch, ("yes", monotonic())))
    m.step()
    assert len(asked(p)) == 1
    p.play_gate.set()
    reach(m, lambda: m.state == "listening")
    assert mic.plan.after - p.end_times[0] >= m.guard
    assert mic.plan.reuse == ""
    m.events.put(("mic_record", playback_epoch, ("yes", monotonic())))
    m.step()
    assert len(asked(p)) == 1
    record(m, mic, "yes")
    reach(m, lambda: m.state == "idle")
    assert asked(p)[1] == ("ask", "yes", "c", "direct")


def test_confirmation_silence_forgets(build):
    m, p, mic = build()
    p.answers = [Reply("c", "Approve?", True)]
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    record(m, mic, "")
    reach(m, lambda: m.state == "idle" and not m.network_busy)
    assert ("forget", "c") in p.log
    assert m.conversation is None


def test_late_confirmation_result_once(build, capsys):
    m, p, mic = build()
    p.answers = [Reply("c", "Approve?", True), Reply("c", "Saved."),
                 Reply("new", "New answer.")]
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    p.ask_gate.clear()
    record(m, mic, "yes")
    reach(m, lambda: len(asked(p)) == 2)
    press(m)
    record(m, mic, "new question")
    p.ask_gate.set()
    reach(m, lambda: m.state == "idle")
    spoken = [x for x in p.log if isinstance(x, tuple) and x[0] == "speak"]
    assert spoken == [("speak", "Approve?"), ("speak", "New answer."), ("speak", "Saved.")]
    assert asked(p)[2][2] is None
    assert capsys.readouterr().out.count("Vexi (late confirmation): Saved.") == 1


@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("definite_refusal", [False, True])
def test_confirmation_error_reports_uncertainty(build, capsys, stale, definite_refusal):
    m, p, mic = build()
    error = ServiceError("Request refused.", definite_refusal=definite_refusal)
    p.answers = [Reply("c", "Approve?", True), error, Reply("new", "New answer.")]
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    p.ask_gate.clear()
    record(m, mic, "yes")
    reach(m, lambda: len(asked(p)) == 2)
    if stale:
        press(m)
        record(m, mic, "new question")
    p.ask_gate.set()
    reach(m, lambda: m.state == "idle" and not m.network_busy)
    expected = "Request refused." if definite_refusal else UNCERTAIN_WRITE
    assert p.log.count(("speak", expected)) == 1
    assert len(asked(p)) == (3 if stale else 2)
    assert ("forget", "c") in p.log
    if stale:
        assert asked(p)[2][2] is None
        assert p.log.index(("speak", "New answer.")) < p.log.index(("speak", expected))
        assert capsys.readouterr().out.count("Vexi (late confirmation): " + expected) == 1


def test_late_confirmation_question_is_dropped(build, capsys):
    m, p, mic = build()
    p.answers = [Reply("c", "Approve?", True),
                 Reply("old", "Approve another write?", True),
                 Reply("new", "New answer.")]
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    p.ask_gate.clear()
    record(m, mic, "yes")
    reach(m, lambda: len(asked(p)) == 2)
    press(m)
    record(m, mic, "new question")
    p.ask_gate.set()
    reach(m, lambda: m.state == "idle" and not m.network_busy)
    assert ("speak", "Approve another write?") not in p.log
    assert p.log.count(("speak", DROPPED_REQUEST)) == 1
    assert p.log.index(("forget", "old")) < p.log.index(asked(p)[2])
    assert asked(p)[2][2] is None and not m.pending
    output = capsys.readouterr().out
    assert "Approve another write?" not in output
    assert output.count("Vexi (late confirmation): " + DROPPED_REQUEST) == 1


def test_late_confirmation_after_new_turn_silence(build):
    m, p, mic = build()
    p.answers = [Reply("c", "Approve?", True), Reply("c", "Saved.")]
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    p.ask_gate.clear()
    record(m, mic, "yes")
    reach(m, lambda: len(asked(p)) == 2)
    press(m)
    record(m, mic, "")
    reach(m, lambda: m.state == "idle")
    assert ("speak", "Saved.") not in p.log
    p.ask_gate.set()
    reach(m, lambda: ("speak", "Saved.") in p.log and m.state == "idle")
    assert p.log.count(("speak", "Saved.")) == 1


def test_interrupt_off_still_accepts_shortcut(build):
    m, p, mic = build(interrupt="off")
    p.ask_gate.clear()
    p.answers = [Reply("old", "Discarded"), Reply("new", "New answer")]
    turn(m, mic)
    reach(m, lambda: len(asked(p)) == 1)
    assert mic.plan.mode == "hold"
    press(m)
    record(m, mic, "new question")
    p.ask_gate.set()
    reach(m, lambda: m.state == "idle")
    assert ("speak", "Discarded") not in p.log


def test_ignored_null(build):
    m, p, mic = build()
    p.answers = [Reply(None, "", ignored=True)]
    m.conversation = "old"
    turn(m, mic)
    reach(m, lambda: m.state == "idle")
    assert m.conversation is None
    assert ("tone", False) in p.log


def test_expiry(build):
    m, p, mic = build()
    m.conversation = "old"
    m.last -= 901
    turn(m, mic)
    reach(m, lambda: m.state == "idle")
    assert asked(p)[0][2] is None


def test_error_no_followup_or_retry(build):
    m, p, mic = build(follow_up=6)
    p.answers = [ServiceError("Unavailable.")]
    turn(m, mic)
    reach(m, lambda: m.state == "idle")
    assert ("speak", "Unavailable.") in p.log
    assert len(asked(p)) == 1


def test_wake_one_breath_and_source(build):
    m, p, mic = build()
    mic.wake()
    m.step()
    assert mic.plan.reuse == "hit"
    record(m, mic, "I think the video finished a moment ago. Hey Jarves, how is Atlas?")
    reach(m, lambda: m.state == "idle")
    assert asked(p) == [("ask", "how is Atlas?", None, "wake")]


def test_wake_rejection_while_recording(build):
    m, p, mic = build()
    p.accept = False
    mic.wake()
    m.step()
    reach(m, lambda: m.state == "idle")
    assert not asked(p)
    assert ("tone", False) in p.log


def test_wake_waits_for_check(build):
    m, p, mic = build()
    p.verify_gate.clear()
    mic.wake()
    m.step()
    record(m, mic, "Hey Jarvis, question")
    assert m.recorded is not None and not asked(p)
    p.accept = False
    p.verify_gate.set()
    reach(m, lambda: m.state == "idle")
    assert not asked(p)


def test_phrase_only_continues(build):
    m, p, mic = build()
    mic.wake()
    m.step()
    record(m, mic, "Hey Jarvis!")
    reach(m, lambda: m.state == "listening" and mic.plan.reuse == "tail")
    record(m, mic, "what time is it?")
    reach(m, lambda: m.state == "idle")
    assert asked(p) == [("ask", "what time is it?", None, "wake")]


@pytest.mark.parametrize("text", ["", "overheard"])
def test_followup_silence_or_ignored(build, text):
    m, p, mic = build(follow_up=6)
    p.answers.append(Reply("c", "", ignored=True))
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    assert mic.plan.wait == 6 and mic.plan.cue is None
    record(m, mic, text)
    reach(m, lambda: m.state == "idle")
    assert ("tone", False) not in p.log
    assert len(asked(p)) == (2 if text else 1)
    if text:
        assert asked(p)[1] == ("ask", text, "c", "wake")


@pytest.mark.parametrize("speech_heard", [False, True])
def test_shortcut_during_followup(build, speech_heard):
    m, p, mic = build(follow_up=6)
    p.answers.append(Reply("c", "", ignored=True))
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    follow_epoch = mic.plan.epoch
    # The microphone may have finished before it sees the finish command.
    m.trigger()
    mic.record("question" if speech_heard else "")
    m.step()
    assert mic.finish_calls == [follow_epoch]
    if not speech_heard:
        reach(m, lambda: m.listen_kind == "direct" and mic.plan.epoch != follow_epoch)
        assert m.state == "listening" and mic.plan.cue is not None
        assert mic.plan.wait == 5 and mic.plan.reuse == ""
        assert len(asked(p)) == 1
        record(m, mic, "question")
    reach(m, lambda: m.state == "idle")
    assert asked(p)[1] == ("ask", "question", "c", "wake" if speech_heard else "direct")


@pytest.mark.parametrize("word", ["Stop!", "Never mind.", "cancel", "go away",
                                  "nevermind", "forget it"])
def test_local_stop(build, word):
    m, p, mic = build()
    turn(m, mic, word)
    reach(m, lambda: m.state == "idle")
    assert not asked(p)
    assert ("tone", False) not in p.log


@pytest.mark.parametrize("word", ["cancel", "nevermind", "forget it"])
def test_confirmation_stop_sent(build, word):
    m, p, mic = build()
    p.answers = [Reply("c", "Approve?", True), Reply("c", "Cancelled.")]
    turn(m, mic)
    reach(m, lambda: m.state == "listening")
    record(m, mic, word)
    reach(m, lambda: m.state == "idle")
    assert asked(p)[1] == ("ask", word, "c", "direct")


def test_wake_off(build):
    m, p, mic = build(wake=False, follow_up=6)
    assert mic.plan.mode == "closed"
    turn(m, mic)
    reach(m, lambda: m.state == "idle")
    assert mic.plan.mode == "closed"
    assert [plan.mode for plan in mic.plans].count("listen") == 1


@pytest.mark.parametrize("state", ["idle", "listening", "thinking", "speaking"])
def test_mute_and_shutdown(build, state):
    m, p, mic = build()
    if state == "listening":
        press(m)
    elif state == "thinking":
        p.ask_gate.clear()
        turn(m, mic)
        reach(m, lambda: len(asked(p)) == 1)
    elif state == "speaking":
        p.play_gate.clear()
        turn(m, mic)
        reach(m, lambda: ("speak", "Hello.") in p.log)
    assert m.state == state
    m.toggle_mute()
    m.step()
    assert m.state == "muted" and mic.plan.mode == "closed"
    press(m)
    assert m.state == "muted" and mic.plan.mode == "closed"
    p.ask_gate.set()
    p.play_gate.set()
    m.toggle_mute()
    reach(m, lambda: m.state == "idle")
    reach(m, lambda: not m.network_busy and m.playing is None)
    assert mic.plan.mode == "wake"
    m.close()
    assert mic.closed


@pytest.mark.parametrize("state", ["idle", "listening", "thinking", "speaking", "muted"])
def test_quit_every_state(build, state):
    m, p, mic = build()
    if state == "listening":
        press(m)
    elif state == "thinking":
        p.ask_gate.clear()
        turn(m, mic)
        reach(m, lambda: len(asked(p)) == 1)
    elif state == "speaking":
        p.play_gate.clear()
        turn(m, mic)
        reach(m, lambda: ("speak", "Hello.") in p.log)
    elif state == "muted":
        m.toggle_mute()
        m.step()
    assert m.state == state
    m.quit()
    reach(m, lambda: m.closed)
    assert mic.closed
    p.ask_gate.set()
    p.play_gate.set()



@pytest.mark.parametrize("text", ["Hey, Jarvis.", "Hey Jarvis, how's Orion?"])
def test_phrase_during_followup(build, text):
    m, p, mic = build(follow_up=6)
    turn(m, mic)
    reach(m, lambda: m.listen_kind == "follow")
    p.answers.append(Reply("c", "Fine."))
    follow_epoch = mic.plan.epoch
    mic.record(text)
    if text == "Hey, Jarvis.":
        # The phrase alone opens a fresh listen and never reaches the service.
        reach(m, lambda: m.listen_kind == "wake" and m.state == "listening")
        assert mic.plan.epoch > follow_epoch and mic.plan.mode == "listen"
        assert len(asked(p)) == 1
    else:
        reach(m, lambda: len(asked(p)) == 2)
        assert asked(p)[-1][1] == text
