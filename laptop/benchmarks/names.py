"""How often does Whisper get the server names right? Silent: no mic, no speaker.

Kokoro makes the clips, some noise is added, and each setup transcribes them all.
Run from laptop/:  .venv\\Scripts\\python benchmarks\\names.py
"""
from dataclasses import replace
from pathlib import Path
from time import perf_counter
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vexi.settings import Settings
from vexi.speaking import Speaker
from vexi.stt import Transcriber

VOICES = ("am_adam", "am_michael", "am_eric", "af_bella", "bm_george", "am_puck")
# Put your own names here and in HINT_WORDS. The last sentence is a control:
# hints must not turn "in the" into a name.
SENTENCES = {
    "Can you check Orion's status?": "orion",
    "Mark the Orion backup one done.": "orion",
    "How's Orion doing?": "orion",
    "Can you check Atlas's status?": "atlas",
    "What's in the news in the morning?": "in the news",
}


def make_clips(settings: Settings) -> list[tuple[str, np.ndarray]]:
    speaker = Speaker(settings)
    noise = np.random.default_rng(1)
    clips = []
    for voice in VOICES:
        speaker.settings = replace(settings, voice=voice)
        for text, expected in SENTENCES.items():
            samples, rate = speaker.synthesize(text)
            times = np.arange(0, len(samples), rate / 16000)
            audio = np.interp(times, np.arange(len(samples)), samples) * 0.3
            clips.append((expected, (audio + noise.normal(0, 0.012, len(audio))).astype(np.float32)))
    return clips


def main() -> None:
    settings = Settings.load(require_service=False)
    clips = make_clips(settings)
    transcriber = Transcriber(settings)
    setups = {"no hints": None, "the name Vexi": "Vexi. ",
              "Vexi + HINT_WORDS": transcriber.prompt}
    for name, prompt in setups.items():
        for beam in (1, 5):
            start = perf_counter()
            right = 0
            for expected, audio in clips:
                segments, _ = transcriber.model.transcribe(
                    audio, language="en", beam_size=beam, initial_prompt=prompt,
                    condition_on_previous_text=False)
                right += expected in " ".join(part.text for part in segments).lower()
            each = (perf_counter() - start) / len(clips)
            print(f"{name}, beam {beam}: {right}/{len(clips)}, {each:.2f} s per clip", flush=True)


if __name__ == "__main__":
    main()
