import asyncio
import time
from urllib.parse import urlsplit

import httpx
import jwt


def single_header(headers, name):
    values = headers.getlist(name)
    return values[0] if len(values) == 1 else None


def allowed_host(headers, settings):
    value = single_header(headers, "host")
    if not value or any(c.isspace() for c in value) or any(c in value for c in "/\\@?#"):
        return None
    try:
        parsed = urlsplit("//" + value)
        port = parsed.port
        host = parsed.hostname
        if host in settings.hosts and port != 0:
            expected = f"[{host}]" if ":" in host else host
            if port is not None:
                expected += f":{port}"
            if value.lower() == expected:
                return expected
    except ValueError:
        pass
    return None


class Access:
    def __init__(self, settings, fetch=None):
        self.settings = settings
        self.issuer = f"https://{settings.team}.cloudflareaccess.com"
        self.keys = {}
        self.refreshed = float("-inf")
        self.lock = asyncio.Lock()
        self.fetch = fetch or self.fetch_keys

    async def fetch_keys(self):
        async with httpx.AsyncClient(timeout=5, trust_env=False, follow_redirects=False) as client:
            response = await client.get(self.issuer + "/cdn-cgi/access/certs")
            response.raise_for_status()
            return response.json()

    async def verify(self, token):
        if not token or len(token) > 16384:
            return None
        try:
            header = jwt.get_unverified_header(token)
            kid = header.get("kid")
            if header.get("alg") != "RS256" or not isinstance(kid, str) or not kid:
                return None
            async with self.lock:
                age = time.monotonic() - self.refreshed
                if (kid not in self.keys or age >= 3600) and age >= 60:
                    self.refreshed = time.monotonic()
                    self.keys = {}
                    data = await self.fetch()
                    self.keys = {key["kid"]: jwt.PyJWK.from_dict(key, algorithm="RS256").key
                                 for key in data["keys"]
                                 if key.get("kty") == "RSA" and key.get("alg", "RS256") == "RS256"}
                key = self.keys.get(kid)
            if key is None:
                return None
            claims = jwt.decode(token, key, algorithms=["RS256"], issuer=self.issuer,
                                audience=self.settings.aud, options={"require": ["exp", "iss", "aud", "email"]})
            if not isinstance(claims["email"], str) or claims["email"].casefold() != self.settings.email.casefold():
                return None
            if type(claims["exp"]) not in (int, float):
                return None
            return claims["exp"]
        except Exception:
            return None
