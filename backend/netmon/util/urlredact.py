"""[1.8.1] Hide the secret parts of a URL (security hardening item 6).

An HTTP sensor URL can carry a secret: user info (``https://user:password@host/``) or a token
in the query string or fragment (``?api_key=…``, ``#access_token=…``). `redact_url` keeps
what a viewer needs to recognise the target (scheme, host, port, path, parameter names) and
replaces the rest with ``***``:

* user info: always (``https://***@host/``);
* a query / fragment parameter value: when the parameter name looks like a credential
  (token, key, secret, password, signature, session, auth, code, …) or the value looks like
  one (16 or more characters of token alphabet);
* a fragment that is not ``name=value`` pairs is kept.

The ``{host}`` placeholder of the HTTP sensor is kept as it is. `redact_text` does the same to
every ``http(s)://`` URL inside a free text (status messages, event text).
"""

from __future__ import annotations

import re

MASK = "***"

_SECRET_NAME = re.compile(
    r"(token|key|secret|pass|pwd|auth|sig|signature|session|sid|code|cred|jwt|bearer|hash"
    r"|ticket|otp|nonce)",
    re.IGNORECASE,
)
_SECRET_VALUE = re.compile(r"^[A-Za-z0-9_\-.~+/=%]{16,}$")
_URL_IN_TEXT = re.compile(r"""https?://[^\s"'<>`]+""", re.IGNORECASE)


def _params(part: str) -> str:
    out = []
    for item in part.split("&"):
        if not item:
            out.append(item)
            continue
        name, eq, value = item.partition("=")
        if eq and value and (_SECRET_NAME.search(name) or _SECRET_VALUE.match(value)):
            value = MASK
        elif not eq and _SECRET_VALUE.match(name):
            name = MASK  # a bare token as the whole query (?abcdef...)
        out.append(f"{name}{eq}{value}")
    return "&".join(out)


def redact_url(url: str) -> str:
    """`url` with user info and secret-looking parameter values replaced by ``***``."""
    if not isinstance(url, str) or "://" not in url:
        return url
    scheme, _, rest = url.partition("://")
    # authority = up to the first "/", "?" or "#"
    cut = len(rest)
    for ch in "/?#":
        i = rest.find(ch)
        if i != -1:
            cut = min(cut, i)
    authority, tail = rest[:cut], rest[cut:]
    if "@" in authority:
        authority = MASK + "@" + authority.rsplit("@", 1)[1]
    fragment = ""
    if "#" in tail:
        tail, fragment = tail.split("#", 1)
        if "=" in fragment:
            fragment = _params(fragment)
        fragment = "#" + fragment
    query = ""
    if "?" in tail:
        tail, query = tail.split("?", 1)
        query = "?" + _params(query)
    return f"{scheme}://{authority}{tail}{query}{fragment}"


def redact_text(text: str) -> str:
    """Every URL inside `text` redacted (see `redact_url`)."""
    if not isinstance(text, str) or "://" not in text:
        return text
    return _URL_IN_TEXT.sub(lambda m: redact_url(m.group(0)), text)


def has_secret(url: str) -> bool:
    return isinstance(url, str) and redact_url(url) != url
