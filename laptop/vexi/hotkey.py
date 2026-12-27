import ctypes
from ctypes import wintypes
from threading import Event, Thread


def parse_hotkey(value: str) -> tuple[int, int]:
    parts = value.upper().split("+")
    modifiers = {"ALT": 1, "CTRL": 2, "SHIFT": 4, "WIN": 8}
    flags = 0x4000  # MOD_NOREPEAT
    for part in parts[:-1]:
        if part.strip() not in modifiers:
            raise ValueError("Invalid HOTKEY modifier.")
        flags |= modifiers[part.strip()]
    key = parts[-1].strip()
    if len(key) == 1 and key in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
        return flags, ord(key)
    if key.startswith("F") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        return flags, 0x70 + int(key[1:]) - 1
    raise ValueError("HOTKEY must end in a letter, digit or F1–F24.")


class Hotkey:
    def __init__(self, value: str, trigger, mute_value: str | None = None, mute=None):
        self.shortcuts = [(parse_hotkey(value), trigger)]
        if mute_value is not None:
            self.shortcuts.append((parse_hotkey(mute_value), mute))
        if len({key for key, _ in self.shortcuts}) != len(self.shortcuts):
            raise ValueError("The talk and mute shortcuts must be different.")
        self.ready = Event()
        self.registered = False
        self.thread = Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        registered = []
        try:
            user = ctypes.windll.user32
            kernel = ctypes.windll.kernel32
            self.thread_id = kernel.GetCurrentThreadId()
            msg = wintypes.MSG()
            # RegisterHotKey only delivers our shortcuts, never other typing.
            # Registration and the message pump belong to this same thread.
            user.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            for number, ((flags, key), _) in enumerate(self.shortcuts, 1):
                if not user.RegisterHotKey(None, number, flags, key):
                    return
                registered.append(number)
            self.registered = True
            self.ready.set()
            while user.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312 and 1 <= msg.wParam <= len(self.shortcuts):
                    self.shortcuts[msg.wParam - 1][1]()
        except Exception:
            pass
        finally:
            for number in registered:
                user.UnregisterHotKey(None, number)
            self.ready.set()

    def start(self) -> None:
        self.thread.start()
        self.ready.wait()
        if not self.registered:
            self.thread.join()
            raise RuntimeError("Could not register the shortcuts. Choose a different HOTKEY or MUTE_HOTKEY.")

    def close(self) -> None:
        if self.thread.ident is not None:
            self.ready.wait()
        if self.registered and self.thread.is_alive():
            ctypes.windll.user32.PostThreadMessageW(self.thread_id, 0x0012, 0, 0)
            self.thread.join()

