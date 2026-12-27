import io
import json
import logging
import struct
import threading
import time
import wave
from dataclasses import replace
from pathlib import Path

import jwt
import numpy as np
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.auth import Access
from app.client import Reply, ServiceError
from app.models import Hearing, Speaking, sentences
from app.recording import EndOfSpeech
from app.server import create_app, MAX_JSON, UNCERTAIN
from app.settings import Settings

ORIGIN = {"origin": "http://localhost:3200", "host": "localhost:3200"}
ACCESS_ORIGIN = {"origin": "https://phone.example.com"}


def settings(**extra):
    return Settings.load({"AUTH": "local", "VOICE_URL": "http://voice:3100",
                          "VOICE_TOKEN": "fake-private-token", **extra})


class Ears:
    def recording(self, wait):
        return EndOfSpeech(lambda block: float(np.any(block)), wait)

    def transcribe(self, audio):
        return "Question" if len(audio) else ""


def wav(samples=None, rate=16000):
    data = io.BytesIO()
    with wave.open(data, "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        output.writeframes((np.ones(512, dtype="<i2") if samples is None else samples).tobytes())
    return data.getvalue()


class Voice:
    def synthesize(self, text):
        return wav()


class Service:
    def __init__(self):
        self.asks = []
        self.forgot = []
        self.reply = Reply("abc", "Answer.")

    def ask(self, text, conversation, source):
        self.asks.append((text, conversation, source))
        return self.reply

    def forget(self, conversation):
        self.forgot.append(conversation)


def client(service=None, ears=None, voice=None, config=None, access=None):
    return TestClient(create_app(config or settings(), ears or Ears(), voice or Voice(),
                                 service or Service(), access), base_url="http://localhost:3200")


def hello(ws):
    ws.send_json({"type": "hello"})
    assert ws.receive_json() == {"type": "ready"}


def listen(ws, turn=1, kind="direct"):
    ws.send_json({"type": "listen", "turn": turn, "kind": kind})
    assert ws.receive_json()["type"] == "listening"


def frame(turn, value=1):
    return struct.pack(">I", turn) + np.full(512, value, dtype="<i2").tobytes()


def audio_question(ws, turn=1):
    ws.send_bytes(frame(turn))
    for _ in range(32):
        ws.send_bytes(frame(turn, 0))
    assert ws.receive_json()["type"] == "thinking"


def typed(ws, turn=1, text="Question"):
    ws.send_json({"type": "text", "turn": turn, "text": text})
    assert ws.receive_json()["type"] == "thinking"


def answer(ws, needs=False):
    assert ws.receive_json()["type"] == "heard"
    response = ws.receive_json()
    assert response["type"] == "reply" and response["needsYes"] is needs
    binary = ws.receive_bytes()
    assert struct.unpack(">IIB", binary[:9]) == (response["turn"], 0, 1)
    with wave.open(io.BytesIO(binary[9:])) as audio:
        assert audio.getnframes() > 0
    assert ws.receive_json()["type"] == "done"
    return response


def test_flows():
    service = Service()
    with client(service) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        listen(ws)
        audio_question(ws)
        answer(ws)
        listen(ws, 2, "followup")
        service.reply = Reply("abc", "", ignored=True)
        audio_question(ws, 2)
        assert ws.receive_json()["type"] == "heard"
        assert ws.receive_json()["reason"] == "ignored"
        service.reply = Reply("abc", "Confirm?", needs_yes=True)
        typed(ws, 3)
        answer(ws, True)
        listen(ws, 4, "confirmation")
        service.reply = Reply("abc", "Done.")
        typed(ws, 5, "yes")
        answer(ws)
    assert service.asks == [("Question", None, "direct"), ("Question", "abc", "wake"),
                            ("Question", "abc", "direct"), ("yes", "abc", "direct")]
    assert service.forgot == []


def test_old_frames_silence_and_cancel_listening():
    service = Service()
    with client(service) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        listen(ws)
        ws.send_json({"type": "cancel", "turn": 1})
        assert ws.receive_json()["reason"] == "cancelled"
        listen(ws, 2)
        ws.send_bytes(frame(1))
        ws.send_json({"type": "stop", "turn": 1})
        ws.send_bytes(frame(2, 0))
        ws.send_json({"type": "stop", "turn": 2})
        assert ws.receive_json()["type"] == "thinking"
        assert ws.receive_json()["reason"] == "silence"
    assert not service.asks


@pytest.mark.parametrize("mode", ["cancel", "disconnect", "silence"])
def test_abandon_confirmation(mode):
    service = Service()
    service.reply = Reply("abc", "Confirm?", needs_yes=True)
    with client(service) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        typed(ws)
        answer(ws, True)
        if mode == "cancel":
            ws.send_json({"type": "cancel", "turn": 1})
            assert ws.receive_json()["reason"] == "cancelled"
        elif mode == "silence":
            listen(ws, 2, "confirmation")
            ws.send_json({"type": "stop", "turn": 2})
            assert ws.receive_json()["type"] == "thinking"
            assert ws.receive_json()["reason"] == "silence"
    assert service.forgot == ["abc"]


class BlockedService(Service):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.release = threading.Event()

    def ask(self, text, conversation, source):
        self.asks.append((text, conversation, source))
        self.started.set()
        assert self.release.wait(5)
        return self.reply


def test_late_confirmation_after_cancel():
    service = BlockedService()
    service.reply = Reply("late", "Confirm?", needs_yes=True)
    with client(service) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        typed(ws)
        assert ws.receive_json()["type"] == "heard"
        assert service.started.wait(5)
        ws.send_json({"type": "cancel", "turn": 1})
        assert ws.receive_json()["reason"] == "cancelled"
        service.release.set()
    assert service.forgot == ["late"]


def test_late_confirmation_after_disconnect():
    service = BlockedService()
    service.reply = Reply("late", "Confirm?", needs_yes=True)
    with client(service) as c:
        with c.websocket_connect("/ws", headers=ORIGIN) as ws:
            hello(ws)
            typed(ws)
            assert ws.receive_json()["type"] == "heard"
            assert service.started.wait(5)
            ws.close()
            service.release.set()
    assert service.forgot == ["late"]


def test_uncertain_confirmation_never_retried():
    class Failed(Service):
        def ask(self, text, conversation, source):
            result = super().ask(text, conversation, source)
            if text == "yes":
                raise ServiceError("private exception")
            return result

    service = Failed()
    service.reply = Reply("abc", "Confirm?", needs_yes=True)
    with client(service) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        typed(ws)
        answer(ws, True)
        typed(ws, 2, "yes")
        assert ws.receive_json()["type"] == "heard"
        response = ws.receive_json()
        assert response["uncertain"] and response["message"] == UNCERTAIN
    assert len(service.asks) == 2
    assert service.forgot == ["abc"]


@pytest.mark.parametrize("disconnect", [False, True])
def test_cancel_or_disconnect_during_yes(disconnect):
    service = BlockedService()
    service.release.set()
    service.reply = Reply("abc", "Confirm?", needs_yes=True)
    with client(service) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        typed(ws)
        answer(ws, True)
        service.release.clear()
        service.started.clear()
        service.reply = Reply("abc", "Done.")
        typed(ws, 2, "yes")
        assert ws.receive_json()["type"] == "heard"
        assert service.started.wait(5)
        if disconnect:
            ws.close()
        else:
            ws.send_json({"type": "cancel", "turn": 2})
            assert ws.receive_json()["uncertain"] is True
        service.release.set()
        if not disconnect:
            assert ws.receive_json() == {"type": "notice", "message": "Done.", "uncertain": False}
    assert len(service.asks) == 2


def test_audio_cap():
    recorder = Ears().recording(5)
    block = np.ones(512, dtype=np.int16)
    while not recorder.feed(block):
        pass
    assert len(recorder.result()) == 30 * 16000


def test_three_socket_cap():
    with client() as c:
        with c.websocket_connect("/ws", headers=ORIGIN) as a, c.websocket_connect("/ws", headers=ORIGIN) as b:
            hello(a)
            hello(b)
            with c.websocket_connect("/ws", headers=ORIGIN) as third:
                hello(third)
                with pytest.raises(WebSocketDisconnect):
                    with c.websocket_connect("/ws", headers=ORIGIN):
                        pass


@pytest.mark.parametrize("stage", ["hearing", "speaking"])
def test_cancel_model_work(stage):
    entered, release = threading.Event(), threading.Event()

    class SlowEars(Ears):
        def transcribe(self, audio):
            entered.set()
            assert release.wait(5)
            return super().transcribe(audio)

    class SlowVoice(Voice):
        def synthesize(self, text):
            entered.set()
            assert release.wait(5)
            return super().synthesize(text)

    service = Service()
    with client(service, SlowEars() if stage == "hearing" else None,
                SlowVoice() if stage == "speaking" else None) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        listen(ws)
        audio_question(ws)
        if stage == "speaking":
            assert ws.receive_json()["type"] == "heard"
            assert ws.receive_json()["type"] == "reply"
        assert entered.wait(5)
        ws.send_json({"type": "cancel", "turn": 1})
        assert ws.receive_json()["reason"] == "cancelled"
        release.set()
    assert len(service.asks) == (stage == "speaking")


@pytest.mark.parametrize("bad", [
    '{"type":"listen","turn":true,"kind":"direct"}',
    '{"type":"text","turn":1,"text":"x","extra":1}',
    '{"type":"listen","turn":1,"kind":[]}',
    '{"type":"text","turn":1,"text":""}',
    '{"type":"text","turn":1,"turn":2,"text":"x"}',
    '{"type":"text","turn":1,"text":"' + "x" * 2001 + '"}',
    " " * (MAX_JSON + 1),
    b"x" * 1029, b"x" * 3, frame(2),
])
def test_validation(bad):
    with client() as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        if isinstance(bad, bytes):
            ws.send_bytes(bad)
        else:
            ws.send_text(bad)
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 1008


def test_hosts_origin_headers_and_local():
    with pytest.raises(ValueError, match="HOST"):
        settings(HOST="0.0.0.0")
    with client() as c:
        assert c.get("/health", headers={"host": "evil.test"}).status_code == 403
        for headers in ({}, {"origin": "https://localhost:3200"}, {"origin": "http://evil.test"},
                        {"origin": "http://localhost:3200", "host": "evil.test"}):
            with pytest.raises(WebSocketDisconnect):
                with c.websocket_connect("/ws", headers=headers):
                    pass
        for path in ("/", "/health", "/session", "/missing"):
            response = c.get(path)
            assert response.headers["cache-control"] == "no-store"
            assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
            assert "ws://localhost:3200" in response.headers["content-security-policy"]
            assert response.headers["x-content-type-options"] == "nosniff"
            assert response.headers["referrer-policy"] == "no-referrer"
            assert "microphone=(self)" in response.headers["permissions-policy"]


def test_page_files_are_served():
    web = Path(__file__).resolve().parents[1] / "web"
    with client() as c:
        for file in web.iterdir():
            response = c.get("/" + file.name)
            assert response.status_code == 200, file.name
            assert response.content == file.read_bytes()


@pytest.fixture
def access_setup():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    public.update(kid="known", alg="RS256")
    config = settings(AUTH="access", ACCESS_TEAM="test", ACCESS_AUD="aud",
                      ACCESS_EMAIL="person@example.com", ALLOWED_HOSTS="phone.example.com")
    calls = []

    async def fetch():
        calls.append(1)
        return {"keys": [public]}

    access = Access(config, fetch)

    def token(signing=key, alg="RS256", kid="known", **changes):
        claims = {"iss": access.issuer, "aud": "aud", "email": "PERSON@example.com",
                  "exp": int(time.time()) + 60, **changes}
        return jwt.encode(claims, signing, algorithm=alg, headers={"kid": kid})

    return config, access, token, other, calls


def test_access(access_setup):
    config, access, token, other, calls = access_setup
    with client(config=config, access=access) as c:
        host = {"host": "phone.example.com"}
        assert c.get("/health", headers=host).status_code == 200
        assert c.get("/session", headers=host).status_code == 401
        for bad in (token(signing=other), token(signing="secret" * 8, alg="HS256"),
                    token(signing=None, alg="none"), token(aud="bad"), token(iss="bad"),
                    token(exp=1), token(email="other@example.com"), token(kid="unknown"),
                    token(kid="another")):
            assert c.get("/", headers={**host, "cf-access-jwt-assertion": bad}).status_code == 401
        headers = {**host, **ACCESS_ORIGIN, "cf-access-jwt-assertion": token()}
        assert c.get("/", headers=headers).status_code == 200
        with c.websocket_connect("/ws", headers=headers) as ws:
            hello(ws)
        assert len(calls) == 1
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws", headers={**host, **ACCESS_ORIGIN}):
                pass


def test_socket_expiry(access_setup):
    config, access, token, _, _ = access_setup
    headers = {"host": "phone.example.com", **ACCESS_ORIGIN,
               "cf-access-jwt-assertion": token(exp=int(time.time()) + 2)}
    with client(config=config, access=access) as c, c.websocket_connect("/ws", headers=headers) as ws:
        hello(ws)
        with pytest.raises(WebSocketDisconnect) as error:
            ws.receive_json()
        assert error.value.code == 4401


def test_sentences_and_logs(caplog):
    caplog.set_level(logging.INFO)
    assert sentences("Dr. Smith is available. Are you ready?") == ["Dr. Smith is available.", "Are you ready?"]
    first = "The first part has enough words, and the second part also has plenty of words."
    assert sentences(first) == ["The first part has enough words,", "and the second part also has plenty of words."]
    with client() as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        typed(ws, text="private-question")
        answer(ws)
    assert "private-question" not in caplog.text
    assert "fake-private-token" not in caplog.text


@pytest.mark.models
def test_real_models():
    models = Path(__file__).resolve().parents[2] / "laptop" / "models"
    whisper = models / "whisper/models--Systran--faster-whisper-base.en/snapshots/3d3d5dee26484f91867d81cb899cfcf72b96be6c"
    if not all(path.is_file() for path in (models / "kokoro-v1.0.onnx", models / "voices-v1.0.bin",
                                           whisper / "model.bin", whisper / "tokenizer.json",
                                           whisper / "config.json", whisper / "vocabulary.txt")):
        pytest.skip("Local model files are missing")
    config = replace(settings(), models=models, whisper=whisper)
    ears, voice = Hearing(config), Speaking(config)
    with wave.open(io.BytesIO(voice.synthesize("What is the weather today?"))) as sound:
        pcm = np.frombuffer(sound.readframes(sound.getnframes()), dtype="<i2")
        rate = sound.getframerate()
    pcm = np.interp(np.arange(0, len(pcm), rate / 16000), np.arange(len(pcm)), pcm).astype("<i2")
    pcm = np.pad(pcm, (512, 16000 + 1024))
    service = Service()
    with client(service, ears, voice, config) as c, c.websocket_connect("/ws", headers=ORIGIN) as ws:
        hello(ws)
        listen(ws)
        for offset in range(0, len(pcm) - 511, 512):
            ws.send_bytes(struct.pack(">I", 1) + pcm[offset:offset+512].tobytes())
        assert ws.receive_json()["type"] == "thinking"
        heard = ws.receive_json()
        assert "weather" in heard["text"].lower()
        assert ws.receive_json()["type"] == "reply"
        packet = ws.receive_bytes()
        assert packet[9:13] == b"RIFF"
        with wave.open(io.BytesIO(packet[9:])) as audio:
            assert audio.getnframes() > 0 and audio.getframerate() == 24000
        assert ws.receive_json()["type"] == "done"
