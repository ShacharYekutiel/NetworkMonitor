"""[infra-S8] S8-01: the custom script result contract (netmon.infra.scripts.contract,
architecture § IT.13.7, infra-monitoring.md § 4.11 (3)).

Pure: no database. Table-driven over the Nagios plugin guidelines' examples
(https://nagios-plugins.org/doc/guidelines.html, "Plugin Output", "Performance data",
"Threshold and Ranges") and the edge cases of the S8 plan (non-UTF-8, CRLF, empty, huge, NaN,
negative numbers, scientific notation)."""

from __future__ import annotations

import math
import re

import pytest

from netmon.infra.scripts import contract as c
from netmon.infra.scripts.contract import (
    KEY_RE,
    MESSAGE_MAX_CHARS,
    Range,
    Thresholds,
    assign_keys,
    channel_key,
    decode_output,
    detect_format,
    parse_output,
    parse_range,
    threshold_status,
)

HEBREW = re.compile(r"[\u0590-\u05ff]")


def ident(s: str) -> str:
    return s


def run(out, code=0, **kw):
    kw.setdefault("mask", ident)
    kw.setdefault("max_channels", 50)
    return parse_output(out, code, **kw)


def by_label(res):
    return {ch.label: ch for ch in res.channels}


def note_counts(res):
    return {n.code: n.count for n in res.notes}


# --- exit codes and signals --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "status"), [(0, "up"), (1, "warning"), (2, "down"), (3, "unknown")]
)
def test_nagios_exit_codes(code, status):
    res = run("SERVICE STATUS: text", code)
    assert (res.status, res.script_status, res.format, res.failure) == (
        status,
        status,
        "nagios",
        None,
    )
    assert res.ok and res.exit_code == code and res.signal is None
    assert res.message == "SERVICE STATUS: text"
    assert res.message_l10n == {"en": res.message, "he": res.message}


@pytest.mark.parametrize(
    ("code", "shown"),
    [
        (4, "code 4:"),
        (127, "code 127:"),
        (255, "code 255:"),
        (3221225477, "code 3221225477 (0xC0000005):"),
        (-1073741819, "code -1073741819 (0xC0000005):"),
        (-1, "code -1 (0xFFFFFFFF):"),
    ],
)
@pytest.mark.parametrize("on_failure", ["unknown", "down"])
@pytest.mark.parametrize("fmt", ["auto", "nagios", "json"])
def test_exit_code_outside_contract(code, shown, on_failure, fmt):
    out = '{"status": "up"}' if fmt == "json" else "CHECK OK | t=1s"
    res = run(out, code, on_failure=on_failure, fmt=fmt)
    assert res.status == on_failure and res.script_status is None and res.format is None
    assert res.failure == c.Failure("exit_code") and not res.ok
    assert shown in res.message_l10n["en"]
    assert shown.removeprefix("code ") in res.message_l10n["he"]
    assert "0–3" in res.message_l10n["en"] and HEBREW.search(res.message_l10n["he"])
    assert res.excerpt == out and res.message.endswith(f": {out}")
    assert res.channels == () and res.exit_code == code


def test_no_exit_code():
    res = run("OK", None)
    assert res.failure == c.Failure("exit_code")
    assert res.message_l10n == {
        "en": "The script ended without an exit code: OK",
        "he": "הסקריפט הסתיים בלי קוד יציאה: OK",
    }


@pytest.mark.parametrize("fmt", ["auto", "nagios", "json"])
@pytest.mark.parametrize("code", [None, 0, 2])
def test_signal_is_a_failure_in_every_format(fmt, code):
    res = run('{"status": "up"}', code, signal=9, fmt=fmt, on_failure="down")
    assert res.failure == c.Failure("signal") and res.status == "down" and res.signal == 9
    assert res.message_l10n["en"] == 'Stopped by signal 9: {"status": "up"}'
    assert "האות 9" in res.message_l10n["he"]


# --- the guidelines' output examples ------------------------------------------------------------

NONE6 = (None, "", None, None, None, None)

GUIDELINE_CASES = [
    # (output, exit, message, long_text, {label: (value, unit, warn, crit, min, max)})
    (
        "DISK OK - free space: / 3326 MB (56%); | /=2643MB;5948;5958;0;5968",
        0,
        "DISK OK - free space: / 3326 MB (56%);",
        "",
        {"/": (2643.0, "MB", "5948", "5958", 0.0, 5968.0)},
    ),
    (
        "DISK OK - free space: / 3326 MB (56%); | /=2643MB;5948;5958;0;5968\n"
        "/ 15272 MB (77%);\n"
        "/boot 68 MB (69%);\n"
        "/home 69357 MB (27%);\n"
        "/var/log 819 MB (84%); | /boot=68MB;88;93;0;98\n"
        "/home=69357MB;253404;253409;0;253414 \n"
        "/var/log=818MB;970;975;0;980\n",
        0,
        "DISK OK - free space: / 3326 MB (56%);",
        "/ 15272 MB (77%);\n/boot 68 MB (69%);\n/home 69357 MB (27%);\n/var/log 819 MB (84%);",
        {
            "/": (2643.0, "MB", "5948", "5958", 0.0, 5968.0),
            "/boot": (68.0, "MB", "88", "93", 0.0, 98.0),
            "/home": (69357.0, "MB", "253404", "253409", 0.0, 253414.0),
            "/var/log": (818.0, "MB", "970", "975", 0.0, 980.0),
        },
    ),
    (
        "PING OK - Packet loss = 0%, RTA = 0.80 ms|rta=0.800000ms;100.000000;500.000000;0.000000 "
        "pl=0%;20;60;0",
        0,
        "PING OK - Packet loss = 0%, RTA = 0.80 ms",
        "",
        {
            "rta": (0.8, "ms", "100.000000", "500.000000", 0.0, None),
            "pl": (0.0, "%", "20", "60", 0.0, None),
        },
    ),
    (
        "HTTP OK: HTTP/1.1 200 OK - 4527 bytes in 0.003 second response time "
        "|time=0.002722s;;;0.000000 size=4527B;;;0",
        0,
        "HTTP OK: HTTP/1.1 200 OK - 4527 bytes in 0.003 second response time",
        "",
        {
            "time": (0.002722, "s", None, None, 0.0, None),
            "size": (4527.0, "B", None, None, 0.0, None),
        },
    ),
    (
        "OK - load average: 0.00, 0.01, 0.05|load1=0.000;15.000;30.000;0; "
        "load5=0.010;10.000;25.000;0; load15=0.050;5.000;20.000;0;",
        0,
        "OK - load average: 0.00, 0.01, 0.05",
        "",
        {
            "load1": (0.0, "", "15.000", "30.000", 0.0, None),
            "load5": (0.01, "", "10.000", "25.000", 0.0, None),
            "load15": (0.05, "", "5.000", "20.000", 0.0, None),
        },
    ),
    (
        "WARNING - 'C:\\ Used Space' high | 'C:\\ Used Space'=24.13GB;20;30;0;40.0 "
        "'it''s quoted'=5c",
        1,
        "WARNING - 'C:\\ Used Space' high",
        "",
        {
            "C:\\ Used Space": (24.13, "GB", "20", "30", 0.0, 40.0),
            "it's quoted": (5.0, "#", None, None, None, None),
        },
    ),
    (
        "UNKNOWN - no data | latency=U;100;200 io=U",
        3,
        "UNKNOWN - no data",
        "",
        {"latency": (None, "", "100", "200", None, None), "io": NONE6},
    ),
    (
        "units | a=1s b=2ms c=3us d=4% e=5B f=6KB g=7MB h=8GB i=9TB j=10c",
        0,
        "units",
        "",
        {
            k: (float(n), u, None, None, None, None)
            for n, (k, u) in enumerate(
                zip(
                    "abcdefghij",
                    ["s", "ms", "us", "%", "B", "KB", "MB", "GB", "TB", "#"],
                    strict=True,
                ),
                1,
            )
        },
    ),
    (
        "negatives and exponents | t=-12.5;~:0;~:10 big=1.5e3 small=-2E-3 lead=.5 plus=+3",
        0,
        "negatives and exponents",
        "",
        {
            "t": (-12.5, "", "~:0", "~:10", None, None),
            "big": (1500.0, "", None, None, None, None),
            "small": (-0.002, "", None, None, None, None),
            "lead": (0.5, "", None, None, None, None),
            "plus": (3.0, "", None, None, None, None),
        },
    ),
    ("no perf data at all", 2, "no perf data at all", "", {}),
    ("message with trailing pipe |", 0, "message with trailing pipe", "", {}),
    ("first\nlong 1\nlong 2", 1, "first", "long 1\nlong 2", {}),
    (
        "first\nlong | x=1\ny=2",  # perf data only after the long text
        0,
        "first",
        "long",
        {"x": (1.0, "", None, None, None, None), "y": (2.0, "", None, None, None, None)},
    ),
    (
        "\n\nOK after blank lines | x=1",
        0,
        "OK after blank lines",
        "",
        {"x": (1.0, "", None, None, None, None)},
    ),
    ("| x=1", 0, "", "", {"x": (1.0, "", None, None, None, None)}),
    (
        "  \n\t\nOK after blank lines | x=1",
        0,
        "OK after blank lines",
        "",
        {"x": (1.0, "", None, None, None, None)},
    ),
]


@pytest.mark.parametrize(("out", "code", "msg", "long", "chans"), GUIDELINE_CASES)
def test_guideline_examples(out, code, msg, long, chans):
    res = run(out, code)
    assert res.ok and res.format == "nagios"
    assert res.status == c.NAGIOS_STATUS[code]
    assert res.message == msg
    assert res.long_text == long
    got = by_label(res)
    assert list(got) == list(chans)
    for label, (value, unit, warn, crit, lo, hi) in chans.items():
        ch = got[label]
        if value is None:
            assert ch.value is None
        else:
            assert ch.value == pytest.approx(value)
        assert ch.unit == unit and ch.unit_known
        assert (ch.warn.raw if ch.warn else None) == warn
        assert (ch.crit.raw if ch.crit else None) == crit
        assert (ch.min, ch.max) == (lo, hi)
        assert KEY_RE.match(ch.key)
    assert res.notes == () and res.channels_dropped == 0 and res.perf_skipped == 0


def test_disk_example_defaults_and_keys():
    res = run(GUIDELINE_CASES[1][0])
    assert [ch.key for ch in res.channels] == [channel_key("/"), "boot", "home", "var_log"]
    assert by_label(res)["/boot"].defaults == Thresholds(0.0, 88.0, 0.0, 93.0)


def test_line_endings_crlf_and_cr_alike():
    lf = "OK first\nlong\nlast | a=1ms\nb=2ms\n"
    for variant in (lf.replace("\n", "\r\n"), lf.replace("\n", "\r"), lf):
        res = run(variant.encode())
        assert res.message == "OK first" and res.long_text == "long\nlast"
        assert [(ch.label, ch.unit) for ch in res.channels] == [("a", "ms"), ("b", "ms")]


# --- ranges ------------------------------------------------------------------------------------

RANGE_CASES = [
    # raw, start, end, inside, (low, high): full Nagios semantics (IT.13.7)
    ("10", 0.0, 10.0, False, (0.0, 10.0)),
    ("0:10", 0.0, 10.0, False, (0.0, 10.0)),
    (":10", 0.0, 10.0, False, (0.0, 10.0)),
    ("~:10", -math.inf, 10.0, False, (None, 10.0)),
    ("10:", 10.0, math.inf, False, (10.0, None)),
    ("0:", 0.0, math.inf, False, (0.0, None)),
    ("-5:", -5.0, math.inf, False, (-5.0, None)),
    ("~:-5", -math.inf, -5.0, False, (None, -5.0)),
    ("1e3", 0.0, 1000.0, False, (0.0, 1000.0)),
    (" 10 ", 0.0, 10.0, False, (0.0, 10.0)),
    ("10:20", 10.0, 20.0, False, (10.0, 20.0)),
    ("-10:-5", -10.0, -5.0, False, (-10.0, -5.0)),
    ("0.5:1.5", 0.5, 1.5, False, (0.5, 1.5)),
    (":", 0.0, math.inf, False, (0.0, None)),
    ("~:", -math.inf, math.inf, False, (None, None)),
    ("@10:20", 10.0, 20.0, True, (None, None)),
    ("@10", 0.0, 10.0, True, (None, None)),
    ("@~:10", -math.inf, 10.0, True, (None, None)),
    ("@10:", 10.0, math.inf, True, (None, None)),
]


@pytest.mark.parametrize(("raw", "start", "end", "inside", "bounds"), RANGE_CASES)
def test_parse_range(raw, start, end, inside, bounds):
    r = parse_range(raw)
    assert r is not None
    assert (r.start, r.end, r.inside) == (start, end, inside)
    assert (r.low, r.high) == bounds
    assert r.simple == (bounds != (None, None))
    assert r.raw == raw.strip()


@pytest.mark.parametrize(
    "raw", ["abc", "@", "~", "20:10", "-5", "1:2:3", "nan", "inf", "1e999", "10::", "@@10", "~10"]
)
def test_parse_range_invalid(raw):
    with pytest.raises(ValueError):
        parse_range(raw)


@pytest.mark.parametrize("raw", ["", "   "])
def test_parse_range_absent(raw):
    assert parse_range(raw) is None


# IT.13.7 "Tests (S8-01)": one case per form, the four columns (or null) and the notes.
# (range, (min, max) or None, notes)
THRESHOLD_FORMS = [
    ("10", (0.0, 10.0), {}),
    ("0:10", (0.0, 10.0), {}),
    ("10:", (10.0, None), {}),
    ("~:10", (None, 10.0), {}),
    ("5:10", (5.0, 10.0), {}),
    ("-5:10", (-5.0, 10.0), {}),
    ("~:", None, {}),
    ("@5:10", None, {"inverted_range": 1}),
    ("@10", None, {"inverted_range": 1}),
    ("@10:", None, {"inverted_range": 1}),
    ("@~:10", None, {"inverted_range": 1}),
    ("5:3", None, {"invalid_limit": 1}),
    ("abc", None, {"invalid_limit": 1}),
]


def _expect(bounds, field):
    if bounds is None:
        return None
    lo, hi = bounds
    return Thresholds(lo, hi, None, None) if field == "warn" else Thresholds(None, None, lo, hi)


@pytest.mark.parametrize(("rng", "bounds", "notes"), THRESHOLD_FORMS)
@pytest.mark.parametrize("field", ["warn", "crit"])
def test_nagios_threshold_forms(rng, bounds, notes, field):
    perf = f"x=5;{rng}" if field == "warn" else f"x=5;;{rng}"
    res = run("m | " + perf, 1)
    (ch,) = res.channels
    assert ch.value == 5.0 and res.status == "warning"  # the value is kept whatever the range
    assert ch.defaults == _expect(bounds, field)
    assert note_counts(res) == notes
    # the range text as written is exposed for display unless it could not be read
    readable = "invalid_limit" not in notes
    assert ch.ranges == {
        "warn": rng if field == "warn" and readable else None,
        "crit": rng if field == "crit" and readable else None,
    }


JSON_FORMS = [
    # (JSON warn value, (min, max) or None, notes)
    ("10", (0.0, 10.0), {}),
    ("-1", None, {"invalid_limit": 1}),
    ('"5:10"', (5.0, 10.0), {}),
    ("2.5", (0.0, 2.5), {}),
    ('"@5:10"', None, {"inverted_range": 1}),
    ('"~:"', None, {}),
]


@pytest.mark.parametrize(("warn", "bounds", "notes"), JSON_FORMS)
@pytest.mark.parametrize("field", ["warn", "crit"])
def test_json_threshold_forms(warn, bounds, notes, field):
    res = run(f'{{"status": "up", "channels": [{{"key": "x", "value": 5, "{field}": {warn}}}]}}')
    (ch,) = res.channels
    assert ch.value == 5.0 and ch.defaults == _expect(bounds, field)
    assert note_counts(res) == notes


def test_both_limits_mapped_together():
    (ch,) = run("m | x=5;10;5:20").channels
    assert ch.defaults == Thresholds(0.0, 10.0, 5.0, 20.0)
    assert ch.ranges == {"warn": "10", "crit": "5:20"}


@pytest.mark.parametrize(
    ("value", "warn", "crit", "status"),
    [
        (-1.0, "10", "", "warning"),  # IT.13.7: N = outside 0..N, so -1 alerts
        (5.0, "10", "", "up"),
        (11.0, "10", "", "warning"),
        (25.0, "10", "20", "down"),
        (-1.0, "10", "~:20", "warning"),
        (3.0, "5:10", "", "warning"),
        (3.0, "@1:5", "", "up"),  # inverted: not applied
        (None, "10", "", "unknown"),
    ],
)
def test_default_thresholds_status(value, warn, crit, status):
    v = "U" if value is None else repr(value)
    (ch,) = run(f"m | x={v};{warn};{crit}").channels
    assert threshold_status(ch.value, ch.defaults) == status


@pytest.mark.parametrize("code", [0, 1, 2, 3])
def test_inverted_range_keeps_the_script_status(code):
    """Network lead: an @ range is not applied, a visible note, never `unknown` / 422; the
    status still comes from the exit code."""
    res = run("CRITICAL - in band | x=7;@5:10;@8:9", code)
    assert res.ok and res.status == c.NAGIOS_STATUS[code]
    assert note_counts(res) == {"inverted_range": 2}
    (note,) = res.notes
    assert note.message_l10n == {
        "en": "2 ranges alerting inside a band not applied",
        "he": "2 טווחים שמתריעים בתוך תחום לא הוחלו",
    }
    (ch,) = res.channels
    assert ch.defaults is None and ch.ranges == {"warn": "@5:10", "crit": "@8:9"}


def test_inverted_range_exit_2_is_down():
    res = run("CRITICAL | x=7;@5:10", 2)
    assert res.status == "down" and note_counts(res) == {"inverted_range": 1}
    assert res.notes[0].message_l10n["en"] == "1 range alerting inside a band not applied"


def test_range_text_capped_at_64():
    rng = "1" * 70
    (ch,) = run(f"m | x=5;{rng}").channels
    assert ch.ranges["warn"] == "1" * 64 and ch.warn is not None and ch.warn.raw == rng


def test_non_simple_range_kept_as_text():
    (ch,) = run("m | x=5;10:20;@30:40").channels
    assert ch.defaults == Thresholds(10.0, 20.0, None, None)
    assert ch.warn == Range("10:20", 10.0, 20.0, False, True, 10.0, 20.0)
    assert ch.crit is not None and ch.crit.raw == "@30:40" and ch.crit.inside


# --- invalid perf data: every value counted ------------------------------------------------------


@pytest.mark.parametrize(
    ("perf", "labels", "notes"),
    [
        ("=5", [], {"invalid_value": 1}),
        ("novalue", [], {"invalid_value": 1}),
        ("x=", [], {"invalid_value": 1}),
        ("x=abc", [], {"invalid_value": 1}),
        ("x=5 9 y=2", ["x", "y"], {"invalid_value": 1}),
        ("x=5zz9", [], {"invalid_value": 1}),
        ("x=1,5", [], {"invalid_value": 1}),
        ("x=5 ms", ["x"], {"invalid_value": 1}),
        ("''=5", [], {"invalid_value": 1}),
        ("'\x01'=5", [], {"invalid_value": 1}),
        ("'unterminated=5 y=1", [], {"invalid_value": 1}),
        ("'quoted'x=5 y=1", ["y"], {"invalid_value": 1}),
        ("x=5;abc;1:0;z;q", ["x"], {"invalid_limit": 4}),
        ("x=5;;;nan;inf", ["x"], {"invalid_limit": 2}),
        ("x=NaN y=-inf z=Infinity w=1e999", ["x", "y", "z", "w"], {"non_finite": 4}),
        ("x=1 x=2 y=3", ["x", "y"], {"duplicate_label": 1}),
        ("x=5;1;2;0;10;extra;fields", ["x"], {}),
        ("a=1 =2 b=x c=3", ["a", "c"], {"invalid_value": 2}),
    ],
)
def test_invalid_perf_items_are_counted(perf, labels, notes):
    res = run("m | " + perf)
    assert res.ok
    assert [ch.label for ch in res.channels] == labels
    assert note_counts(res) == notes
    assert res.perf_skipped == notes.get("invalid_value", 0)
    for n in res.notes:
        assert n.message_l10n["en"] and HEBREW.search(n.message_l10n["he"])


def test_not_understood_note_text():
    res = run("m | =1 =2")
    assert res.notes[0].message_l10n == {
        "en": "2 performance values not understood",
        "he": "2 ערכי ביצועים לא הובנו",
    }


def test_non_finite_and_undefined_values_are_none():
    res = run("m | a=NaN b=U c=1e999 d=-1e999ms e=-0")
    assert [ch.value for ch in res.channels] == [None, None, None, None, 0.0]
    assert by_label(res)["d"].unit == "ms"
    assert note_counts(res) == {"non_finite": 3}


@pytest.mark.parametrize(
    "out",
    [
        "m | x=5" + "u" * 17 + " y=1",
        '{"status": "up", "channels": [{"key": "x", "value": 5, '
        '"unit": "' + "u" * 17 + '"}, {"key": "y", "value": 1}]}',
    ],
)
def test_unit_over_16_characters_not_understood(out):
    res = run(out)
    assert [ch.key for ch in res.channels] == ["y"] and note_counts(res) == {"invalid_value": 1}


def test_unit_of_16_characters_kept():
    (ch,) = run("m | x=5" + "u" * 16).channels
    assert ch.unit == "u" * 16 and not ch.unit_known


def test_unknown_unit_kept_as_written():
    (ch,) = run("m | x=5furlongs").channels
    assert (ch.unit, ch.unit_known, ch.value) == ("furlongs", False, 5.0)


@pytest.mark.parametrize(
    ("unit", "canon"), [("kb", "KB"), ("Mb", "MB"), ("MS", "ms"), ("µs", "us"), ("C", "#")]
)
def test_unit_spelling_normalised(unit, canon):
    (ch,) = run(f"m | x=5{unit}").channels
    assert (ch.unit, ch.unit_known) == (canon, True)


def test_first_value_of_a_repeated_label_wins():
    res = run("m | x=1 x=2")
    assert [(ch.label, ch.value) for ch in res.channels] == [("x", 1.0)]


# --- channel keys ------------------------------------------------------------------------------

KEY_CASES = [
    ("rta", "rta"),
    ("Resp Time", "resp_time"),
    ("/var/log", "var_log"),
    ("C:\\ Used Space", "c_used_space"),
    ("1st", "1st"),
    ("__x__", "x"),
    ("Café-Größe", "cafe_groe"),
    ("load.1-min", "load_1_min"),
    ("a" * 70, "a" * 64),
    ("a" * 63 + "-b", "a" * 63),
]


@pytest.mark.parametrize(("label", "key"), KEY_CASES)
def test_channel_key(label, key):
    assert channel_key(label) == key
    assert KEY_RE.match(key)


@pytest.mark.parametrize("label", ["/", "זמן תגובה", "%%%", "日本"])
def test_channel_key_without_ascii_is_a_stable_hash(label):
    k = channel_key(label)
    assert re.fullmatch(r"c_[0-9a-f]{8}", k)
    assert channel_key(label) == k
    assert channel_key(label + "x") != k


def _hashed(base: str, label: str) -> str:
    import hashlib

    return base[:55].rstrip("_") + "_" + hashlib.sha256(label.encode()).hexdigest()[:8]


@pytest.mark.parametrize("order", [("'a b'=1", "a-b=2"), ("a-b=2", "'a b'=1")])
def test_colliding_labels_same_keys_in_either_order(order):
    res = run("m | " + " ".join(order))
    keys = {ch.key: ch.label for ch in res.channels}
    # sorted label order: "a b" < "a-b", so "a b" gets the base key whatever the output order
    assert keys == {"a_b": "a b", _hashed("a_b", "a-b"): "a-b"}
    assert res.labels == keys


def test_long_colliding_labels():
    a, b = "z" * 70, "z" * 66
    res = run(f"m | {a}=1 {b}=2")
    keys = {ch.label: ch.key for ch in res.channels}
    assert keys == {b: "z" * 64, a: _hashed("z" * 64, a)}
    assert all(KEY_RE.match(k) and len(k) <= 64 for k in keys.values())


def test_later_label_never_takes_an_existing_key():
    known = {"a_b": "a b"}
    res = run("m | a-b=2", known_keys=known)  # "a b" not reported this run
    assert [ch.key for ch in res.channels] == [_hashed("a_b", "a-b")]
    assert res.labels == {"a_b": "a b", _hashed("a_b", "a-b"): "a-b"}
    again = run("m | 'a b'=1 a-b=2", known_keys=res.labels)
    assert {ch.key: ch.label for ch in again.channels} == res.labels
    assert again.labels == res.labels


def test_known_label_keeps_its_key_even_if_not_its_base():
    res = run("m | rta=1", known_keys={"legacy_key": "rta"})
    assert [ch.key for ch in res.channels] == ["legacy_key"]


def test_new_label_whose_hashed_key_is_taken():
    base = "a_b"
    known = {base: "x", _hashed(base, "a-b"): "y"}
    res = run("m | a-b=1", known_keys=known)
    (ch,) = res.channels
    assert ch.key not in known and KEY_RE.match(ch.key)
    assert ch.key == run("m | a-b=1", known_keys=known).channels[0].key


def test_assign_keys_direct():
    keys, dropped = assign_keys(["b", "a", "c"], {"k_c": "c"}, 2)
    assert keys == {"k_c": "c", "a": "a"} and dropped == 1


def test_failure_returns_known_labels_unchanged():
    known = {"a": "a"}
    res = run("garbage", 9, known_keys=known)
    assert res.labels == known and res.labels is not known


# --- the channel cap ---------------------------------------------------------------------------


def perf(n: int, start: int = 0) -> str:
    return " ".join(f"v{i}={i}" for i in range(start, start + n))


@pytest.mark.parametrize(
    ("n", "cap", "kept", "dropped"),
    [(5, 10, 5, 0), (10, 10, 10, 0), (11, 10, 10, 1), (60, 50, 50, 10), (3, 1, 1, 2), (4, 0, 0, 4)],
)
def test_channel_cap(n, cap, kept, dropped):
    res = run("m | " + perf(n), max_channels=cap)
    assert len(res.channels) == kept and res.channels_dropped == dropped
    notes = {x.code: x for x in res.notes}
    if dropped:
        note = notes["channel_limit"]
        assert note.count == dropped
        assert note.message_l10n["en"].startswith(f"{dropped} value")
        assert "custom_scripts_max_channels" in note.message_l10n["en"]
        assert "custom_scripts_max_channels" in note.message_l10n["he"]
        assert HEBREW.search(note.message_l10n["he"])
    else:
        assert "channel_limit" not in notes


def test_channel_limit_note_texts():
    one = run("m | a=1 b=2", max_channels=1).notes[0].message_l10n
    assert one == {
        "en": "1 value not stored: channel limit (custom_scripts_max_channels)",
        "he": "ערך אחד לא נשמר: מגבלת הערוצים (custom_scripts_max_channels)",
    }
    many = run("m | a=1 b=2 c=3", max_channels=1).notes[0].message_l10n
    assert many == {
        "en": "2 values not stored: channel limit (custom_scripts_max_channels)",
        "he": "2 ערכים לא נשמרו: מגבלת הערוצים (custom_scripts_max_channels)",
    }


def test_known_labels_always_kept_new_ones_capped_in_sorted_order():
    known = {"v7": "v7", "v8": "v8", "v9": "v9"}  # {key: label}
    res = run("m | v5=5 v0=0 v1=1 v7=7 v8=8 v9=9", max_channels=5, known_keys=known)
    # new labels sorted: v0, v1 fit; v5 does not
    assert [ch.key for ch in res.channels] == ["v0", "v1", "v7", "v8", "v9"]
    assert res.channels_dropped == 1 and note_counts(res) == {"channel_limit": 1}
    assert res.labels == {**known, "v0": "v0", "v1": "v1"}


def test_known_labels_over_a_lowered_cap_still_kept():
    known = {"v0": "v0", "v1": "v1", "v2": "v2"}
    res = run("m | " + perf(3), max_channels=1, known_keys=known)
    assert [ch.key for ch in res.channels] == ["v0", "v1", "v2"] and res.channels_dropped == 0


def test_cap_is_a_parameter_not_a_constant():
    out = "m | " + perf(500)
    counts = [len(run(out, max_channels=n).channels) for n in (1, 50, 499, 500, 501)]
    assert counts == [1, 50, 499, 500, 500]


# --- JSON --------------------------------------------------------------------------------------

JSON_OK = [
    ('{"status": "up"}', "up", "", []),
    ('{"status": "down", "message": "disk full"}', "down", "disk full", []),
    ('{"status":"unknown","message":null,"channels":null}', "unknown", "", []),
    (
        '{"status": "warning", "message": "slow", "channels": [{"key": "Resp Time", '
        '"value": 1.5, "unit": "ms"}, {"key": "count", "value": 3}, {"key": "n", "value": null}]}',
        "warning",
        "slow",
        [("resp_time", 1.5, "ms"), ("count", 3.0, ""), ("n", None, "")],
    ),
    (
        '  \n{"status": "up", "extra": {"ignored": true}, "channels": '
        '[{"key": "x", "value": -2.5e-3, "unit": "s", "min": "ignored", "foo": 1}]}\n\n',
        "up",
        "",
        [("x", -0.0025, "s")],
    ),
    (
        '{"status": "up", "channels": [{"key": "q", "value": 7, "unit": "queue items"}]}',
        "up",
        "",
        [("q", 7.0, "queue items")],
    ),
]


@pytest.mark.parametrize(("out", "status", "msg", "chans"), JSON_OK)
@pytest.mark.parametrize("fmt", ["auto", "json"])
def test_json_contract(out, status, msg, chans, fmt):
    res = run(out, 0, fmt=fmt)
    assert res.ok and res.format == "json"
    assert res.status == res.script_status == status
    assert res.message == msg
    assert [(ch.key, ch.value, ch.unit) for ch in res.channels] == chans
    assert res.notes == ()


@pytest.mark.parametrize("code", [0, 1, 2, 3])
def test_json_status_wins_over_exit_code_in_range(code):
    res = run('{"status": "down", "message": "m"}', code)
    assert res.ok and res.status == "down" and res.exit_code == code


def test_json_message_lines_and_limits():
    out = (
        '{"status": "warning", "message": "line1\\nline2\\r\\nline3", "channels": ['
        '{"key": "a", "value": 5, "warn": 10, "crit": "20"},'
        '{"key": "b", "value": 5, "warn": "@1:2", "crit": 2.5},'
        '{"key": "c", "value": 5, "warn": "x", "crit": 1e999}]}'
    )
    res = run(out)
    assert res.message == "line1" and res.long_text == "line2\nline3"
    a, b, cc = res.channels
    assert a.defaults == Thresholds(0.0, 10.0, 0.0, 20.0)
    assert b.warn is not None and b.warn.inside and b.defaults == Thresholds(None, None, 0.0, 2.5)
    assert (cc.warn, cc.crit, cc.defaults) == (None, None, None)
    assert note_counts(res) == {"invalid_limit": 2, "inverted_range": 1}


@pytest.mark.parametrize(
    ("channels", "kept", "notes"),
    [
        (
            '[{"key": "a", "value": NaN}, {"key": "b", "value": -Infinity}]',
            ["a", "b"],
            {"non_finite": 2},
        ),
        ('[{"key": "a", "value": 1' + "0" * 400 + "}]", ["a"], {"non_finite": 1}),
        ('[{"key": "a", "value": 1}, {"key": "a", "value": 2}]', ["a"], {"duplicate_label": 1}),
    ],
)
def test_json_values_counted(channels, kept, notes):
    res = run('{"status": "up", "channels": ' + channels + "}")
    assert res.ok and [ch.key for ch in res.channels] == kept
    assert note_counts(res) == notes


def test_json_channel_cap():
    chans = ",".join(f'{{"key": "k{i}", "value": {i}}}' for i in range(8))
    res = run('{"status": "up", "channels": [' + chans + "]}", max_channels=3)
    assert len(res.channels) == 3 and res.channels_dropped == 5
    assert res.notes[0].code == "channel_limit" and res.notes[0].count == 5


def _ch(body: str) -> str:
    return '{"status": "up", "channels": [' + body + "]}"


@pytest.mark.parametrize(
    ("out", "detail"),
    [
        ("not json", "not_json"),
        ('{"status": "up"', "not_json"),
        ("[1, 2]", "not_object"),
        ('"up"', "not_object"),
        ('{"message": "x"}', "status_missing"),
        ('{"status": "ok"}', "status_invalid"),
        ('{"status": "UP"}', "status_invalid"),
        ('{"status": 0}', "status_invalid"),
        ('{"status": "up", "message": 5}', "message_invalid"),
        ('{"status": "up", "channels": {}}', "channels_invalid"),
        (_ch("1"), "channel_not_object"),
        (_ch('{"value": 1}'), "channel_key_invalid"),
        (_ch('{"key": "", "value": 1}'), "channel_key_invalid"),
        (_ch('{"key": 5, "value": 1}'), "channel_key_invalid"),
        (_ch('{"key": "a"}'), "channel_value_invalid"),
        (_ch('{"key": "a", "value": "1"}'), "channel_value_invalid"),
        (_ch('{"key": "a", "value": true}'), "channel_value_invalid"),
        (_ch('{"key": "a", "value": 1, "unit": 5}'), "channel_unit_invalid"),
        (_ch('{"key": "a", "value": 1, "warn": [1]}'), "channel_limit_invalid"),
        (_ch('{"key": "a", "value": 1, "crit": true}'), "channel_limit_invalid"),
        ("[" * 100000 + "]" * 100000, "too_deep"),  # every Python build: never parsed
        ('{"a": ' * 5000 + "1" + "}" * 5000, "too_deep"),
    ],
)
@pytest.mark.parametrize("on_failure", ["unknown", "down"])
def test_json_format_unparseable(out, detail, on_failure):
    res = run(out, 0, fmt="json", on_failure=on_failure)
    assert res.failure == c.Failure("unparseable", detail) and res.status == on_failure
    assert res.message_l10n["en"].startswith("Unparseable output (")
    assert res.message_l10n["he"].startswith("פלט שלא ניתן לפענח (")
    assert res.excerpt == out.strip()[:200]
    assert res.message_l10n["en"].endswith(": " + res.excerpt)


# --- auto detection ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("out", "fmt"),
    [
        ('{"status": "up"}', "json"),
        ('  {"status": "down", "message": "m"}  \n', "json"),
        ('{"status": "ok"}', "json"),  # a JSON contract with a wrong value → unparseable
        ('{"status": "up"} trailing', "nagios"),
        ('{"state": "up"}', "nagios"),
        ("[1]", "nagios"),
        ('OK {"status": "up"}', "nagios"),
        ('{"status": "up"', "nagios"),
        ("OK | a=1", "nagios"),
        ("", "nagios"),
    ],
)
def test_detect_format(out, fmt):
    assert detect_format(out) == fmt


# --- JSON nesting depth (custom_scripts_json_max_depth) -----------------------------------------


def _nested(depth: int) -> str:
    """A JSON contract object whose deepest point is `depth` levels (the object itself is 1)."""
    if depth == 1:
        return '{"status": "up"}'
    return '{"status": "up", "x": ' + "[" * (depth - 1) + "]" * (depth - 1) + "}"


@pytest.mark.parametrize("fmt", ["auto", "json"])
@pytest.mark.parametrize("limit", [1, 2, 64, 500])
def test_json_at_the_depth_limit_parses_and_one_more_is_too_deep(fmt, limit):
    at = run(_nested(limit), 0, fmt=fmt, json_max_depth=limit)
    assert at.ok and at.format == "json" and at.status == "up"
    over = run(_nested(limit + 1), 0, fmt=fmt, json_max_depth=limit, on_failure="down")
    assert over.failure == c.Failure("unparseable", "too_deep") and over.status == "down"
    assert over.message_l10n["en"].startswith(
        "Unparseable output (nested deeper than custom_scripts_json_max_depth)"
    )
    assert HEBREW.search(over.message_l10n["he"])
    (note,) = over.notes
    assert note.code == "json_too_deep"
    assert note.message_l10n["en"] == (
        f"JSON nested deeper than {limit} level{'s' if limit != 1 else ''}: not parsed "
        "(custom_scripts_json_max_depth)"
    )


def test_json_depth_default_is_the_setting_default():
    assert c.JSON_MAX_DEPTH_DEFAULT == 64
    assert run(_nested(64), 0).ok
    assert run(_nested(65), 0).failure == c.Failure("unparseable", "too_deep")


@pytest.mark.parametrize(
    ("text", "limit", "over"),
    [
        ("[[1]]", 2, False),
        ("[[1]]", 1, True),
        ('["[[[[[["]', 1, False),  # brackets inside a string do not count
        ('["\\"[[[[", 1]', 1, False),  # an escaped quote does not end the string
        ('{"a": {"b": [1, {"c": 2}]}}', 4, False),
        ('{"a": {"b": [1, {"c": 2}]}}', 3, True),
        ("[[[", 2, True),  # unclosed: counted as it opens
        ("]]]][[", 1, False),  # closers first: the depth goes negative, never over the limit
        ("plain text", 1, False),
    ],
)
def test_depth_scan(text, limit, over):
    assert c.json_depth_over(text, limit) is over


def test_deep_list_in_auto_mode_is_nagios_text():
    """Auto detection only takes an object as JSON: a deep list stays Nagios text, on every
    build (no parse is attempted for it)."""
    res = run("[" * 100000 + "]" * 100000, 0)
    assert res.ok and res.format == "nagios"


def test_json_max_depth_must_be_positive():
    with pytest.raises(ValueError):
        run("OK", 0, json_max_depth=0)


def test_auto_wrong_status_value_is_unparseable():
    res = run('{"status": "ok"}', 0)
    assert res.failure == c.Failure("unparseable", "status_invalid")


def test_auto_non_contract_json_falls_back_to_nagios():
    res = run('{"state": "up"}', 1)
    assert res.ok and res.format == "nagios" and res.status == "warning"
    assert res.message == '{"state": "up"}'


def test_forced_nagios_reads_json_as_text():
    res = run('{"status": "down"}', 0, fmt="nagios")
    assert res.format == "nagios" and res.status == "up" and res.message == '{"status": "down"}'


# --- empty, binary, non-UTF-8, huge -------------------------------------------------------------


@pytest.mark.parametrize("out", ["", b"", "\n\n", "  \r\n  \r\n", b"\xef\xbb\xbf"])
@pytest.mark.parametrize("code", [0, 2, 3])
@pytest.mark.parametrize("fmt", ["auto", "nagios", "json"])
def test_empty_output_is_a_failure(out, code, fmt):
    res = run(out, code, fmt=fmt)
    assert res.failure == c.Failure("no_output") and res.status == "unknown"
    assert res.message_l10n == c.NO_OUTPUT and res.excerpt == ""
    assert res.channels == () and res.exit_code == code


def test_empty_output_exit_code_outside_contract():
    res = run(b"", 4)
    assert res.failure == c.Failure("exit_code") and res.excerpt == ""
    assert res.message_l10n == {
        "en": "Exit code 4: the script contract allows 0–3",
        "he": "קוד יציאה 4: חוזה הסקריפט מתיר 0–3",
    }


@pytest.mark.parametrize(
    "out",
    [b"\x00\x01\x02\x03OK", b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR", bytes(range(128, 256)) * 4],
)
def test_binary_output_unparseable(out):
    res = run(out, 0)
    assert res.failure == c.Failure("unparseable", "binary")
    assert "binary output" in res.message_l10n["en"] and "פלט בינארי" in res.message_l10n["he"]
    assert res.excerpt is not None and "\x00" not in res.excerpt and len(res.excerpt) <= 200


def test_non_utf8_bytes_replaced_with_a_note():
    out = "שלום OK ".encode() + b"\xff\xfe-bad " + b"| t=5ms"
    res = run(out, 0)
    assert res.ok and res.message.startswith("שלום OK ") and "\ufffd" in res.message
    assert by_label(res)["t"].value == 5.0
    (note,) = res.notes
    assert note.code == "not_utf8" and note.count == 2  # one per invalid byte
    assert note.message_l10n == {
        "en": "The output is not valid UTF-8: 2 invalid bytes were replaced",
        "he": "הפלט אינו UTF-8 תקין: 2 בתים לא תקינים הוחלפו",
    }


def test_latin1_output_is_read_with_replacement():
    res = run("Température élevée | t=5".encode("latin-1"), 1)
    assert res.ok and res.status == "warning" and note_counts(res) == {"not_utf8": 3}


def test_non_utf8_note_also_on_a_failure():
    res = run(b"bad \xff", 9)
    assert res.failure == c.Failure("exit_code") and note_counts(res) == {"not_utf8": 1}


@pytest.mark.parametrize(
    "raw",
    [
        b"\xef\xbb\xbfOK | a=1",
        "\ufeffOK | a=1".encode("utf-16-le"),
        "\ufeffOK | a=1".encode("utf-16-be"),
        "OK | a=1",
    ],
)
def test_boms_and_utf16(raw):
    text, replaced = decode_output(raw)
    assert text == "OK | a=1" and replaced == 0
    res = run(raw)
    assert res.message == "OK" and [ch.key for ch in res.channels] == ["a"]


def test_huge_output():
    n = 100_000
    out = ("BIG OK | " + perf(n) + "\n" + "long line\n" * 10_000).encode()
    assert len(out) > 1_000_000
    res = run(out, 0, max_channels=50)
    assert res.ok and len(res.channels) == 50 and res.channels_dropped == n - 50
    assert res.notes[0].message_l10n["en"].startswith(f"{n - 50} values not stored")
    # the guidelines: lines after the first `|`-line pair are long text until the next `|`
    assert res.long_text.count("long line") == 10_000


def test_huge_long_text_then_perf():
    res = run("OK\n" + "long line\n" * 10_000 + "| x=1")
    assert res.long_text.count("\n") == 9_999 and [ch.key for ch in res.channels] == ["x"]


def test_huge_first_line_message_truncated():
    res = run("x" * 100_000)
    assert len(res.message) == MESSAGE_MAX_CHARS + 1 == 501 and res.message.endswith("…")
    (note,) = res.notes
    assert note.code == "message_truncated"
    assert note.message_l10n == {
        "en": "The message was shortened to 500 characters",
        "he": "ההודעה קוצרה ל-500 תווים",
    }


def test_huge_unparseable_excerpt_200():
    res = run("y" * 1_000_000, 9)
    assert res.excerpt == "y" * 200


def test_control_characters_removed_from_message_and_labels():
    res = run("\x1b[31mCRIT\x1b[0m\tdisk\x07 | 'a\x1bb'=1\nlong\x08\x7f text", 2)
    assert res.message == "[31mCRIT[0m disk" and res.long_text == "long text"
    assert res.channels[0].label == "ab"


# --- masking (NL-3) ----------------------------------------------------------------------------

SECRET = "s3cr3t-Pa55"


def masker(s: str) -> str:
    return s.replace(SECRET, "****")


@pytest.mark.parametrize(
    ("out", "code"),
    [
        (f"OK pw={SECRET} | 'l{SECRET}'=1\nlong {SECRET}", 0),
        (
            f'{{"status": "up", "message": "{SECRET}", '
            f'"channels": [{{"key": "{SECRET}", "value": 1, "unit": "{SECRET}"}}]}}',
            0,
        ),
        (f"garbage {SECRET}", 42),
        (f'{{"status": "nope", "x": "{SECRET}"}}', 0),
        ("x" * 195 + SECRET, 42),  # the secret straddles the 200-character cut
        (f"\x00binary {SECRET}", 0),
        (f"{SECRET}", 0),
    ],
)
def test_mask_applies_to_everything(out, code):
    res = run(out.encode(), code, mask=masker)
    blob = repr(res)
    assert SECRET not in blob and SECRET[:5] not in blob


def test_mask_receives_the_whole_decoded_text_once():
    seen = []

    def m(s):
        seen.append(s)
        return s

    run(b"OK\r\nmore | a=1", 0, mask=m)
    assert seen == ["OK\r\nmore | a=1"]


# --- every message: en + he --------------------------------------------------------------------


@pytest.mark.parametrize("code", sorted(c._NOTE_TEXTS))
@pytest.mark.parametrize("n", [1, 2, 1234])
def test_every_note_text_has_en_and_he(code, n):
    t = c.note_text(code, n)
    assert set(t) == {"en", "he"}
    assert t["en"] and HEBREW.search(t["he"]) and t["en"] != t["he"]
    assert "{" not in t["en"] + t["he"]
    if n != 1:
        assert str(n) in t["en"] and str(n) in t["he"]


@pytest.mark.parametrize(
    ("code", "detail", "exit_code"),
    [("signal", None, None), ("exit_code", None, 5), ("exit_code", None, None)]
    + [("no_output", None, 0)]
    + [("unparseable", d, 0) for d in sorted(c._DETAIL_TEXTS)]
    + [("unparseable", None, 0)],
)
@pytest.mark.parametrize("excerpt", ["", "out"])
def test_every_failure_text_has_en_and_he(code, detail, exit_code, excerpt):
    t = c.failure_text(code, exit_code=exit_code, signal=15, detail=detail, excerpt=excerpt)
    assert set(t) == {"en", "he"} and t["en"] and HEBREW.search(t["he"])
    assert t["en"] != t["he"]
    assert t["en"].endswith(f": {excerpt}") == bool(excerpt)
    assert t["he"].endswith(f": {excerpt}") == bool(excerpt)


# --- arguments and result ----------------------------------------------------------------------


@pytest.mark.parametrize("kw", [{"max_channels": -1}, {"fmt": "xml"}, {"on_failure": "paused"}])
def test_invalid_arguments(kw):
    with pytest.raises(ValueError):
        run("OK", 0, **kw)


def test_str_and_bytes_give_the_same_result():
    out = "OK – ✓ | 'זמן'=5ms;10;20 x=1\nlong"
    assert run(out, 1) == run(out.encode(), 1)


def test_result_is_frozen():
    res = run("OK")
    with pytest.raises(AttributeError):
        res.status = "down"  # type: ignore[misc]


def test_module_is_pure():
    """Standard library only, no I/O: nothing from netmon or third parties, no open()."""
    import ast
    import sys
    from pathlib import Path

    tree = ast.parse(Path(c.__file__).read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "open"
    roots.discard("__future__")
    assert roots <= set(sys.stdlib_module_names), roots
    assert not roots & {"os", "io", "pathlib", "subprocess", "socket", "sqlalchemy"}
