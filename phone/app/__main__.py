import logging
import sys
import uvicorn

from .settings import Settings
from .server import create_app, MAX_JSON


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    for name in ("httpx", "httpcore", "faster_whisper", "kokoro_onnx", "phonemizer"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    try:
        settings = Settings.load()
    except (ValueError, OSError) as error:
        print(str(error) if isinstance(error, ValueError) else "Cannot read settings", file=sys.stderr)
        return 1
    # Startup and request tracebacks can include private model or request data.
    logging.getLogger("uvicorn.error").setLevel(logging.CRITICAL)
    try:
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                    access_log=False, log_config=None, ws_max_size=MAX_JSON,
                    ws_max_queue=8, ws_ping_interval=20, ws_ping_timeout=20,
                    proxy_headers=False)
    except SystemExit as error:
        if error.code:
            print("Could not start. If the models loaded, "
                  f"port {settings.port} is probably already in use.", file=sys.stderr)
        raise


if __name__ == "__main__":
    sys.exit(main())
