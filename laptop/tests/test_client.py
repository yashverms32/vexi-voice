from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
import json
import pytest
from vexi.client import Client, ServiceError
from vexi.settings import Settings


def test_local_server():
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body, self.headers.get("Authorization")))
            text = body.get("text", "")
            status = int(text) if text.isdecimal() else 200
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps({"conversation": None, "reply": "Hi",
                                        "needsYes": False, "ignored": False}).encode())
        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    client = Client(Settings(f"http://127.0.0.1:{server.server_port}", "secret"))
    try:
        assert client.ask("hi", None, "direct").conversation is None
        assert calls[0] == ("/ask", {"text": "hi", "source": "direct"}, "Bearer secret")
        client.forget("c")
        for status, message in [(401, "token"), (409, "progress"), (413, "large"),
                                (429, "Too many"), (500, "could not answer")]:
            with pytest.raises(ServiceError, match=message) as error:
                client.ask(str(status), "c", "wake")
            assert error.value.definite_refusal == (status != 500)
        assert len(calls) == 7
        with pytest.raises(ServiceError, match="two thousand") as error:
            client.ask("x" * 2001, None, "direct")
        assert error.value.definite_refusal
        assert len(calls) == 7
    finally:
        client.close()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("failure", ["timeout", "invalid_reply"])
def test_uncertain_response_is_not_retried(failure):
    import httpx
    calls = []

    def respond(request):
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("fake timeout")
        return httpx.Response(200, json={"reply": "missing fields"})

    client = Client(Settings("https://example.invalid", "secret"))
    client.close()
    client.http = httpx.Client(transport=httpx.MockTransport(respond),
                               base_url="https://example.invalid")
    try:
        with pytest.raises(ServiceError) as error:
            client.ask("yes", "c", "direct")
        assert not error.value.definite_refusal
        assert len(calls) == 1
    finally:
        client.close()

