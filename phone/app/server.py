import asyncio
import json
import logging
import re
import struct
import time
from contextlib import asynccontextmanager

import numpy as np
from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocketDisconnect

from .auth import Access, allowed_host, single_header
from .client import Client, ServiceError
from .models import Hearing, Speaking, sentences
from .settings import ROOT

MAX_JSON = 16384
FRAME = 4 + 512 * 2
MAX_WAV = 4 * 1024 * 1024
WAITS = {"direct": 5, "followup": 6, "confirmation": 5}
UNCERTAIN = "I lost the connection, so I don't know if that went through. Check before trying again."
STOP_WORDS = {"stop", "never mind", "nevermind", "forget it", "cancel", "go away"}
log = logging.getLogger("phone")


def conversation_id(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value))


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def message(raw):
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > MAX_JSON:
        raise ValueError()
    data = json.loads(raw, object_pairs_hook=unique_pairs)
    if not isinstance(data, dict):
        raise ValueError()
    kind = data.get("type")
    if kind == "hello":
        if set(data) == {"type"} or (set(data) == {"type", "conversation"}
                                     and conversation_id(data["conversation"])):
            return data
        raise ValueError()
    if type(data.get("turn")) is not int or not 0 < data["turn"] <= 0xffffffff:
        raise ValueError()
    keys = {"type", "turn"}
    if kind in ("stop", "cancel") and set(data) == keys:
        return data
    if kind == "listen" and set(data) == keys | {"kind"} and data["kind"] in tuple(WAITS):
        return data
    if kind == "text" and set(data) == keys | {"text"}:
        value = data["text"]
        if isinstance(value, str) and value.strip() and len(value.encode("utf-16-le")) <= 4000:
            return data
    raise ValueError()


class Socket:
    def __init__(self, ws, app, expiry):
        self.ws = ws
        self.app = app
        self.expiry = expiry
        self.turn = 0
        self.active = False
        self.closed = False
        self.conversation = None
        self.last = time.monotonic()
        self.pending = False
        self.recording = None
        self.deadline = None
        self.kind = None
        self.network = asyncio.Lock()
        self.jobs = set()
        self.confirming = None

    def current(self, turn):
        return self.active and self.turn == turn and not self.closed and time.time() < self.expiry

    def job(self, coro):
        task = asyncio.create_task(coro)
        self.jobs.add(task)
        self.app.jobs.add(task)
        task.add_done_callback(self.jobs.discard)
        task.add_done_callback(self.app.jobs.discard)

    async def send(self, event_type, turn, **data):
        if self.current(turn):
            try:
                payload = json.dumps({"type": event_type, "turn": turn, **data}, ensure_ascii=False)
                if len(payload.encode("utf-8")) > MAX_JSON:
                    raise ValueError()
                await self.ws.send_text(payload)
            except (WebSocketDisconnect, OSError, RuntimeError):
                self.closed = True

    async def forget(self, conversation):
        if conversation:
            try:
                await asyncio.to_thread(self.app.client.forget, conversation)
            except Exception:
                log.info("forget failed")

    def abandon(self):
        self.active = False
        self.recording = None
        self.deadline = None
        if self.pending:
            conversation = self.conversation
            self.pending = False
            self.conversation = None

            async def cleanup():
                async with self.network:
                    await self.forget(conversation)
            self.job(cleanup())
        if self.network.locked():
            self.conversation = None

    async def idle(self, turn, reason):
        await self.send("idle", turn, reason=reason, conversation=self.conversation)
        if self.current(turn):
            self.active = False
            self.last = time.monotonic()

    async def failure(self, turn, uncertain=False):
        await self.send("error", turn, message=UNCERTAIN if uncertain else "Vexi could not finish that turn.",
                        uncertain=uncertain)
        if self.current(turn):
            self.abandon()

    async def answer(self, turn, text, kind):
        start = time.monotonic()
        confirmation = False
        outcome = "cancelled"
        try:
            if not self.current(turn):
                return
            if not text:
                if self.pending:
                    async with self.network:
                        if not self.current(turn):
                            return
                        conversation = self.conversation
                        self.pending = False
                        self.conversation = None
                        await self.forget(conversation)
                await self.idle(turn, "silence")
                outcome = "silence"
                return
            await self.send("heard", turn, text=text)
            async with self.network:
                if not self.current(turn):
                    return
                confirmation = self.pending and kind in ("confirmation", "text")
                if self.pending and not confirmation:
                    previous = self.conversation
                    self.pending = False
                    self.conversation = None
                    await self.forget(previous)
                if not self.current(turn):
                    return
                normalized = " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())
                if normalized in STOP_WORDS and not confirmation:
                    await self.idle(turn, "dismissed")
                    outcome = "dismissed"
                    return
                previous = self.conversation
                self.pending = False
                self.confirming = turn if confirmation else None
                try:
                    reply = await asyncio.to_thread(self.app.client.ask, text, previous,
                                                    "wake" if kind == "followup" else "direct")
                except Exception as error:
                    await self.forget(previous)
                    uncertain = confirmation and not (isinstance(error, ServiceError) and error.definite_refusal)
                    outcome = "uncertain" if uncertain else "error"
                    if self.current(turn):
                        self.conversation = None
                        await self.failure(turn, uncertain)
                    elif confirmation and not self.closed:
                        await self.ws.send_json({"type": "notice",
                                                 "message": UNCERTAIN if uncertain else "The confirmation was refused.",
                                                 "uncertain": uncertain})
                    return
                finally:
                    self.confirming = None
                if not self.current(turn):
                    if reply.needs_yes:
                        await self.forget(reply.conversation)
                        if confirmation and not self.closed:
                            await self.ws.send_json({"type": "notice",
                                                     "message": "The new confirmation was dropped.",
                                                     "uncertain": False})
                    elif confirmation and not self.closed:
                        await self.ws.send_json({"type": "notice", "message": reply.reply, "uncertain": False})
                    return
                self.conversation = reply.conversation
                self.pending = reply.needs_yes
                self.last = time.monotonic()
            if reply.ignored:
                if self.pending:
                    self.abandon()
                    return
                await self.idle(turn, "ignored")
                outcome = "ignored"
                return
            await self.send("reply", turn, text=reply.reply, needsYes=reply.needs_yes,
                            conversation=reply.conversation)
            chunks = sentences(reply.reply)
            for index, chunk in enumerate(chunks):
                async with self.app.speak_lock:
                    if not self.current(turn):
                        return
                    wav = await asyncio.to_thread(self.app.speaking.synthesize, chunk)
                if not self.current(turn):
                    return
                if not 44 <= len(wav) <= MAX_WAV:
                    raise ValueError()
                await self.ws.send_bytes(struct.pack(">IIB", turn, index, index == len(chunks) - 1) + wav)
            await self.send("done", turn)
            if self.current(turn):
                self.active = False
                outcome = "needs_yes" if reply.needs_yes else "ok"
        except Exception:
            outcome = "error"
            await self.failure(turn, confirmation)
        finally:
            log.info("turn %s %.2fs", outcome, time.monotonic() - start)

    async def transcribe(self, turn, recording, kind):
        try:
            async with self.app.hear_lock:
                if not self.current(turn):
                    return
                text = await asyncio.to_thread(self.app.hearing.transcribe, recording.result())
            await self.answer(turn, text, kind)
        except Exception:
            await self.failure(turn)

    async def finish(self):
        recording = self.recording
        self.recording = None
        self.deadline = None
        await self.send("thinking", self.turn)
        self.job(self.transcribe(self.turn, recording, self.kind))

    async def receive(self, event):
        raw = event.get("bytes")
        if raw is not None:
            if len(raw) != FRAME:
                raise ValueError()
            turn = struct.unpack_from(">I", raw)[0]
            if not turn or turn > self.turn:
                raise ValueError()
            if turn == self.turn and self.recording is not None:
                recording = self.recording
                async with self.app.hear_lock:
                    if not self.current(turn):
                        return
                    done = await asyncio.to_thread(recording.feed, np.frombuffer(raw[4:], dtype="<i2"))
                if done and self.current(turn):
                    await self.finish()
            return
        data = message(event["text"])
        kind = data["type"]
        if kind == "hello":
            raise ValueError()
        turn = data["turn"]
        if turn < self.turn:
            return
        if kind in ("cancel", "stop"):
            if turn != self.turn:
                raise ValueError()
            if kind == "cancel":
                uncertain = self.confirming == turn
                self.abandon()
                await self.ws.send_json({"type": "idle", "turn": turn, "reason": "cancelled",
                                         "conversation": self.conversation, "uncertain": uncertain})
            elif self.recording is not None:
                await self.finish()
            return
        if turn == self.turn:
            return
        if self.active:
            # A new request can replace a confirmation recording with typed yes/no.
            if not (self.pending and kind == "text"):
                self.abandon()
        if time.monotonic() - self.last >= 900:
            self.abandon()
            self.conversation = None
        self.turn = turn
        self.active = True
        self.recording = None
        self.deadline = None
        if kind == "listen":
            self.kind = data["kind"]
            if self.kind == "confirmation" and not self.pending:
                raise ValueError()
            if self.pending and self.kind != "confirmation":
                self.abandon()
                self.active = True
            self.recording = self.app.hearing.recording(WAITS[self.kind])
            self.record_started = time.monotonic()
            self.deadline = self.record_started + WAITS[self.kind]
            await self.send("listening", turn, kind=self.kind)
        else:
            await self.send("thinking", turn)
            self.job(self.answer(turn, data["text"].strip(), "text"))

    async def run(self):
        expiry_job = None

        async def expire():
            await asyncio.sleep(max(0, self.expiry - time.time()))
            if not self.closed:
                self.closed = True
                self.abandon()
                await self.ws.close(4401)

        try:
            if self.expiry != float("inf"):
                expiry_job = asyncio.create_task(expire())
            event = await asyncio.wait_for(self.ws.receive(), min(10, self.expiry - time.time()))
            if event["type"] == "websocket.disconnect":
                return
            data = message(event["text"])
            if data["type"] != "hello":
                raise ValueError()
            self.conversation = data.get("conversation")
            await self.ws.send_json({"type": "ready"})
            while not self.closed:
                remaining = self.expiry - time.time()
                if self.conversation and time.monotonic() - self.last >= 900 and not self.active:
                    self.abandon()
                    self.conversation = None
                if self.recording is not None:
                    timeout = min(remaining, max(0, self.deadline - time.monotonic()))
                else:
                    timeout = remaining
                if self.conversation and not self.active:
                    timeout = min(timeout, max(0, self.last + 900 - time.monotonic()))
                try:
                    event = await asyncio.wait_for(self.ws.receive(), timeout)
                except asyncio.TimeoutError:
                    if time.time() >= self.expiry:
                        if not self.closed:
                            self.closed = True
                            await self.ws.close(4401)
                        break
                    if self.recording is not None:
                        await self.finish()
                    continue
                if event["type"] == "websocket.disconnect":
                    break
                if self.closed:
                    break
                if len(self.jobs) >= 8:
                    raise ValueError()
                await self.receive(event)
                if self.recording is not None and self.recording.heard:
                    self.deadline = self.record_started + 30
        except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
            await self.ws.close(1008)
        except asyncio.TimeoutError:
            if not self.closed:
                await self.ws.close(4401 if time.time() >= self.expiry else 1008)
        except Exception:
            log.info("socket failed")
            try:
                await self.ws.close(1011)
            except Exception:
                pass
        finally:
            self.closed = True
            self.abandon()
            if expiry_job is not None:
                if time.time() < self.expiry:
                    expiry_job.cancel()
                await asyncio.shield(asyncio.gather(expiry_job, return_exceptions=True))
            if self.jobs:
                # A disconnect must not cancel an ask that may return a pending write.
                await asyncio.shield(asyncio.gather(*self.jobs, return_exceptions=True))


class Security:
    def __init__(self, app, settings, access):
        self.app = app
        self.settings = settings
        self.access = access

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        host = allowed_host(headers, self.settings)
        scheme = "https" if self.settings.auth == "access" else "http"
        origin = f"{scheme}://{host}" if host else ""
        ws_origin = ("wss" if scheme == "https" else "ws") + f"://{host}" if host else ""

        async def secured(event):
            if event["type"] in ("http.response.start", "websocket.http.response.start", "websocket.accept"):
                h = MutableHeaders(scope=event)
                h["Content-Security-Policy"] = ("default-src 'self'; script-src 'self'; style-src 'self'; "
                                                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; "
                                                f"connect-src 'self' {ws_origin}; media-src 'self'; form-action 'self'")
                h["X-Content-Type-Options"] = "nosniff"
                h["Referrer-Policy"] = "no-referrer"
                h["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=(), payment=(), usb=()"
                h["Cache-Control"] = "no-store"
                h["X-Frame-Options"] = "DENY"
            await send(event)

        status = 403 if not host else 200
        expiry = float("inf")
        if status == 200 and scope["type"] == "websocket" and single_header(headers, "origin") != origin:
            status = 403
        health = scope["type"] == "http" and scope["method"] == "GET" and scope["path"] == "/health"
        if status == 200 and self.settings.auth == "access" and not health:
            expiry = await self.access.verify(single_header(headers, "cf-access-jwt-assertion"))
            if expiry is None:
                status = 401
        if status != 200:
            if scope["type"] == "websocket":
                if "websocket.http.response" in scope.get("extensions", {}):
                    await secured({"type": "websocket.http.response.start", "status": status, "headers": []})
                    await secured({"type": "websocket.http.response.body", "body": b"Access denied"})
                else:
                    await send({"type": "websocket.close", "code": 4401 if status == 401 else 1008})
            else:
                await JSONResponse({"error": "Access denied"}, status_code=status)(scope, receive, secured)
            return
        scope["expiry"] = expiry
        await self.app(scope, receive, secured)


def create_app(settings, hearing=None, speaking=None, client=None, access=None):
    @asynccontextmanager
    async def lifespan(app):
        try:
            app.state.hearing = hearing or await asyncio.to_thread(Hearing, settings)
            app.state.speaking = speaking or await asyncio.to_thread(Speaking, settings)
        except Exception as error:
            label = next((key for key in ("WHISPER_DIR", "MODELS_DIR", "VOICE")
                          if isinstance(error, ValueError) and str(error).startswith(key)), "Models")
            log.error("%s startup failed", label)
            raise RuntimeError("Model startup failed") from None
        app.state.client = client or Client(settings)
        app.state.hear_lock = asyncio.Lock()
        app.state.speak_lock = asyncio.Lock()
        app.state.sockets = 0
        app.state.jobs = set()
        log.info("Models loaded. Serving on port %s", settings.port)
        try:
            yield
        finally:
            while app.state.jobs:
                await asyncio.gather(*app.state.jobs, return_exceptions=True)
            if client is None:
                app.state.client.close()

    async def health(request):
        return JSONResponse({"ok": True})

    async def page(request: Request):
        name = request.path_params.get("name", "index.html")
        if name not in {"index.html", "style.css", "main.js", "capture.js", "resampler.js",
                        "manifest.json", "geist.woff2", "geist-mono.woff2", "geist-license.txt",
                        "icon-180.png", "icon-192.png", "icon-512.png"}:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return FileResponse(ROOT / "web" / name)

    async def websocket(ws):
        state = ws.app.state
        if state.sockets >= 3:
            if "websocket.http.response" in ws.scope.get("extensions", {}):
                await ws.send_denial_response(JSONResponse({"error": "Vexi is busy"}, status_code=503))
            else:
                await ws.close(1013)
            return
        state.sockets += 1
        try:
            await ws.accept()
            await Socket(ws, state, ws.scope["expiry"]).run()
        finally:
            state.sockets -= 1

    app = Starlette(routes=[Route("/health", health), Route("/session", health), Route("/", page),
                            Route("/{name}", page), WebSocketRoute("/ws", websocket)], lifespan=lifespan)
    return Security(app, settings, access or Access(settings))
