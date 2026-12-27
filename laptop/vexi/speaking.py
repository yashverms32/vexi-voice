import re
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock
from typing import Callable
import numpy as np
from .settings import ROOT, Settings
from .audio_devices import OUTPUT_LOCK

ABBREVIATION = re.compile(r"(?:\b(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|a\.m|p\.m)|\b[A-Z])\.$", re.I)


def sentences(text: str) -> list[str]:
    parts = []
    start = 0
    for match in re.finditer(r"([.!?]+[\"'”’)]*)(?=\s|$)", text):
        end = match.end()
        if ABBREVIATION.search(text[start:end]) and end < len(text):
            continue
        part = text[start:end].strip()
        if part:
            parts.append(part)
        start = end
    if text[start:].strip():
        parts.append(text[start:].strip())
    return parts


class Speaker:
    def __init__(self, settings: Settings):
        from kokoro_onnx import Kokoro
        from phonemizer.backend import EspeakBackend
        self.settings = settings
        files = [ROOT / "models" / name for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin")]
        for file in files:
            if not file.is_file():
                raise RuntimeError(f"Missing model file: {file}")
        self.model = Kokoro(*(str(file) for file in files))
        # Without this, the library copies itself to a new temp folder for every sentence.
        self.speller = EspeakBackend("en-us", preserve_punctuation=True, with_stress=True)
        self.lock = Lock()
        self.synthesize("Ready.")

    def synthesize(self, text: str) -> tuple[np.ndarray, int]:
        with self.lock:
            sounds = "".join(self.speller.phonemize([text.strip()]))
            sounds = "".join(sound for sound in sounds if sound in self.model.tokenizer.vocab).strip()
            return self.model.create(sounds, self.settings.voice, speed=self.settings.speed, is_phonemes=True)

    def tone(self, start: bool, stop: Event) -> None:
        import sounddevice as sd
        rate = 24000
        t = np.arange(int(rate * 0.12)) / rate
        wave = (0.12 * np.sin(2 * np.pi * (660 if start else 330) * t)
                * np.sin(np.pi * t / t[-1]) ** 2).astype(np.float32)
        with OUTPUT_LOCK:
            if not stop.is_set():
                with sd.OutputStream(samplerate=rate, channels=1, device=self.settings.output_device) as stream:
                    if not stop.is_set():
                        stream.write(wave)

    def speak(self, text: str, stop: Event, first_sound: Callable[[], None]) -> bool:
        import sounddevice as sd
        parts = sentences(text)
        if not parts:
            return True
        # One synthesis worker prepares the next sentence during playback.
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            future = pool.submit(self.synthesize, parts[0])
            with OUTPUT_LOCK:
                if stop.is_set():
                    return False
                with sd.OutputStream(samplerate=24000, channels=1, dtype="float32",
                                     device=self.settings.output_device, latency="low") as stream:
                    for index in range(len(parts)):
                        while not future.done():
                            if stop.wait(0.02):
                                stream.abort()
                                return False
                        if stop.is_set():
                            stream.abort()
                            return False
                        samples, rate = future.result()
                        if index + 1 < len(parts):
                            future = pool.submit(self.synthesize, parts[index + 1])
                        if index == 0:
                            first_sound()
                        samples = samples.copy()
                        fade = min(120, len(samples) // 2)
                        if fade:
                            samples[:fade] *= np.linspace(0, 1, fade)
                            samples[-fade:] *= np.linspace(1, 0, fade)
                        for offset in range(0, len(samples), 480):
                            if stop.is_set():
                                stream.abort()
                                return False
                            stream.write(samples[offset:offset + 480])
            return not stop.is_set()
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

