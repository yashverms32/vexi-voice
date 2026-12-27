"""How fast are hearing and speaking on this machine? Silent, and needs no network.

Kokoro says each test question, Whisper transcribes it, then Kokoro makes the answer.
The app plays an answer sentence by sentence, so only the first sentence delays it.
"""
import os
from statistics import median
from time import perf_counter

import numpy as np
import onnxruntime as ort
from faster_whisper import WhisperModel
from kokoro_onnx import Kokoro
from phonemizer.backend import EspeakBackend

ort.disable_telemetry_events()

MODELS = "/models"
QUESTIONS = [
    "Can you check Orion's status?",
    "Send a message to Garden saying the phone trial is running on Orion.",
]
SHORT_ANSWER = "Orion is up and nothing needs attention."
LONG_ANSWER = "The last backup finished successfully about eleven hours ago, and the backup drive is only one percent full."
HINTS = "Vexi, Orion. Check Orion's status and Orion's backups. Garden."
RUNS = 3


def timed(action):
    """Runs an action a few times. Returns the middle time and the last result."""
    times = []
    for _ in range(RUNS):
        start = perf_counter()
        result = action()
        times.append(perf_counter() - start)
    return median(times), result


def load_voice(name: str, threads: int):
    """Returns a function that turns text into (samples, sample rate)."""
    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    session = ort.InferenceSession(f"{MODELS}/{name}", options, providers=["CPUExecutionProvider"])
    voice = Kokoro.from_session(session, f"{MODELS}/voices-v1.0.bin")
    # Without this, the library copies itself to a new temp folder for every sentence.
    speller = EspeakBackend("en-us", preserve_punctuation=True, with_stress=True)

    def speak(text: str):
        sounds = "".join(speller.phonemize([text.strip()]))
        sounds = "".join(sound for sound in sounds if sound in voice.tokenizer.vocab).strip()
        return voice.create(sounds, "af_heart", is_phonemes=True)

    speak("Ready.")
    return speak


def for_whisper(sound: np.ndarray, rate: int) -> np.ndarray:
    return np.interp(np.arange(0, len(sound), rate / 16000), np.arange(len(sound)), sound).astype(np.float32)


def main() -> None:
    cores = len(os.sched_getaffinity(0))
    counts = sorted({min(2, cores), min(4, cores)})
    print(f"Processor threads available: {cores}. Middle of {RUNS} runs each.")

    speak = load_voice("kokoro-v1.0.onnx", counts[-1])
    clips = [for_whisper(*speak(text)) for text in QUESTIONS]
    del speak

    hearing = {}
    for threads in counts:
        ears = WhisperModel(f"{MODELS}/whisper", device="cpu", compute_type="int8", cpu_threads=threads)
        print(f"\nHearing, {threads} threads")
        for clip in clips:
            def listen():
                parts, _ = ears.transcribe(clip, language="en", beam_size=5, initial_prompt=HINTS,
                                           condition_on_previous_text=False)
                return " ".join(part.text.strip() for part in parts)
            listen()
            seconds, words = timed(listen)
            hearing.setdefault(threads, seconds)
            print(f"  {len(clip) / 16000:.1f} s question: {seconds:.2f} s   {words}")
        del ears

    for name, label in (("kokoro-v1.0.onnx", "full"), ("kokoro-v1.0.int8.onnx", "small")):
        for threads in counts:
            speak = load_voice(name, threads)
            print(f"\nVoice, {label} model, {threads} threads")
            for text in (SHORT_ANSWER, LONG_ANSWER):
                seconds, (sound, rate) = timed(lambda: speak(text))
                print(f"  {len(sound) / rate:.1f} s of speech: {seconds:.2f} s")
                if text == SHORT_ANSWER:
                    total = hearing[threads] + seconds
            print(f"  Hearing + short answer: {total:.2f} s ({'pass' if total < 3 else 'over 3 s'})")
            del speak


if __name__ == "__main__":
    main()
