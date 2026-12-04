"""[infra-S8] S8-03: secret masking in the runner (netmon.scriptrunner.masking; architecture
§ IT.13.6, NL-3, NL-7 (a)). Pure: no process is started."""

from __future__ import annotations

import base64
import json
import secrets
from urllib.parse import quote, quote_plus

import pytest

from netmon.scriptrunner.masking import REDACTED, Masker, fit_json, forms, masked_output

SECRET = "p@ss w/rd+é&" + "x9"


def encodings(v: str) -> dict[str, str]:
    raw = v.encode()
    return {
        "plain": v,
        "url": quote(v, safe=""),
        "url_slash": quote(v),
        "url_plus": quote_plus(v),
        "json": json.dumps(v)[1:-1],
        "json_unicode": json.dumps(v, ensure_ascii=False)[1:-1],
        "b64": base64.b64encode(raw).decode(),
        "b64_nopad": base64.b64encode(raw).decode().rstrip("="),
        "b64_url": base64.urlsafe_b64encode(raw).decode(),
    }


@pytest.mark.parametrize("form", list(encodings(SECRET)))
def test_every_encoding_is_masked(form: str) -> None:
    m = Masker([SECRET])
    text = f"before {encodings(SECRET)[form]} after"
    assert m(text) == f"before {REDACTED} after"


@pytest.mark.parametrize("prefix", [b"", b"a", b"ab", b"abc", b"abcd", b"abcde"])
@pytest.mark.parametrize("suffix", [b"", b"z", b"zy", b"zyx"])
def test_secret_inside_a_longer_base64_text_at_any_alignment(prefix: bytes, suffix: bytes) -> None:
    secret = "Tok" + secrets.token_hex(8)
    blob = base64.b64encode(prefix + secret.encode() + suffix).decode()
    out = Masker([secret])(f"data: {blob}")
    assert REDACTED in out
    # nothing that decodes to a run of the secret is left
    left = out.split(REDACTED)
    for part in left:
        for piece in part.split():
            try:
                assert secret[4:12].encode() not in base64.b64decode(piece + "===")
            except ValueError:
                pass


def test_basic_auth_of_two_values() -> None:
    user, pw = "svc", "Pw-" + secrets.token_hex(5)
    basic = base64.b64encode(f"{user}:{pw}".encode()).decode()
    assert Masker([pw, user])(f"Authorization: Basic {basic}") == f"Authorization: Basic {REDACTED}"
    # the app passes user:password as one value as well (IT.13.6)
    assert Masker([pw, f"{user}:{pw}"])(f"Basic {basic}") == f"Basic {REDACTED}"


def test_short_values_are_masked_too() -> None:
    assert Masker(["ab"])("xabx ab") == f"x{REDACTED}x {REDACTED}"
    assert Masker(["7"])("a7b") == f"a{REDACTED}b"


def test_longest_form_first() -> None:
    m = Masker(["abc", "abcdef"])
    assert m("abcdef abc") == f"{REDACTED} {REDACTED}"
    assert m.forms == sorted(m.forms, key=len, reverse=True)


def test_empty_and_no_values() -> None:
    assert Masker([])("anything") == "anything"
    assert Masker([""])("anything") == "anything"
    assert forms(["", ""]) == []


def test_overlap_is_the_longest_form() -> None:
    m = Masker([SECRET])
    assert m.overlap == max(len(f.encode()) for f in m.forms)


def test_masked_output_cut_at_the_cap() -> None:
    m = Masker([])
    assert masked_output(b"x" * 10, 10, 10, m) == ("x" * 10, False)
    assert masked_output(b"x" * 15, 20, 10, m) == ("x" * 10, True)


def test_value_crossing_the_cap_is_masked_whole() -> None:
    s = "Q" + secrets.token_hex(10)
    m = Masker([s])
    raw = (b"x" * 8) + s.encode() + b" tail"
    text, cut = masked_output(raw[: 10 + m.overlap], len(raw), 10, m)
    assert cut and text == "x" * 8 + REDACTED


def test_shorter_masked_text_never_pulls_in_bytes_beyond_the_cap() -> None:
    """Masking a long form shortens the text; the cut stays at the script's byte `cap`, so a
    partial value in the capture window's tail cannot slide into the result."""
    s = "K" + secrets.token_hex(20)  # 41 characters, replaced by 8
    m = Masker([s])
    cap = 60
    raw = s.encode() + b"y" * (cap - len(s) - 2) + b"zz" + s[:30].encode()  # partial s beyond cap
    window = raw[: cap + m.overlap]
    text, cut = masked_output(window, len(raw) + 100, cap, m)
    assert cut
    assert text == REDACTED + "y" * (cap - len(s) - 2) + "zz"
    assert s[:6] not in text


def test_invalid_utf8_is_replaced_then_masked() -> None:
    s = "sec" + secrets.token_hex(4)
    text, _ = masked_output(b"\xff" + s.encode() + b"\xfe", 100, 100, Masker([s]))
    assert text == f"�{REDACTED}�"


def test_fit_json_counts_escapes() -> None:
    assert fit_json("abc", 100) == ("abc", False)
    text, cut = fit_json("\x01" * 100, 62)  # each control byte is 6 bytes of JSON
    assert cut and len(json.dumps(text).encode()) <= 62 and len(text) == 10
    hebrew, cut = fit_json("א" * 50, 22)  # 2 bytes each in UTF-8 JSON
    assert cut and len(json.dumps(hebrew, ensure_ascii=False).encode()) <= 22
