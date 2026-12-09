# ruff: noqa: E501 - long literal config lines / vectors
"""[1.8.1] Context-aware config backup masking (netmon.configbackup.masking): block-scoped line
rules, keys-as-secrets under a parent key (indented JSON / YAML), multi-line values, fail-closed
cases, adversarial input, determinism / idempotence, the per-driver fixtures (all SYNTHETIC, see
tests/fixtures/configbackup/README.md) and the equivalence that the stored-version re-masking
relies on: re-masking what 1.8.0 stored == masking the raw output with the 1.8.1 rules."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from netmon.configbackup import drivers, masking, normalize
from netmon.configbackup.masking import MASK

LIB = drivers.library()
D = LIB.drivers
FIX = Path(__file__).resolve().parent / "fixtures" / "configbackup"
MARK = "XSECRETX"
RULES_180: dict[str, list[str]] = json.loads((FIX / "rules_180.json").read_text())
FIXTURES = {
    p.stem: p
    for p in sorted(FIX.iterdir())
    if p.suffix in (".txt", ".json", ".yaml") and p.name != "rules_180.json"
}
# Non-secret text that must survive masking unchanged (one or more lines per fixture).
KEEP = {
    "aruba_cx": ["hostname cx1", "router bgp 65001"],
    "checkpoint_gaia": ["set hostname gw1", "set interface eth1 ipv4-address 10.1.1.1 mask-length 24"],
    "cisco_ios": ["hostname r1", " address ipv4 10.0.0.5", " standby 2 authentication md5 key-string 7 " + MASK,
                  " ip address 10.10.0.1 255.255.255.0", "router bgp 65000"],
    "fortigate": ['    set hostname "fgt1"', '        set name "plain-not-secret"', '    edit "end"',
                  "                set ip 10.0.0.9 255.255.255.255", "MIICcertificatebodyisnotsecret",
                  'set comments "line one\nconfig system snmp community\nend"',
                  '        set public-key "ssh-ed25519 AAAApublic"'],
    "hpe_arubaos_switch": ['hostname "sw1"', '   name "users"'],
    "hpe_comware": [" sysname cw1", " ip address 10.10.0.2 255.255.255.0"],
    "lenovo_enos": ['hostname "enos-sw1"', "portchannel 53 lacp key 1000", "ntp primary-key 1",
                    'access user 1 name "backup"'],
    "mellanox_onyx": ["hostname sw-1", "interface ethernet 1/1 description uplink"],
    "mikrotik_routeros": ["set name=rb1", 'public-key="pubKEY="', "add addresses=10.0.0.0/8 name="],
    "nvidia_cumulus": ["      hostname: leaf01", "        type: swp", "                remote-as: external",
                       "            access:\n              any: {}"],
    "sonic": ['"hostname": "sonic-1"', '"Location": "lab rack 3"', '"TYPE": "RO"', '"primary_ckn": "6162636465666768"',
              '"bind_dn": "cn=netmon"'],
}  # fmt: skip


def norm(driver_id: str, raw: str) -> normalize.NormalizedConfig:
    d = D[driver_id]
    return normalize.normalize([(d.commands[0].command, raw)], d)


def masker(**kw: Any) -> masking.Masker:
    return masking.Masker(**kw)


def lines_of(text: str) -> list[str]:
    return text.split("\n")


FGT_BLOCKS = masking.BlockSpec(
    "nested",
    r"^\s*config\s+(\S.*?)\s*$",
    r"^\s*end\s*$",
    '"',
    (
        masking.BlockRule(
            ("system snmp community",), r'^\s*set name (?:"((?:[^"\\]|\\.)*)"?|([^\s"]\S*))\s*$'
        ),
    ),
)


# ------------------------------------------------------------------ fixtures per driver
def test_every_driver_has_a_fixture() -> None:
    assert set(FIXTURES) == set(D), "add a synthetic fixture for every shipped driver"


@pytest.mark.parametrize("driver_id", sorted(FIXTURES))
def test_fixture_secrets_masked_and_rest_intact(driver_id: str) -> None:
    raw = FIXTURES[driver_id].read_text()
    assert MARK in raw
    n = norm(driver_id, raw)
    leaked = [x for x in n.text.splitlines() if MARK in x]
    assert not leaked, f"{driver_id}: secret left in clear: {leaked}"
    assert n.notes == (), n.notes  # the fixtures are well formed: no fail-closed note
    for keep in KEEP[driver_id]:
        assert keep in n.text, f"{driver_id}: lost non-secret text {keep!r}"
    # the number of secrets masked: every marker occurrence became (part of) a placeholder
    assert n.text.count(MASK) >= 1
    plain = normalize.normalize([(D[driver_id].commands[0].command, raw)], D[driver_id], mask=False)
    assert MARK in plain.text  # masking off keeps everything (the administrator's choice)


@pytest.mark.parametrize("driver_id", sorted(FIXTURES))
def test_fixture_hash_stable_and_idempotent(driver_id: str) -> None:
    raw = FIXTURES[driver_id].read_text()
    a, b = norm(driver_id, raw), norm(driver_id, raw)
    assert a.text == b.text and a.sha256 == b.sha256
    again = normalize.remask(a.text, D[driver_id])
    assert again.text == a.text and again.sha256 == a.sha256
    # CRLF and a trailing prompt-less blank tail give the same text
    crlf = norm(driver_id, raw.replace("\n", "\r\n") + "\r\n\r\n")
    assert crlf.sha256 == a.sha256


@pytest.mark.parametrize("driver_id", sorted(FIXTURES))
def test_non_secret_change_stays_visible(driver_id: str) -> None:
    raw = FIXTURES[driver_id].read_text()
    marker_line = KEEP[driver_id][0]
    changed = raw.replace(marker_line.strip(), marker_line.strip() + "x", 1)
    assert changed != raw
    assert norm(driver_id, changed).sha256 != norm(driver_id, raw).sha256


def _old_mask_line(line: str, rules: list[re.Pattern[str]]) -> str:
    """1.8.0 `mask_line`: group 1 of every match on the original line, union replaced once."""
    spans = []
    for rx in rules:
        for m in rx.finditer(line):
            if m.lastindex is None or m.start(1) < 0 or m.end(1) <= m.start(1):
                continue
            spans.append((m.start(1), m.end(1)))
    if not spans:
        return line
    spans.sort()
    out, pos = [], 0
    a0, b0 = spans[0]
    for a, b in spans[1:]:
        if a <= b0:
            b0 = max(b0, b)
            continue
        out += [line[pos:a0], MASK]
        pos, a0, b0 = b0, a, b
    out += [line[pos:a0], MASK, line[b0:]]
    return "".join(out)


def stored_by_180(driver_id: str, raw: str) -> str:
    d = D[driver_id]
    lines = normalize.normalize_output(
        raw, d.commands[0].command, prompt=d.prompt, ignore_lines=d.ignore_lines, mask=False
    )
    rules = [re.compile(p) for p in RULES_180[driver_id]]
    out = [_old_mask_line(x, rules) for x in lines]
    return "\n".join(out) + "\n"


@pytest.mark.parametrize("driver_id", sorted(RULES_180))
def test_remask_of_180_storage_equals_181_masking(driver_id: str) -> None:
    """The first backup after the upgrade compares against the re-masked latest version: they
    must be equal, or every device would get a spurious "configuration changed" version."""
    raw = FIXTURES[driver_id].read_text()
    old = stored_by_180(driver_id, raw)
    new = norm(driver_id, raw)
    re_masked = normalize.remask(old, D[driver_id])
    assert re_masked.text == new.text
    assert re_masked.sha256 == new.sha256
    assert MARK not in re_masked.text


def test_180_storage_leaked_what_181_masks() -> None:
    """The defect: what 1.8.0 stored in clear for FortiGate (community, private keys)."""
    old = stored_by_180("fortigate", FIXTURES["fortigate"].read_text())
    assert 'set name "XSECRETXc1"' in old and "XSECRETXpem2" in old and "XSECRETXssh1" in old
    assert "XSECRETXc1" not in normalize.remask(old, D["fortigate"]).text


# ------------------------------------------------------------------ (a) block-scoped rules
def test_block_rule_only_inside_its_block() -> None:
    m = masker(blocks=FGT_BLOCKS)
    src = [
        "config system snmp community",
        "    edit 1",
        '        set name "pub"',
        "        config hosts",
        "            edit 1",
        '                set name "host-not-secret"',
        "            next",
        "        end",
        '        set name "again"',
        "    next",
        "end",
        "config user group",
        '    set name "grp"',
        "end",
    ]
    out, notes = m.mask(src)
    assert out[2] == f'        set name "{MASK}"'
    assert out[5] == '                set name "host-not-secret"'  # nested child block
    assert out[8] == f'        set name "{MASK}"'  # back in the community block
    assert out[12] == '    set name "grp"'
    assert notes == ()


def test_block_secret_with_quotes_braces_end_and_block_start_text() -> None:
    m = masker(blocks=FGT_BLOCKS)
    src = [
        "config system snmp community",
        '    set name "a\\"b{c}end"',
        '    set name "end"',
        '    set name "config system global"',
        "end",
        'set name "outside"',
    ]
    out, notes = m.mask(src)
    assert out[1:4] == [f'    set name "{MASK}"'] * 3
    assert out[5] == 'set name "outside"' and notes == ()


def test_structure_lines_inside_a_multiline_string_are_not_structure() -> None:
    m = masker(blocks=FGT_BLOCKS)
    src = [
        "config system snmp community",
        '    set comments "text',
        "end",
        "config user group",
        '    still in the string"',
        '    set name "pub"',
        "end",
        'set name "outside"',
    ]
    out, notes = m.mask(src)
    assert out[5] == f'    set name "{MASK}"'  # still inside the community block
    assert out[7] == 'set name "outside"' and notes == ()


def test_secret_opening_a_string_masks_its_continuation() -> None:
    m = masker(blocks=FGT_BLOCKS)
    out, notes = m.mask(
        ["config system snmp community", '    set name "pub', 'lic"', "end", 'set name "x"']
    )
    assert out[1] == f'    set name "{MASK}' and out[2] == f'{MASK}"'
    assert out[4] == 'set name "x"' and notes == ()


def test_unbalanced_end_fails_closed() -> None:
    m = masker(blocks=FGT_BLOCKS)
    out, notes = m.mask(["end", 'set name "anything"', "config user group", 'set name "g"', "end"])
    assert out[1] == f'set name "{MASK}"' and out[3] == f'set name "{MASK}"'
    assert notes == (masking.NOTE_UNBALANCED,)


def test_unclosed_block_and_string_noted() -> None:
    m = masker(blocks=FGT_BLOCKS)
    out, notes = m.mask(["config system snmp community", '    set name "pub"'])
    assert out[1] == f'    set name "{MASK}"' and notes == (masking.NOTE_UNCLOSED,)
    _, notes = m.mask(['set comments "open'])
    assert notes == (masking.NOTE_STRING,)


def test_section_style_mikrotik() -> None:
    d = D["mikrotik_routeros"]
    raw = (
        "/snmp community set [ find default=yes ] name=terse1\n"  # terse export: path on the line
        "/snmp community\nadd name=c2 \\\n    addresses=10.0.0.0/8\n"
        '/ip address\nadd comment="/snmp community" address=1.1.1.1/24 interface=e1\n'
        "/system identity\nset name=router\n"
    )
    out = normalize.normalize([("/export", raw)], d).text
    assert "terse1" not in out and "c2" not in out
    assert "set name=router" in out and 'comment="/snmp community"' in out


# ------------------------------------------------------------------ (c) multi-line values
def test_pem_private_key_any_driver_one_token() -> None:
    m = masker()
    src = ["crypto key x", "-----BEGIN RSA PRIVATE KEY-----", "MIIEsecret1", "secret2==",
           "-----END RSA PRIVATE KEY-----", "-----BEGIN CERTIFICATE-----", "MIIcert",
           "-----END CERTIFICATE-----"]  # fmt: skip
    out, notes = m.mask(src)
    assert out == ["crypto key x", "-----BEGIN RSA PRIVATE KEY-----", MASK,
                   "-----END RSA PRIVATE KEY-----", *src[5:]]  # fmt: skip
    assert notes == ()
    assert m.mask(out)[0] == out  # idempotent


def test_pem_inside_one_json_line_and_two_on_a_line() -> None:
    m = masker()
    line = (
        '"k": "-----BEGIN PRIVATE KEY-----\\nAAA\\n-----END PRIVATE KEY-----", '
        '"j": "-----BEGIN EC PRIVATE KEY-----BBB-----END EC PRIVATE KEY-----"'
    )
    out, _ = m.mask([line])
    assert "AAA" not in out[0] and "BBB" not in out[0] and out[0].count(MASK) == 2
    assert m.mask(out)[0] == out


def test_unterminated_multiline_masks_to_the_end() -> None:
    m = masker()
    out, notes = m.mask(["a", "-----BEGIN PRIVATE KEY-----", "k1", "hostname x"])
    assert out == ["a", "-----BEGIN PRIVATE KEY-----", MASK] and notes == (masking.NOTE_MULTILINE,)
    n = norm(
        "fortigate", 'config vpn certificate local\n    set private-key "-----BEGIN X\nk\nend\n'
    )
    assert "k\n" not in n.text and masking.NOTE_MULTILINE in n.notes


def test_fortigate_private_key_quoted_escapes() -> None:
    m = D["fortigate"].masker()
    out, notes = m.mask(
        [
            '    set private-key "-----BEGIN PRIVATE KEY-----',
            'a\\"b',
            '-----END PRIVATE KEY-----"',
            "next",
        ]
    )
    assert out == [f'    set private-key "{MASK}"', "next"] and notes == ()
    out, _ = m.mask(['    set private-key ""', "next"])
    assert out == ['    set private-key ""', "next"]


# ------------------------------------------------------------------ (b) keys under a parent
SONIC = masking.StructureSpec(("SNMP_COMMUNITY",), (masking.ValuesRule(("value",), ("NTP_KEY",)),))
NVUE = D["nvidia_cumulus"].structure


def test_json_keys_under_parent() -> None:
    m = masker(structure=SONIC)
    src = json.dumps({"SNMP_COMMUNITY": {"pub\"x:y": {"TYPE": "RO"}, "b": {}}, "VLAN": {"Vlan10": {"vlanid": "10"}},
                      "NTP_KEY": {"1": {"value": "nk", "type": "md5"}}, "x": {"value": "kept"}}, indent=4).split("\n")  # fmt: skip
    out, notes = m.mask(src)
    text = "\n".join(out)
    assert "pub" not in text and '"b"' not in text and "nk" not in text
    assert '"Vlan10"' in text and '"TYPE": "RO"' in text and '"value": "kept"' in text
    assert text.count(f'"{MASK}"') == 3 and notes == ()


def test_json_tab_indented_consistent_ok_mixed_fails_closed() -> None:
    m = masker(structure=SONIC)
    src = json.dumps({"SNMP_COMMUNITY": {"pub": {"TYPE": "RO"}}, "A": {"b": 1}}, indent="\t").split(
        "\n"
    )
    out, notes = m.mask(src)
    assert "pub" not in "\n".join(out) and '"b": 1' in "\n".join(out) and notes == ()
    mixed = [
        "{",
        '    "SNMP_COMMUNITY": {',
        '\t"pub": {',
        '\t    "TYPE": "RO"',
        "\t},",
        "    }",
        "}",
    ]
    out, notes = m.mask(mixed)
    assert "pub" not in "\n".join(out) and masking.NOTE_INDENT in notes


def test_compact_json_fails_closed() -> None:
    m = masker(structure=SONIC)
    line = json.dumps(
        {"A": {"x": 1}, "SNMP_COMMUNITY": {"pub": {"TYPE": "RO"}}, "NTP_KEY": {"1": {"value": "k"}}}
    )
    out, notes = m.mask([line])
    assert (
        "pub" not in out[0] and '"value": "k"' not in out[0] and out[0].startswith('{"A": {"x": 1}')
    )
    assert notes == (masking.NOTE_INLINE,)


def test_redis_dump_key_form() -> None:
    m = masker(structure=SONIC)
    out, notes = m.mask(["{", '    "SNMP_COMMUNITY|pub": {', '        "TYPE": "RO"', "    }", "}"])
    assert out[1] == f'    "SNMP_COMMUNITY|{MASK}": {{' and notes == ()


def test_yaml_keys_values_and_inline_forms() -> None:
    m = masker(structure=NVUE)
    src = [
        "- set:",
        "    system:",
        "      snmp-server:",
        "        readonly-community:",
        "          'pub:lic':",
        "            access:",
        "              any: {}",
        "          other: {}",
        "        readonly-community-v6:",
        "        - listed",  # sequence at the indentation of its key
        "        trap-destination:",
        "          1.2.3.4: {community-password: {tc: {}}}",
        "      aaa:",
        "        user:",
        "          u:",
        "            password: |",
        "              line1",
        "              line2",
        "            role: admin",
        "      readonly-community: inlinecomm",
    ]
    out, notes = m.mask(src)
    text = "\n".join(out)
    for s in ("pub:lic", "other", "listed", "tc", "line1", "line2", "inlinecomm"):
        assert s not in text, s
    assert "            role: admin" in out and "              any: {}" in out
    assert out[4] == f"          '{MASK}':"
    assert notes == (masking.NOTE_INLINE,)  # the flow map under trap-destination
    assert m.mask(out)[0] == out


def test_yaml_flow_map_under_secret_parent() -> None:
    m = masker(structure=NVUE)
    out, notes = m.mask(
        ["system:", "  readonly-community: {public: {access: {any: {}}}}", "  x: 1"]
    )
    assert out[1] == f"  readonly-community: {MASK}" and out[2] == "  x: 1"
    assert notes == (masking.NOTE_INLINE,)


# ------------------------------------------------------------------ line rules
def test_mask_line_all_groups_and_placeholder_atomic() -> None:
    rx = [masking.compile_line_rule(r'\bkey (?:"([^"]+)|([^"\s]+))')]
    assert normalize.mask_line('key "a b" key c', rx) == f'key "{MASK}" key {MASK}'
    rx2 = [masking.compile_line_rule(r"(?:^|[^\w-])secret (\S+)")]
    assert normalize.mask_line(f"x {MASK}", rx2) == f"x {MASK}"  # never inside the placeholder
    assert normalize.mask_line(f"secret {MASK} y", rx2) == f"secret {MASK} y"


def test_shipped_rules_prefer_re2() -> None:
    """New rule types must be RE2; per-line rules use RE2 where they compile (the remaining
    Python `re` ones use bounded look-around only)."""
    for d in D.values():
        for p in d.secrets:
            if masking.compile_re2(p) is None:
                assert "(?<" in p or "(?!" in p or "(?=" in p, (d.id, p)


# ------------------------------------------------------------------ validation
BASE = yaml.safe_load(
    (drivers.resources.files("netmon.configbackup") / "drivers" / "fortigate.yaml").read_text()
)


def _with(**kw: Any) -> dict[str, Any]:
    d = dict(BASE)
    d.update(kw)
    return d


@pytest.mark.parametrize(
    "bad",
    [
        {"blocks": {"open": r"^config (.+)$", "rules": [{"inside": ["x"], "pattern": "(a)"}]}},  # nested needs close
        {"blocks": {"style": "section", "open": "^/(.+)$", "close": "^end$", "rules": [{"inside": ["x"], "pattern": "(a)"}]}},
        {"blocks": {"open": r"^config (.+)$", "close": "^end$", "rules": [{"inside": ["x"], "pattern": "(?<=a)(b)"}]}},
        {"blocks": {"open": r"^config .+$", "close": "^end$", "rules": [{"inside": ["x"], "pattern": "(a)"}]}},
        {"blocks": {"open": r"^config (.+)$", "close": "^end$", "rules": []}},
        {"blocks": {"open": r"^config (.+)$", "close": "^end$", "quote": "`", "rules": [{"inside": ["x"], "pattern": "(a)"}]}},
        {"blocks": {"open": r"^config (.+)$", "close": "^end$", "rules": [{"inside": ["a  b"], "pattern": "(a)"}]}},
        {"multiline_secrets": [{"start": "BEGIN", "end": "END"}]},  # start needs a group
        {"multiline_secrets": [{"start": "(?=x)()", "end": "END"}]},
        {"structure": {}},
        {"structure": {"keys_under": "SNMP"}},
        {"structure": {"values_of": [{"under": ["x"]}]}},
        {"structure": {"keys_under": ["a"]}, "blocks": BASE["blocks"]},
        {"secrets": ["(unclosed"]},
    ],
)  # fmt: skip
def test_validate_rejects(bad: dict[str, Any]) -> None:
    with pytest.raises(drivers.DriverError):
        drivers.validate_driver(_with(**bad), "fortigate")


def test_validate_accepts_shipped_shapes() -> None:
    d = drivers.validate_driver(_with(), "fortigate")
    assert d.blocks is not None and d.multiline_secrets and d.structure is None
    s = drivers.validate_driver(
        _with(blocks=None, structure={"keys_under": ["A"], "values_of": [{"keys": ["v"]}]}),
        "fortigate",
    )
    assert s.structure == masking.StructureSpec(("A",), (masking.ValuesRule(("v",), ()),))


# ------------------------------------------------------------------ adversarial / performance
ADVERSARIAL = [
    "password " * 200_000,  # 1.8 MB: quadratic for a backtracking `.*?` rule
    "key " * 300_000,
    '"' * 500_000,
    "{" * 500_000,
    "set name " + '"\\' * 300_000,
    "a" * 2_000_000,
    "-----BEGIN PRIVATE KEY-----" * 20_000,
    "\t" * 1000 + '"SNMP_COMMUNITY": ' + "{" * 100_000,
]


@pytest.mark.parametrize("driver_id", sorted(D))
def test_adversarial_lines_bounded(driver_id: str) -> None:
    d = D[driver_id]
    t0 = time.monotonic()
    for line in ADVERSARIAL:
        n = normalize.normalize([(d.commands[0].command, line + "\n")], d)
        assert n.text  # something stored, no exception
    assert time.monotonic() - t0 < 30, f"{driver_id}: masking took too long"


@pytest.mark.parametrize("driver_id", sorted(D))
def test_10mb_output_bounded(driver_id: str) -> None:
    d = D[driver_id]
    raw = FIXTURES[driver_id].read_text()
    big = raw * max(1, (10 << 20) // len(raw))
    t0 = time.monotonic()
    n = normalize.normalize([(d.commands[0].command, big)], d)
    dt = time.monotonic() - t0
    assert MARK not in n.text
    assert dt < 60, f"{driver_id}: {dt:.1f} s for 10 MB"


# ------------------------------------------------------------------ MASK_REV discipline
# The masking rules of every shipped driver at masking.MASK_REV. Changing a driver's rules (or the
# built-in multi-line rules) without bumping MASK_REV would leave stored versions with the old
# masking (and the first backup after the upgrade would record a spurious change): bump MASK_REV,
# then update these values. A NEW driver only needs its entry (no stored versions to re-mask).
MASK_FINGERPRINTS = {
    1: {
        "aruba_cx": "84ab573afbf11d10",
        "checkpoint_gaia": "db30a3ad0be303b9",
        "cisco_ios": "fa24b8f68eb200ac",
        "fortigate": "3dc5cf61d53a5546",
        "hpe_arubaos_switch": "7df0f57bbaadfc19",
        "hpe_comware": "10168d9f29cdf09f",
        "lenovo_enos": "f104fdfad0f40320",
        "mellanox_onyx": "e0e9d59fb73ddba8",
        "mikrotik_routeros": "a8c9ac71d99ddec9",
        "nvidia_cumulus": "9c4270074a0cca97",
        "sonic": "193f915d9fb85b92",
    }
}


def _fingerprint(d: drivers.Driver) -> str:
    import dataclasses
    import hashlib

    data = {
        "secrets": list(d.secrets),
        "blocks": dataclasses.asdict(d.blocks) if d.blocks else None,
        "multiline": [dataclasses.asdict(r) for r in d.multiline_secrets],
        "structure": dataclasses.asdict(d.structure) if d.structure else None,
        "default": [dataclasses.asdict(r) for r in masking.DEFAULT_MULTILINE],
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def test_mask_rev_follows_rule_changes() -> None:
    pinned = MASK_FINGERPRINTS[masking.MASK_REV]
    for did, d in D.items():
        assert did in pinned, f"new driver {did}: add its fingerprint {_fingerprint(d)}"
        assert _fingerprint(d) == pinned[did], (
            f"{did}: masking rules changed: bump masking.MASK_REV (stored versions are re-masked)"
        )
