"""[infra-S1] S1-Q0 — rewrite vSphere ``AboutInfo`` values in SOAP / saved-model XML (stdlib only).

vcsim (govmomi v0.56.2) reports ``about.version`` 6.5.0 whatever ``-api-version`` says, and its ESXi hosts report
8.0.2. The per-version models (``models/versions.json``) and the shim's ``--about`` option change the version strings
here — only the strings; the API behaviour stays vcsim's.

An ``AboutInfo`` is recognised by its fixed field order (name, fullName, vendor, version, build, …, apiType,
apiVersion, licenseProductName, licenseProductVersion), so it is found whatever its enclosing element is called
(``<about>`` in the service content, ``<product>`` in a host's config, ``<val xsi:type="AboutInfo">`` in a property
update, ``<returnval>`` of a Fetch). ``apiType`` selects the value set: ``VirtualCenter`` → ``vc``, ``HostAgent`` →
``esxi``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
VERSIONS_FILE = HERE / "models" / "versions.json"

_WS = r"\s*"
_ABOUT_RE = re.compile(
    r"(?P<a><fullName>)(?P<fullName>[^<]*)(?P<b></fullName>"
    + _WS
    + r"<vendor>[^<]*</vendor>"
    + _WS
    + r"<version>)"
    r"(?P<version>[^<]*)(?P<c></version>" + _WS + r"<build>)(?P<build>[^<]*)(?P<d></build>"
    r"(?:"
    + _WS
    + r"<localeVersion>[^<]*</localeVersion>)?(?:"
    + _WS
    + r"<localeBuild>[^<]*</localeBuild>)?"
    r"(?:"
    + _WS
    + r"<osType>[^<]*</osType>)?(?:"
    + _WS
    + r"<productLineId>[^<]*</productLineId>)?"
    + _WS
    + r"<apiType>)(?P<apiType>VirtualCenter|HostAgent)(?P<e></apiType>"
    + _WS
    + r"<apiVersion>)(?P<apiVersion>[^<]*)(?P<f></apiVersion>)"
    r"(?:(?P<g>"
    + _WS
    + r"(?:<instanceUuid>[^<]*</instanceUuid>"
    + _WS
    + r")?<licenseProductName>[^<]*</licenseProductName>"
    + _WS
    + r"<licenseProductVersion>)(?P<licenseProductVersion>[^<]*)(?P<h></licenseProductVersion>))?"
)

FIELDS = ("fullName", "version", "build", "apiVersion", "licenseProductVersion")

# A host's product read as a leaf property path (WaitForUpdatesEx / RetrieveProperties of e.g.
# ``summary.config.product.version``): only the string travels, so it is matched by the property name.
_LEAF_RE = re.compile(
    r"(?P<a><name>(?:summary\.config\.product|config\.product)\.(?P<field>"
    + "|".join(FIELDS)
    + r")</name>\s*(?:<op>[^<]*</op>\s*)?<val\b[^>]*>)(?P<value>[^<]*)(?P<b></val>)"
)
_SERVICE_VERSION_RE = re.compile(r"(<name>urn:vim25</name>\s*<version>)([^<]*)(</version>)")


def load_versions() -> dict[str, dict]:
    data = json.loads(VERSIONS_FILE.read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if not k.startswith("_")}


def values_for(version: str) -> dict[str, dict[str, str]]:
    """``{"vc": {...}, "esxi": {...}}`` for a version key of versions.json."""
    versions = load_versions()
    if version not in versions:
        raise KeyError(f"unknown model version {version!r}; known: {', '.join(sorted(versions))}")
    entry = versions[version]
    return {"vc": entry["vc"], "esxi": entry["esxi"]}


def patch(text: str, values: dict[str, dict[str, str]]) -> tuple[str, int]:
    """Rewrite every AboutInfo in ``text``; returns (new text, number of AboutInfo blocks changed)."""
    count = 0

    def repl(m: re.Match[str]) -> str:
        nonlocal count
        kind = "vc" if m.group("apiType") == "VirtualCenter" else "esxi"
        v = values.get(kind)
        if not v:
            return m.group(0)
        count += 1
        out = (
            m.group("a")
            + v.get("fullName", m.group("fullName"))
            + m.group("b")
            + v.get("version", m.group("version"))
            + m.group("c")
            + v.get("build", m.group("build"))
            + m.group("d")
            + m.group("apiType")
            + m.group("e")
            + v.get("apiVersion", m.group("apiVersion"))
            + m.group("f")
        )
        if m.group("g") is not None:
            out += (
                m.group("g")
                + v.get("licenseProductVersion", m.group("licenseProductVersion"))
                + m.group("h")
            )
        return out

    text = _ABOUT_RE.sub(repl, text)

    def leaf(m: re.Match[str]) -> str:
        nonlocal count
        v = values.get("esxi") or {}
        if m.group("field") not in v:
            return m.group(0)
        count += 1
        return m.group("a") + v[m.group("field")] + m.group("b")

    return _LEAF_RE.sub(leaf, text), count


def patch_service_versions(text: str, values: dict[str, dict[str, str]]) -> str:
    """/sdk/vimServiceVersions.xml: the vim25 version follows the patched apiVersion (pyVmomi negotiates from it).
    The priorVersions stay vcsim's (6.0, 5.5)."""
    api = (values.get("vc") or values.get("esxi") or {}).get("apiVersion")
    return (
        _SERVICE_VERSION_RE.sub(lambda m: m.group(1) + api + m.group(3), text, count=1)
        if api
        else text
    )
