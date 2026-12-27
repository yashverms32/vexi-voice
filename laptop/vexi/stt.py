import numpy as np
from .settings import ROOT, Settings


class Transcriber:
    def __init__(self, settings: Settings):
        from faster_whisper import WhisperModel
        root = ROOT / "models" / "whisper"
        cache = root / f"models--Systran--faster-whisper-{settings.model}"
        reference = cache / "refs" / "main"
        if not reference.is_file():
            raise RuntimeError(f"Missing Whisper cache reference: {reference}")
        snapshot = cache / "snapshots" / reference.read_text().strip()
        for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
            file = snapshot / name
            if not file.is_file():
                raise RuntimeError(f"Missing model file: {file}")
        try:
            self.model = WhisperModel(settings.model, device="cpu", compute_type="int8",
                                      download_root=str(root), local_files_only=True)
        except Exception:
            raise RuntimeError(f"Cannot load faster-whisper {settings.model} model files in {root}.") from None
        self.prompt = ("Vexi. " + settings.hints).strip()
        self.transcribe(np.zeros(16000, dtype=np.int16))

    def transcribe(self, audio: np.ndarray, *, hinted: bool = True) -> str:
        if not len(audio):
            return ""
        segments, _ = self.model.transcribe(
            audio.astype(np.float32) / 32768, language="en", beam_size=5,
            initial_prompt=self.prompt if hinted else None, condition_on_previous_text=False,
            no_speech_threshold=0.6, log_prob_threshold=-1.0)
        return " ".join(s.text.strip() for s in segments
                        if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0).strip()

