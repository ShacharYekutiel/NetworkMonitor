"""`Content-Disposition: attachment` for any file name (RFC 6266 / RFC 5987): an ASCII
`filename` fallback (non-ASCII characters, quotes and backslashes replaced by `_`), plus
`filename*=UTF-8''…` when the name is not plain ASCII. Header values must be latin-1: a raw
Hebrew name made Starlette fail with a 500."""

from __future__ import annotations

from urllib.parse import quote


def attachment(name: str) -> str:
    ascii_name = name.encode("ascii", "replace").decode("ascii").replace("?", "_")
    ascii_name = "".join(c if 32 <= ord(c) < 127 else "_" for c in ascii_name)
    ascii_name = ascii_name.replace('"', "_").replace("\\", "_")
    out = f'attachment; filename="{ascii_name}"'
    if ascii_name != name:
        out += f"; filename*=UTF-8''{quote(name, safe='')}"
    return out
