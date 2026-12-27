import subprocess
import sys
from pathlib import Path
import numpy as np
import pytest
from vexi.settings import Settings
from vexi.speaking import Speaker
from vexi.stt import Transcriber
from vexi.wake import WakeDetector
from vexi.microphone import CHUNK


@pytest.mark.models
def test_round_trip():
    settings = Settings("", "")
    try:
        speaker = Speaker(settings)
        stt = Transcriber(settings)
    except (RuntimeError, OSError) as error:
        pytest.skip(str(error))
    samples, rate = speaker.synthesize("Atlas is ready.")
    positions = np.arange(0, len(samples), rate / 16000)
    audio = np.interp(positions, np.arange(len(samples)), samples)
    text = stt.transcribe((audio.clip(-1, 1) * 32767).astype(np.int16))
    assert "ready" in text.lower()


@pytest.mark.models
@pytest.mark.parametrize("model", ["hey_jarvis_v0.1.onnx", "hey_jarvis_livekit.onnx"])
def test_wake_synthetic_audio(model):
    settings = Settings("", "", wake_model=Path("models/wake") / model)
    try:
        speaker = Speaker(settings)
        detector = WakeDetector(settings)
    except (RuntimeError, OSError) as error:
        pytest.skip(str(error))

    def score(text):
        samples, rate = speaker.synthesize(text)
        audio = np.interp(np.arange(0, len(samples), rate / 16000),
                          np.arange(len(samples)), samples)
        audio = (audio.clip(-1, 1) * 32767).astype(np.int16)
        audio = np.pad(audio, (16000, 16000))
        audio = np.pad(audio, (0, -len(audio) % CHUNK))
        detector.reset()
        return max(detector.score(frame) for frame in audio.reshape(-1, CHUNK))

    assert score("Hey Jarvis") >= settings.wake_threshold
    assert score("The weather is pleasant today.") < settings.wake_threshold


@pytest.mark.models
@pytest.mark.parametrize("model", ["hey_jarvis_v0.1.onnx", "hey_jarvis_livekit.onnx"])
def test_waiting_uses_little_cpu(model):
    # Its own process, because other models' threads would be counted here too.
    code = ("import time, numpy as np; from pathlib import Path\n"
            "from vexi.settings import Settings; from vexi.wake import WakeDetector\n"
            f"d = WakeDetector(Settings('', '', wake_model=Path('models/wake/{model}')))\n"
            "c = time.process_time()\n"
            "for _ in range(12): d.score(np.zeros(1280, np.int16)); time.sleep(.08)\n"
            "print(time.process_time() - c)")
    root = Path(__file__).resolve().parents[1]
    if not (root / "models/wake" / model).is_file():
        pytest.skip("Wake model not installed.")
    result = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True,
                            text=True, timeout=60, check=True)
    # About one second of waiting. A thread per core would use ten seconds or more.
    assert float(result.stdout) < .5
