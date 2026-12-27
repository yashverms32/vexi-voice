import argparse
from dataclasses import replace
from threading import Event
import sys
from .settings import Settings
from .client import Client
from .hotkey import Hotkey
from .recording import Silero, BLOCK
from .stt import Transcriber
from .speaking import Speaker
from .machine import Machine
from .microphone import Microphone, SoundSource
from .wake import WakeDetector, WakeCheck
from .wake_test import run_wake_test
from .tray import Tray
from .audio_devices import refresh_devices


def check(settings: Settings) -> int:
    import sounddevice as sd
    failed = False
    def test(name, work):
        nonlocal failed
        try:
            work()
            print(f"{name}: OK")
        except Exception:
            failed = True
            print(f"{name}: failed")
    print("Settings: OK")
    def model(name, load):
        nonlocal failed
        try:
            load()
            print(f"{name}: OK")
        except RuntimeError as error:
            failed = True
            print(f"{name}: {error}")
        except Exception:
            failed = True
            print(f"{name}: failed")
    model("Whisper", lambda: Transcriber(settings))
    model("Kokoro", lambda: Speaker(settings))
    model("Wake detector", lambda: WakeDetector(settings))
    def health():
        client = Client(settings)
        try:
            if not client.health():
                raise RuntimeError()
        finally:
            client.close()
    test("Service health", health)
    def mic():
        with sd.InputStream(samplerate=16000, channels=1, dtype="int16",
                            device=settings.input_device) as stream:
            stream.read(512)
    def output():
        import numpy as np
        with sd.OutputStream(samplerate=24000, channels=1,
                             device=settings.output_device) as stream:
            stream.write(np.zeros(2400, dtype=np.float32))
    test("Microphone", mic)
    test("Speaker", output)
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--voices", action="store_true")
    group.add_argument("--say")
    group.add_argument("--devices", action="store_true")
    group.add_argument("--check", action="store_true")
    group.add_argument("--wake-test", action="store_true")
    args = parser.parse_args()
    machine = hotkey = tray = client = None
    try:
        if args.devices:
            import sounddevice as sd
            print(sd.query_devices())
            return 0
        settings = Settings.load(require_service=not (args.voices or args.say is not None
                                                      or args.wake_test))
        if args.check:
            return check(settings)
        if args.wake_test:
            detector = WakeDetector(settings)
            checker = WakeCheck(Transcriber(settings), settings.wake_phrase)
            microphone = Microphone(lambda: SoundSource(settings.input_device), None,
                                    detector, settings.wake_threshold, settings.wake_cooldown,
                                    refresh=refresh_devices)
            run_wake_test(microphone, checker)
            return 0
        speaker = Speaker(settings)
        if args.say is not None:
            speaker.speak(args.say, Event(), lambda: None)
            return 0
        if args.voices:
            for voice in ("af_heart", "af_bella", "af_nicole", "am_adam", "am_michael", "bf_emma"):
                print(voice)
                speaker.settings = replace(settings, voice=voice)
                speaker.speak("Hello, I'm Vexi. How can I help?", Event(), lambda: None)
            return 0
        import numpy as np
        vad = Silero()
        vad(np.zeros(BLOCK, dtype=np.int16))
        detector = WakeDetector(settings) if settings.wake else None
        transcriber = Transcriber(settings)
        microphone = Microphone(lambda: SoundSource(settings.input_device), vad, detector,
                                settings.wake_threshold, settings.wake_cooldown,
                                refresh=refresh_devices)
        client = Client(settings)
        machine = Machine(microphone, transcriber, client, speaker, settings.show_text,
                          wake=settings.wake, wake_check=WakeCheck(transcriber, settings.wake_phrase),
                          phrase=settings.wake_phrase, follow_up=settings.follow_up_seconds,
                          interrupt=settings.interrupt)
        hotkey = Hotkey(settings.hotkey, machine.trigger, settings.mute_hotkey, machine.toggle_mute)
        hotkey.start()
        tray = Tray(machine.toggle_mute, machine.quit)
        machine.observe = tray.update
        tray.start()
        machine.start()
        wake_text = f' or say "{settings.wake_phrase}"' if settings.wake else ""
        print(f"Ready. Press {settings.hotkey}{wake_text} to speak. {settings.mute_hotkey} toggles mute.")
        machine.run()
    except KeyboardInterrupt:
        return 0
    except (ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        print("Vexi could not start or access an audio device.", file=sys.stderr)
        return 1
    finally:
        if hotkey:
            hotkey.close()
        if machine:
            machine.close()
        if tray:
            tray.close()
        if client and (machine is None or not machine.network_busy):
            client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

