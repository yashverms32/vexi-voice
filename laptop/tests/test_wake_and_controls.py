from queue import Queue
from threading import get_ident
from time import monotonic, sleep
from types import SimpleNamespace
import numpy as np
import pytest
from vexi.hotkey import Hotkey
from vexi.settings import Settings
from vexi.tray import Tray, icon_image, LABELS
from vexi.wake import WakeCheck, WakeHit, remove_phrase
from vexi.wake_test import run_wake_test


@pytest.mark.parametrize("text,question", [
    ("Hey Jarvis, how's Atlas?", "how's Atlas?"),
    ("Hey Jervis. How is Atlas?", "How is Atlas?"),
    ("Hey Travis, what's up?", "what's up?"),
    ("Hey Jarvis!", ""),
])
def test_phrase_removal(text, question):
    assert remove_phrase(text, "hey jarvis") == (question, True)


def test_phrase_generic_and_ordinary():
    assert remove_phrase("Hello Vexi, what's new?", "hello vexi") == ("what's new?", True)
    assert remove_phrase("The weather is pleasant.", "hey jarvis") == (
        "The weather is pleasant.", False)


def test_phrase_removal_discards_prior_speech():
    text = "I thought the video was over and we could go home. Hey Jarvis, how's Atlas?"
    assert remove_phrase(text, "hey jarvis") == ("how's Atlas?", True)
    # A later exact match wins over an earlier near miss.
    assert remove_phrase("Hey Jervis said something. Hey Jarvis, help me.", "hey jarvis") == (
        "help me.", True)
    # Equal matches retain the earliest, so a repeated phrase in the question stays.
    assert remove_phrase("Hey Jarvis, what does Hey Jarvis mean?", "hey jarvis") == (
        "what does Hey Jarvis mean?", True)
    assert remove_phrase("İstanbul is beautiful. Hey Jarvis, help.", "hey jarvis") == (
        "help.", True)
    text = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen Hey Jarvis"
    assert remove_phrase(text, "hey jarvis") == (text, False)


def test_independent_check_no_hints():
    class STT:
        calls = 0
        def transcribe(self, audio, *, hinted):
            assert not hinted
            self.calls += 1
            return self.text
    stt = STT()
    checker = WakeCheck(stt, "hey jarvis")
    stt.text = "Hey Jervis, help"
    assert checker.accepts(WakeHit(np.zeros(1280), .6, 1))
    stt.text = "The weather is pleasant"
    assert not checker.accepts(WakeHit(np.zeros(1280), .6, 1))
    assert checker.accepts(WakeHit(np.zeros(1280), .8, 1))
    assert checker.accepts(WakeHit(np.zeros(1280), .95, 1))
    assert stt.calls == 2


def test_wake_settings(tmp_path, monkeypatch):
    path = tmp_path / "fake-settings"
    path.write_text("WAKE=0\nWAKE_MODEL=other.onnx\nWAKE_PHRASE=hello vexi\n"
                    "WAKE_THRESHOLD=0.4\nWAKE_COOLDOWN=3\nFOLLOW_UP_SECONDS=4\n"
                    "INTERRUPT=off\nMUTE_HOTKEY=Ctrl+Shift+M\n")
    for key in ("WAKE", "WAKE_MODEL", "WAKE_PHRASE", "WAKE_THRESHOLD",
                "WAKE_COOLDOWN", "FOLLOW_UP_SECONDS", "INTERRUPT", "MUTE_HOTKEY",
                "VOICE_TOKEN", "VOICE_URL"):
        monkeypatch.delenv(key, raising=False)
    settings = Settings.load(path, require_service=False)
    assert not settings.wake and settings.wake_model.name == "other.onnx"
    assert settings.wake_phrase == "hello vexi" and settings.wake_threshold == .4
    assert settings.wake_cooldown == 3 and settings.follow_up_seconds == 4
    assert settings.interrupt == "off" and settings.mute_hotkey == "Ctrl+Shift+M"
    monkeypatch.setenv("WAKE_THRESHOLD", "nan")
    with pytest.raises(ValueError, match="WAKE_THRESHOLD"):
        Settings.load(path, require_service=False)


def wait_for(predicate):
    deadline = monotonic() + 2
    while not predicate():
        assert monotonic() < deadline
        sleep(.005)


def test_hotkey_fake_windows(monkeypatch):
    import vexi.hotkey as module
    calls = []
    messages = Queue()
    owner = get_ident()

    class User:
        def PeekMessageW(self, *args):
            pass

        def RegisterHotKey(self, hwnd, number, flags, key):
            calls.append(("register", get_ident(), number, flags, key))
            return 1

        def UnregisterHotKey(self, hwnd, number):
            calls.append(("unregister", get_ident(), number))

        def GetMessageW(self, pointer, *args):
            number = messages.get(timeout=2)
            if number == 0:
                return 0
            pointer._obj.message = 0x312
            pointer._obj.wParam = number
            return 1

        def PostThreadMessageW(self, *args):
            messages.put(0)
            return 1

    monkeypatch.setattr(module.ctypes, "windll", SimpleNamespace(
        user32=User(), kernel32=SimpleNamespace(GetCurrentThreadId=get_ident)))
    actions = Queue()
    shortcut = Hotkey("Ctrl+Alt+V", lambda: actions.put("talk"),
                      "Ctrl+Alt+M", lambda: actions.put("mute"))
    shortcut.start()
    try:
        messages.put(1)
        messages.put(2)
        assert actions.get(timeout=2) == "talk"
        assert actions.get(timeout=2) == "mute"
    finally:
        shortcut.close()
    assert len(calls) == 4 and all(call[1] != owner for call in calls)
    assert len({call[1] for call in calls}) == 1
    assert calls[0][3:] == (0x4003, ord("V"))
    assert calls[1][3:] == (0x4003, ord("M"))


def test_tray_fake_backend():
    icons = []
    actions = []

    class Icon:
        def __init__(self, name, image, title, menu):
            self.icon, self.title, self.menu = image, title, menu
            self.visible = False
            self.stopped = False
            icons.append(self)

        def run(self, setup):
            setup(self)

        def update_menu(self):
            pass

        def stop(self):
            self.stopped = True

    backend = SimpleNamespace(Icon=Icon, Menu=lambda *items: items,
                              MenuItem=lambda label, action: (label, action))
    tray = Tray(lambda: actions.append("mute"), lambda: actions.append("quit"), backend)
    tray.start()
    try:
        tray.update("muted")
        wait_for(lambda: icons and icons[0].title.endswith("Muted"))
        assert icons[0].menu[0][0](None) == "Unmute"
        icons[0].menu[0][1]()
        icons[0].menu[1][1]()
        assert actions == ["mute", "quit"]
    finally:
        tray.close()
    assert icons[0].stopped
    # Compare shape masks, so the states really differ by more than colour.
    masks = {icon_image(state).getchannel("A").tobytes() for state in LABELS}
    assert len(masks) == len(LABELS)


def test_tray_failure_is_nonfatal(capsys):
    def fail(*_):
        raise RuntimeError()
    backend = SimpleNamespace(Icon=fail, Menu=lambda *items: items,
                              MenuItem=lambda *items: items)
    tray = Tray(lambda: None, lambda: None, backend)
    tray.start()
    wait_for(lambda: not tray.thread.is_alive())
    tray.close()
    assert "keep running" in capsys.readouterr().out


def test_wake_test_totals_without_words(capsys):
    class Mic:
        def start(self, emit):
            self.emit = emit
        def configure(self, plan):
            self.emit(("mic_wake", plan.epoch, WakeHit(np.zeros(1280), .65, plan.epoch)))
        def close(self):
            self.closed = True

    class Checker:
        def accepts(self, hit):
            if hit.capture == 3:
                raise KeyboardInterrupt()
            return hit.capture == 1

    mic = Mic()
    run_wake_test(mic, Checker())
    assert mic.closed
    output = capsys.readouterr().out
    assert "Detections: 2; accepted: 1; rejected: 1" in output
    assert "0.65  accepted" in output and "0.65  rejected" in output

