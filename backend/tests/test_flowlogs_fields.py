"""[1.10.0] part 2: flow-log fields (data-model "Flow-log pure vectors")."""

from __future__ import annotations

from netmon.aws.flowlogs import fields as f


def test_parse_log_format_and_names() -> None:
    assert f.parse_log_format("${version} ${vpc-id} ${interface-id}") == [
        "version",
        "vpc-id",
        "interface-id",
    ]
    assert f.parse_log_format("version  vpc-id\tinterface-id") == [
        "version",
        "vpc-id",
        "interface-id",
    ]
    assert f.normalize_field_name("pkt_srcaddr") == "pkt-srcaddr"
    assert f.normalize_field_name("${PKT_DSTADDR}") == "pkt-dstaddr"
    assert f.to_log_format(["version", "bytes"]) == "${version} ${bytes}"


def test_required_fields() -> None:
    assert f.required_missing(f.DEFAULT_V2) == []
    assert not f.unusable(f.DEFAULT_V2)
    no_bytes = [x for x in f.DEFAULT_V2 if x != "bytes"]
    assert f.required_missing(no_bytes) == ["bytes"] and f.unusable(no_bytes)
    only_end = [x for x in f.DEFAULT_V2 if x != "start"]
    assert f.required_missing(only_end) == []
    neither = [x for x in f.DEFAULT_V2 if x not in ("start", "end")]
    assert f.required_missing(neither) == ["start|end"]


def test_field_table_versions() -> None:
    assert len(f.DEFAULT_V2) == 14 and all(f.FIELDS[n][0] == 2 for n in f.DEFAULT_V2)
    assert f.FIELDS["vpc-id"][0] == 3 and f.FIELDS["region"][0] == 4
    assert f.FIELDS["flow-direction"][0] == 5 and f.FIELDS["traffic-path"][0] == 5
    assert f.valid_name("pkt-src-aws-service") and not f.valid_name("Bad Name")
