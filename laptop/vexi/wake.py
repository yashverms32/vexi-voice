from dataclasses import dataclass, field
from difflib import SequenceMatcher
from time import time
import re
import numpy as np
from .settings import ROOT, Settings


@dataclass(frozen=True)
class WakeHit:
    audio: np.ndarray
    score: float
    # A unique capture identifier lets the microphone retain audio after detection.
    capture: int
    detected_at: float = field(default_factory=time)


def is_livekit(path) -> bool:
    """LiveKit models take raw audio as "chunk"; openWakeWord ones take features."""
    from onnxruntime import InferenceSession
    try:
        session = InferenceSession(str(path), providers=["CPUExecutionProvider"])
    except Exception:
        raise RuntimeError(f"Not a valid wake model file: {path}") from None
    return "chunk" in {item.name for item in session.get_inputs()}


class WakeDetector:
    """Runs either kind of wake model, chosen by looking inside the file."""
    def __init__(self, settings: Settings):
        path = ROOT / settings.wake_model
        if not path.is_file():
            raise RuntimeError(f"Missing wake model file: {path}")
        if is_livekit(path):
            from livekit.wakeword import WakeWordModel
            from onnxruntime import SessionOptions
            # By default onnxruntime keeps a thread busy on every core between
            # the 80 ms steps. That starved Whisper and the voice of the CPU.
            options = SessionOptions()
            options.intra_op_num_threads = 1
            options.inter_op_num_threads = 1
            self.model = WakeWordModel(models=[path], sess_options=options)
        else:
            self.model = self._openwakeword(path)
        self.score(np.zeros(1280, dtype=np.int16))
        self.reset()

    @staticmethod
    def _openwakeword(path):
        from openwakeword.model import Model
        features = ROOT / "models" / "wake"
        mel = features / "melspectrogram.onnx"
        embedding = features / "embedding_model.onnx"
        for file in (mel, embedding):
            if not file.is_file():
                raise RuntimeError(f"Missing wake model file: {file}")
        return Model(wakeword_models=[str(path)], inference_framework="onnx",
                     melspec_model_path=str(mel), embedding_model_path=str(embedding))

    def score(self, audio: np.ndarray) -> float:
        return float(max(self.model.predict(audio).values()))

    def reset(self) -> None:
        self.model.reset()


def words(text: str) -> list[re.Match]:
    return list(re.finditer(r"[\w']+", text))


def phrase_match(text: str, phrase: str, beginning: bool = False) -> int | None:
    """Return the end of a similar word window, allowing one missing/extra word."""
    tokens = words(text)
    expected = [word.group().lower() for word in words(phrase)]
    if not expected:
        return None
    target = " ".join(expected)
    best_score = 0.0
    best_end = None
    # The wake ring can include unrelated speech before the phrase. Search the
    # first 15 starting positions, keeping the earliest window on equal scores.
    for start in range(min(len(tokens), 15) if beginning else len(tokens)):
        for size in range(max(1, len(expected) - 1), len(expected) + 2):
            window = tokens[start:start + size]
            if len(window) != size:
                continue
            candidate = " ".join(word.group().lower() for word in window)
            score = SequenceMatcher(None, target, candidate).ratio()
            # Favor the expected number of words, so the question's first word survives.
            score -= 0.06 * abs(size - len(expected))
            if score > best_score:
                best_score, best_end = score, window[-1].end()
    return best_end if best_score >= (0.68 if beginning else 0.60) else None


def remove_phrase(text: str, phrase: str) -> tuple[str, bool]:
    end = phrase_match(text, phrase, beginning=True)
    if end is None:
        return text.strip(), False
    return text[end:].lstrip(" ,.!?:;-\u2013\u2014"), True


class WakeCheck:
    def __init__(self, transcriber, phrase: str):
        self.transcriber = transcriber
        self.phrase = phrase

    def accepts(self, hit: WakeHit) -> bool:
        if hit.score >= 0.8:
            return True
        # Hinting the recognizer would bias the independent check toward the phrase.
        text = self.transcriber.transcribe(hit.audio, hinted=False)
        return phrase_match(text, self.phrase) is not None

