import io
import logging
import re
import wave
import numpy as np

from .recording import EndOfSpeech, Silero

ABBREVIATION = re.compile(r"(?:\b(?:mr|mrs|ms|dr|prof|sr|jr|st|vs|etc|e\.g|i\.e|a\.m|p\.m)|\b[A-Z])\.$", re.I)


def sentences(text):
    parts = []
    start = 0
    for match in re.finditer(r"""([.!?]+["'”’)]*)(?=\s|$)""", text):
        end = match.end()
        if ABBREVIATION.search(text[start:end]) and end < len(text):
            continue
        if part := text[start:end].strip():
            parts.append(part)
        start = end
    if part := text[start:].strip():
        parts.append(part)
    if parts and len(parts[0]) > 60:
        first = parts[0]
        for match in re.finditer(r"[,;:] ", first):
            if match.start() >= 20 and len(first) - match.end() >= 20:
                parts[:1] = [first[:match.end() - 1], first[match.end():]]
                break
    return parts


def session(path, threads):
    import onnxruntime as ort
    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    options.add_session_config_entry("session.inter_op.allow_spinning", "0")
    options.log_severity_level = 4
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


class Hearing:
    def __init__(self, settings):
        from faster_whisper import WhisperModel
        from faster_whisper.utils import get_assets_path
        from pathlib import Path
        logging.getLogger("faster_whisper").setLevel(logging.CRITICAL)
        for name in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
            if not (settings.whisper / name).is_file():
                raise ValueError("WHISPER_DIR is missing model files")
        self.vad = session(Path(get_assets_path()) / "silero_vad_v6.onnx", 1)
        self.model = WhisperModel(str(settings.whisper), device="cpu", compute_type="int8",
                                  cpu_threads=settings.threads, local_files_only=True)
        self.prompt = ("Vexi. " + settings.hints).strip()
        self.transcribe(np.zeros(16000, dtype=np.int16))

    def recording(self, wait):
        return EndOfSpeech(Silero(self.vad), wait)

    def transcribe(self, audio):
        if not len(audio):
            return ""
        segments, _ = self.model.transcribe(
            audio.astype(np.float32) / 32768, language="en", beam_size=5,
            initial_prompt=self.prompt, condition_on_previous_text=False,
            no_speech_threshold=0.6, log_prob_threshold=-1.0)
        return " ".join(s.text.strip() for s in segments
                        if s.no_speech_prob < 0.6 and s.avg_logprob > -1.0).strip()


class Speaking:
    def __init__(self, settings):
        from kokoro_onnx import Kokoro
        from phonemizer.backend import EspeakBackend
        logging.getLogger("kokoro_onnx").setLevel(logging.CRITICAL)
        logging.getLogger("phonemizer").setLevel(logging.CRITICAL)
        files = [settings.models / name for name in ("kokoro-v1.0.onnx", "voices-v1.0.bin")]
        if not all(file.is_file() for file in files):
            raise ValueError("MODELS_DIR is missing model files")
        self.model = Kokoro.from_session(session(files[0], settings.threads), str(files[1]))
        if settings.voice not in self.model.get_voices():
            raise ValueError("VOICE is invalid")
        self.settings = settings
        self.speller = EspeakBackend("en-us", preserve_punctuation=True, with_stress=True)
        self.synthesize("Ready.")

    def synthesize(self, text):
        sounds = "".join(self.speller.phonemize([text.strip()]))
        sounds = "".join(sound for sound in sounds if sound in self.model.tokenizer.vocab).strip()
        samples, rate = self.model.create(sounds, self.settings.voice, speed=self.settings.speed,
                                          is_phonemes=True)
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes((np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes())
        return output.getvalue()
