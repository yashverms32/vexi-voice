from threading import Lock


# Playback holds this lock from before opening an output stream until it closes.
# The microphone owner only tries it after closing the input. It never takes
# Machine.audio_lock, so reconnecting cannot deadlock playback or shutdown.
OUTPUT_LOCK = Lock()


def refresh_devices() -> bool:
    if not OUTPUT_LOCK.acquire(blocking=False):
        return False
    try:
        import sounddevice as sd
        # If initialization failed on the last attempt, try it again directly.
        if sd._initialized:
            sd._terminate()
        sd._initialize()
        return True
    except Exception:
        return False
    finally:
        OUTPUT_LOCK.release()
