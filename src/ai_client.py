"""Server-side calls to Hack Club AI. The key is read here and never printed."""
import json
import os
import ssl
import urllib.error
import urllib.request
from pathlib import Path

import certifi

BASE_URL = "https://ai.hackclub.com/proxy/v1"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class AIUnavailable(Exception):
    """The AI service could not give a usable reply. Never contains the key."""


def read_key():
    key = os.environ.get("HACKCLUB_AI_KEY")
    if not key and ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "HACKCLUB_AI_KEY":
                key = value.strip().strip("'\"")
    if not key:
        raise AIUnavailable("HACKCLUB_AI_KEY is not set in .env")
    return key


def request(path, body=None, timeout=30):
    """GET, or POST when there is a body. Returns the decoded JSON reply."""
    call = urllib.request.Request(
        BASE_URL + path, data=json.dumps(body).encode() if body else None,
        headers={"Authorization": f"Bearer {read_key()}",
                 "Content-Type": "application/json", "User-Agent": "python-client/1.0"})
    trusted = ssl.create_default_context(cafile=certifi.where())
    try:
        with urllib.request.urlopen(call, timeout=timeout, context=trusted) as reply:
            return json.loads(reply.read())
    except urllib.error.HTTPError as error:
        raise AIUnavailable(f"AI service returned HTTP {error.code}") from None
    except (OSError, ValueError) as error:
        raise AIUnavailable(f"AI service problem: {type(error).__name__}") from None
