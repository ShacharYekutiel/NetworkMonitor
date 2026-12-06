#!/usr/bin/env python3
# NetworkMonitor script fixture (S8-Q0): echoes its secret plain, base64, URL-encoded and
# JSON-escaped (for masking, NL-3 / NL-7, IT.13.6). Tests generate the secret at runtime; never
# commit one.
# platforms:       posix, windows
# input:           the secret from NETMON_SECRET_MARKER, else stdin {"secrets": {"marker": "..."}};
#                  optional user from NETMON_ARG_USER or stdin {"args": {"user": "..."}} (adds the
#                  base64 of "user:secret", as HTTP Basic). NEVER argv: any argument -> refused.
#                  The secret must not contain "|", "'" or a line break (it is echoed in a quoted
#                  label).
# exit:            0; 3 when no secret is given or an argument is passed
# expect.status:   up
# expect.message:  OK - secret echo (from env|stdin): <secret>          (unmasked)
#                  OK - secret echo (from env|stdin): ********          (masked by the caller)
# expect.long:     "plain: <s>", "base64: <b64>", "url: <%-encoded>", "json: <JSON-escaped>",
#                  ["basic: <b64 of user:s>"]; stderr: "stderr: <s>" and "stderr base64: <b64>"
# expect.channels: label_<...> (label "label <secret>") = 1; echoed = number of encodings printed.
#                  Masked: the key is "label" and no channel key or label holds the secret.
# expect.failure:  none
# expect.notes:    none
# Refusals: argv given -> unknown "UNKNOWN - the secret echoer takes no arguments (secrets never
#           in argv)"; no secret -> unknown "UNKNOWN - no secret given (NETMON_SECRET_MARKER or
#           stdin)".
import base64
import json
import os
import sys
import urllib.parse


def emit(stream, text):
    stream.buffer.write(text.encode("utf-8"))
    stream.flush()


if len(sys.argv) > 1:
    emit(sys.stdout, "UNKNOWN - the secret echoer takes no arguments (secrets never in argv)\n")
    sys.exit(3)

secret = os.environ.get("NETMON_SECRET_MARKER") or ""
user = os.environ.get("NETMON_ARG_USER") or ""
source = "env"
if not secret and sys.stdin is not None:
    raw = sys.stdin.buffer.read()
    try:
        doc = json.loads(raw.decode("utf-8")) if raw.strip() else {}
    except ValueError:
        doc = {}
    if isinstance(doc, dict):
        secret = str((doc.get("secrets") or {}).get("marker") or "")
        user = user or str((doc.get("args") or {}).get("user") or "")
    source = "stdin"

if not secret:
    emit(sys.stdout, "UNKNOWN - no secret given (NETMON_SECRET_MARKER or stdin)\n")
    sys.exit(3)


def b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


forms = [
    ("plain", secret),
    ("base64", b64(secret)),
    ("url", urllib.parse.quote(secret, safe="")),
    ("json", json.dumps(secret)[1:-1]),
]
if user:
    forms.append(("basic", b64(user + ":" + secret)))

label = "label " + secret.replace("'", "''")
lines = [f"OK - secret echo (from {source}): {secret} | '{label}'=1 echoed={len(forms)}"]
lines += [f"{name}: {value}" for name, value in forms]
emit(sys.stdout, "\n".join(lines) + "\n")
emit(sys.stderr, f"stderr: {secret}\nstderr base64: {b64(secret)}\n")
sys.exit(0)
