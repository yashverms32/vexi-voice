from dataclasses import dataclass
import httpx
from .settings import Settings


class ServiceError(Exception):
    def __init__(self, message: str, *, definite_refusal: bool = False):
        super().__init__(message)
        self.definite_refusal = definite_refusal


@dataclass(frozen=True)
class Reply:
    conversation: str | None
    reply: str
    needs_yes: bool = False
    ignored: bool = False


class Client:
    def __init__(self, settings: Settings):
        self.http = httpx.Client(base_url=settings.url,
                                 headers={"Authorization": "Bearer " + settings.token},
                                 timeout=httpx.Timeout(120, connect=5),
                                 follow_redirects=False, trust_env=False)

    def request(self, method: str, path: str, data: dict | None = None) -> dict:
        try:
            response = self.http.request(method, path, json=data)
            status = response.status_code
            if status == 200:
                result = response.json()
                if isinstance(result, dict):
                    return result
            messages = {401: "My device token isn't accepted.",
                        409: "A question is already in progress.",
                        413: "That question is too large.",
                        429: "Too many questions. Try again in a minute."}
            raise ServiceError(messages.get(status, "Vexi's service could not answer."),
                               definite_refusal=status in messages)
        except (httpx.HTTPError, ValueError):
            raise ServiceError("I couldn't reach Vexi's service or read its answer.") from None

    def ask(self, text: str, conversation: str | None, source: str) -> Reply:
        if len(text.encode("utf-16-le")) // 2 > 2000:
            raise ServiceError("That question is over two thousand characters.",
                               definite_refusal=True)
        data = {"text": text, "source": source}
        if conversation is not None:
            data["conversation"] = conversation
        result = self.request("POST", "/ask", data)
        try:
            conversation = result["conversation"]
            reply = result["reply"]
            needs_yes = result["needsYes"]
            ignored = result["ignored"]
            if (conversation is not None and not isinstance(conversation, str)
                    or not isinstance(reply, str) or type(needs_yes) is not bool
                    or type(ignored) is not bool or needs_yes and not conversation):
                raise ValueError()
            return Reply(conversation, reply, needs_yes, ignored)
        except (KeyError, ValueError):
            raise ServiceError("Vexi sent an invalid answer.") from None

    def forget(self, conversation: str) -> None:
        self.request("POST", "/forget", {"conversation": conversation})

    def health(self) -> bool:
        return self.request("GET", "/health").get("ok") is True

    def close(self) -> None:
        self.http.close()

