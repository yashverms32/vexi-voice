from datetime import datetime
from queue import Empty, Queue
from time import monotonic
from .microphone import Plan


def run_wake_test(microphone, checker) -> None:
    events = Queue()
    accepted = rejected = 0
    epoch = 1
    microphone.start(events.put)
    microphone.configure(Plan(epoch, "wake", monotonic()))
    print("Wake test running. Ctrl+C prints totals.")
    try:
        while True:
            try:
                kind, number, hit = events.get(timeout=0.1)
            except Empty:
                continue
            if kind != "mic_wake" or number != epoch:
                continue
            # Re-arm the detector while the independent check runs.
            epoch += 1
            microphone.configure(Plan(epoch, "wake", monotonic()))
            try:
                passed = checker.accepts(hit)
            except Exception:
                passed = False
            accepted += int(passed)
            rejected += int(not passed)
            stamp = datetime.fromtimestamp(hit.detected_at).strftime("%H:%M:%S")
            print(f"{stamp}  {hit.score:.2f}  {'accepted' if passed else 'rejected'}")
    except KeyboardInterrupt:
        pass
    finally:
        microphone.close()
        print(f"Detections: {accepted + rejected}; accepted: {accepted}; rejected: {rejected}")

