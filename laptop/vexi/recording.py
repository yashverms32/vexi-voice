from collections import deque
import numpy as np

RATE = 16000
BLOCK = 512


class Silero:
    def __init__(self):
        from faster_whisper.vad import get_vad_model
        self.session = get_vad_model().session
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), dtype=np.float32)
        self.c = self.h.copy()
        self.context = np.zeros(64, dtype=np.float32)

    def __call__(self, block: np.ndarray) -> float:
        # Carry Silero's recurrent state and 64-sample context across blocks.
        audio = block.astype(np.float32) / 32768
        inputs = np.concatenate((self.context, audio))[None, :]
        output, self.h, self.c = self.session.run(
            None, {"input": inputs, "h": self.h, "c": self.c})
        self.context = audio[-64:]
        return float(output.reshape(-1)[0])


class EndOfSpeech:
    def __init__(self, vad, wait_seconds: float = 5):
        self.vad = vad
        self.before = deque(maxlen=13)
        self.audio = []
        self.total = 0
        self.quiet = 0
        self.heard = False
        self.wait_samples = wait_seconds * RATE

    def feed(self, block: np.ndarray, suppress: bool = False) -> bool:
        # Keep the words captured during the cue, but don't let the cue count as speech.
        probability = self.vad(np.zeros_like(block) if suppress else block)
        if suppress:
            probability = 0
        self.total += len(block)
        if not self.heard:
            self.before.append(block)
            if probability >= 0.5:
                self.heard = True
                self.audio.extend(self.before)
                self.before.clear()
        else:
            self.audio.append(block)
            if not suppress:
                self.quiet = 0 if probability >= 0.35 else self.quiet + len(block)
        return (self.total >= 30 * RATE or
                (self.heard and self.quiet >= RATE) or
                (not self.heard and self.total >= self.wait_samples))

    def result(self) -> np.ndarray:
        return np.concatenate(self.audio) if self.heard else np.empty(0, dtype=np.int16)



