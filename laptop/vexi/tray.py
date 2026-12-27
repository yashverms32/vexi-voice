from queue import Empty, Queue
from threading import Event, Thread
from typing import Callable
from PIL import Image, ImageDraw

LABELS = {"idle": "Waiting", "listening": "Listening", "thinking": "Thinking",
          "speaking": "Speaking", "muted": "Muted"}


def icon_image(state: str) -> Image.Image:
    image = Image.new("RGBA", (64, 64))
    draw = ImageDraw.Draw(image)
    if state == "idle":
        draw.ellipse((10, 10, 54, 54), outline="#70C9E8", width=8)
    elif state == "listening":
        draw.rounded_rectangle((23, 7, 41, 39), radius=9, fill="#47DD91")
        draw.arc((15, 15, 49, 48), 0, 180, fill="#47DD91", width=6)
        draw.line((32, 48, 32, 58), fill="#47DD91", width=6)
    elif state == "thinking":
        draw.polygon([(11, 9), (53, 9), (35, 32), (53, 55), (11, 55), (29, 32)],
                     fill="#FFC46B")
    elif state == "speaking":
        draw.polygon([(8, 23), (21, 23), (36, 10), (36, 54), (21, 41), (8, 41)],
                     fill="#B6A1FF")
        draw.arc((22, 12, 57, 52), -60, 60, fill="#B6A1FF", width=6)
    elif state == "muted":
        draw.line((12, 12, 52, 52), fill="#F47777", width=10)
        draw.line((52, 12, 12, 52), fill="#F47777", width=10)
    return image


class Tray:
    """Windows runs the tray pump on its own thread; callbacks only post events."""
    def __init__(self, mute: Callable, quit: Callable, backend=None):
        self.mute = mute
        self.quit = quit
        self.backend = backend
        self.updates = Queue()
        self.stopping = Event()
        self.state = "idle"
        self.thread = Thread(target=self._run, name="tray")
        self.images = {state: icon_image(state) for state in LABELS}

    def start(self) -> None:
        self.thread.start()

    def update(self, state: str) -> None:
        if not self.stopping.is_set():
            self.updates.put(state)

    def _setup(self, icon) -> None:
        try:
            if self.stopping.is_set():
                return
            icon.visible = True
            while not self.stopping.is_set():
                try:
                    state = self.updates.get(timeout=0.1)
                except Empty:
                    continue
                self.state = state
                icon.icon = self.images[state]
                icon.title = "Vexi — " + LABELS[state]
                icon.update_menu()
        except Exception:
            print("Tray unavailable. Vexi will keep running.")
        finally:
            try:
                icon.stop()
            except Exception:
                pass

    def _run(self) -> None:
        icon = None
        try:
            backend = self.backend
            if backend is None:
                import pystray as backend
            menu = backend.Menu(
                backend.MenuItem(lambda _: "Unmute" if self.state == "muted" else "Mute",
                                 lambda *_: self.mute()),
                backend.MenuItem("Quit", lambda *_: self.quit()))
            icon = backend.Icon("vexi", self.images["idle"], "Vexi — Waiting", menu)
            icon.run(setup=self._setup)
            if not self.stopping.is_set():
                print("Tray unavailable. Vexi will keep running.")
        except Exception:
            print("Tray unavailable. Vexi will keep running.")
            self.stopping.set()
            # pystray 0.19.5 can start its setup thread before Windows creates
            # the message window. Release that waiter if window creation failed.
            if icon is not None and hasattr(icon, "_Icon__queue"):
                icon._Icon__queue.put(False)
        finally:
            self.stopping.set()
            worker = getattr(icon, "_setup_thread", None)
            if worker is not None:
                worker.join()

    def close(self) -> None:
        self.stopping.set()
        if self.thread.ident is not None:
            self.thread.join()

