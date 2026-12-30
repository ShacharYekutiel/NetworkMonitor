"""[infra-F0] Query-kind registry (data-model § [infra-F0] Safety classes, kind registry and
deny-lists; architecture § IT.3.4).

`REGISTRY` maps a kind to its `KindSpec`: `{source, safety_class, user_authorable, field_schema,
deny_checks, executor}` (+ the session factory). It is the single place a template validator asks
"may this file use this kind, with these fields": `kind_refusal()` and `validate_query_fields()`.
F0 ships `http_get` (R1) and `synthetic` (harness only); the protocol kinds arrive with their
slices, each registered here, each importing its protocol package lazily inside its own module
([infra-S1] `vsphere`: pyVmomi only inside `netmon.infra.vsphere.client`).

Pure: no import from the database layer or the runtime (tests/test_infra_import_rules.py)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from netmon.infra import denylist
from netmon.infra.kinds import (
    event_log,
    http_get,
    ipmi_read,
    ldap_read,
    mgmt_cmdlet,
    perf_counter,
    probe,
    process,
    redfish_get,
    rest_get,
    service_state,
    sql_query,
    ssh_read,
    synthetic,
    vsphere,
    wmi_class,
    wmi_method_read,
)
from netmon.infra.kinds.base import KindFieldError, KindSpec, ValidatedFields

FILE_SOURCES = ("shipped", "user", "community")
REFERENCE_KEYS = ("ref", "args")  # the kind fields of a reference-only query
# keys of a query (or of a variant) the schema-2 loader validates itself; everything else in
# the query is the kind's fields
COMMON_QUERY_KEYS = (
    "id",
    "name",
    "description",
    "grant",  # IT-X8
    "kind",
    "interval_s",
    "timeout_s",
    "variants",
    "when",
    "verified",
    "events",  # [infra-S2] the vendor-events declaration (the loader validates it)
    "for_each",  # [infra-S3] one copy per item of an object_list param (the loader expands it)
    "each_node",  # [infra-S4] run in every member node's job (cluster templates)
    "requires_opt_in",  # [infra-S6] IT.11.11 option B: runs only while opted in
    "for_each_member",  # [infra-S6] IT.11.11 once per member server (organisation templates)
    "each_member",  # [infra-S7] IT.12.11 once per member device's host (http service templates)
    "for_each_when",  # [infra-S7] IT.12.11 only the items whose boolean field is true
)

REGISTRY: dict[str, KindSpec] = {
    "http_get": KindSpec(
        kind="http_get",
        source="http",
        safety_class="R1",
        user_authorable="yes",
        field_schema=http_get.validate_fields,
        deny_checks=(denylist.HTTP_HEADERS,),
        executor=http_get.execute,
        session_factory=http_get.HttpSession,
        describe=http_get.describe,
        grant_text=http_get.grant_text,
    ),
    "synthetic": KindSpec(
        kind="synthetic",
        source="synthetic",
        safety_class="R1",
        user_authorable="yes",
        field_schema=synthetic.validate_fields,
        deny_checks=(),
        executor=synthetic.execute,
        session_factory=synthetic.SyntheticSession,
        harness_only=True,
        grant_text=synthetic.grant_text,
    ),
    # [infra-S1] architecture § IT.6.2; pyVmomi is imported lazily (netmon.infra.vsphere.client)
    "vsphere": KindSpec(
        kind="vsphere",
        source="vsphere",
        safety_class="R1",
        user_authorable="yes",
        field_schema=vsphere.validate_fields,
        deny_checks=(denylist.VSPHERE,),
        executor=vsphere.execute,
        session_factory=vsphere.session_factory,
        describe=vsphere.describe,
        grant_text=vsphere.grant_text,
        installed=vsphere.installed,
        field_info=vsphere.FIELD_INFO,
    ),
    # [infra-S2] architecture § IT.7.2 (no package needed: httpx and the F0 TLS code)
    "rest_get": KindSpec(
        kind="rest_get",
        source="storage_api",
        safety_class="R1",
        user_authorable="yes",
        field_schema=rest_get.validate_fields,
        deny_checks=(denylist.REST,),
        executor=rest_get.execute,
        session_factory=rest_get.RestSession,
        describe=rest_get.describe,
        grant_text=rest_get.grant_text,
        field_info=rest_get.FIELD_INFO,
    ),
}
# [infra-S3] architecture § IT.8.4: six kinds over the read-only WS-Man client (source winrm)
for _m, _auth in (
    (wmi_class, "yes"),
    (perf_counter, "yes"),
    (event_log, "yes"),
    (wmi_method_read, "reference_only"),
    (service_state, "yes"),
    (process, "yes"),
):
    _k = _m.__name__.rsplit(".", 1)[-1]
    REGISTRY[_k] = KindSpec(
        kind=_k,
        source="winrm",
        safety_class="R1",
        user_authorable=_auth,  # type: ignore[arg-type]
        field_schema=_m.validate_fields,
        deny_checks=(denylist.WMI,),
        executor=_m.execute,
        session_factory=_m.session_factory,
        describe=_m.describe,
        grant_text=_m.grant_text,
        field_info=_m.FIELD_INFO,
    )

# [infra-S5] architecture § IT.10.2: R2, user SQL only behind infra_user_sql_allowed (OFF)
REGISTRY["sql_query"] = KindSpec(
    kind="sql_query",
    source="db",
    safety_class="R2",
    user_authorable="switch",
    field_schema=sql_query.validate_fields,
    deny_checks=(denylist.SQL,),
    executor=sql_query.execute,
    session_factory=sql_query.session_factory,
    describe=sql_query.describe,
    grant_text=sql_query.grant_text,
    installed=sql_query.installed,
    field_info=sql_query.FIELD_INFO,
)

# [infra-S6] architecture § IT.11.2: R1, search only (ldap3 only inside netmon.infra.ldap)
REGISTRY["ldap_read"] = KindSpec(
    kind="ldap_read",
    source="ldap",
    safety_class="R1",
    user_authorable="yes",
    field_schema=ldap_read.validate_fields,
    deny_checks=(denylist.LDAP,),
    executor=ldap_read.execute,
    session_factory=ldap_read.session_factory,
    describe=ldap_read.describe,
    grant_text=ldap_read.grant_text,
    installed=ldap_read.installed,
    field_info=ldap_read.FIELD_INFO,
)

# [infra-S6] architecture § IT.11.3: protocol probes of the device's own host (source http)
REGISTRY["probe"] = KindSpec(
    kind="probe",
    source="http",
    safety_class="R1",
    user_authorable="yes",
    field_schema=probe.validate_fields,
    deny_checks=(),
    executor=probe.execute,
    session_factory=probe.session_factory,
    describe=probe.describe,
    grant_text=probe.grant_text,
    field_info=probe.FIELD_INFO,
)

# [infra-S6] architecture § IT.11.6: R2, reference only, never in user files (source psrp)
REGISTRY["mgmt_cmdlet"] = KindSpec(
    kind="mgmt_cmdlet",
    source="psrp",
    safety_class="R2",
    user_authorable="reference_only",
    field_schema=mgmt_cmdlet.validate_fields,
    deny_checks=(),
    executor=mgmt_cmdlet.execute,
    session_factory=mgmt_cmdlet.session_factory,
    describe=mgmt_cmdlet.describe,
    grant_text=mgmt_cmdlet.grant_text,
    installed=mgmt_cmdlet.installed,
    field_info=mgmt_cmdlet.FIELD_INFO,
    user_refusal=mgmt_cmdlet.USER_REFUSAL,
)

# [1.11 stage E] docs/design-1.11.md §13.2: the server and hardware collectors (R1, read only;
# each enforces its own allow-list: the SSH command catalog, Redfish GET, the IPMI sub-commands)
REGISTRY["ssh_read"] = KindSpec(
    kind="ssh_read",
    source="ssh",
    safety_class="R1",
    user_authorable="yes",  # a catalog id only: a user file cannot name a command line
    field_schema=ssh_read.validate_fields,
    deny_checks=(),
    executor=ssh_read.execute,
    session_factory=ssh_read.session_factory,
    describe=ssh_read.describe,
    grant_text=ssh_read.grant_text,
    installed=ssh_read.installed,
    field_info=ssh_read.FIELD_INFO,
)

REGISTRY["redfish_get"] = KindSpec(
    kind="redfish_get",
    source="redfish",
    safety_class="R1",
    user_authorable="yes",  # a resource name only: our code walks the DMTF links, GET only
    field_schema=redfish_get.validate_fields,
    deny_checks=(),
    executor=redfish_get.execute,
    session_factory=redfish_get.session_factory,
    describe=redfish_get.describe,
    grant_text=redfish_get.grant_text,
    field_info=redfish_get.FIELD_INFO,
)

REGISTRY["ipmi_read"] = KindSpec(
    kind="ipmi_read",
    source="ipmi",
    safety_class="R1",
    user_authorable="yes",  # a read-command name only (sdr / chassis / fru / mc)
    field_schema=ipmi_read.validate_fields,
    deny_checks=(),
    executor=ipmi_read.execute,
    session_factory=ipmi_read.session_factory,
    describe=ipmi_read.describe,
    grant_text=ipmi_read.grant_text,
    installed=ipmi_read.installed,
    field_info=ipmi_read.FIELD_INFO,
)

SOURCES: tuple[str, ...] = tuple(dict.fromkeys(s.source for s in REGISTRY.values()))


def get(kind: str) -> KindSpec | None:
    return REGISTRY.get(kind)


def kind_refusal(
    kind: Any,
    file_source: str,
    *,
    user_sql_allowed: bool = False,
    fields: Mapping[str, Any] | None = None,
    load_harness: bool | None = None,
    registry: Mapping[str, KindSpec] | None = None,
) -> str | None:
    """The contract's message when a file of `file_source` ("shipped", "user", "community" —
    imported files are user files) may not use `kind`; None when it may.

    `fields` (the query's kind fields) matter only for `reference_only` kinds: a user file may
    use them only in the reference shape `{ref, args?}` (data-model § "Reference only": a
    catalog entry id plus typed argument values; the kind's own field schema enforces that
    shape in every file)."""
    reg = REGISTRY if registry is None else registry
    spec = reg.get(kind) if isinstance(kind, str) else None
    if spec is None:
        return f"unknown query kind: {kind}"
    if spec.harness_only:
        enabled = synthetic.harness_enabled() if load_harness is None else load_harness
        if not enabled:
            return synthetic.HARNESS_MESSAGE
    if file_source == "shipped":
        return None
    if file_source not in FILE_SOURCES:
        raise ValueError(f"unknown file source: {file_source}")
    if spec.user_refusal is not None:  # [infra-S6] mgmt_cmdlet: shipped templates only
        return spec.user_refusal
    # user directory, imported and community files
    if spec.user_authorable == "yes":
        return None
    if spec.user_authorable == "switch":
        return (
            None if user_sql_allowed else "user SQL is turned off (setting infra_user_sql_allowed)"
        )
    # reference_only
    if spec.safety_class == "R2":
        return f"kind {spec.kind} is not allowed in user templates (safety class R2)"
    only_ref = fields is not None and "ref" in fields and set(fields) <= set(REFERENCE_KEYS)
    if only_ref:
        return None
    return f"kind {spec.kind} can only be referenced by id (safety class {spec.safety_class})"


def validate_query_fields(
    kind: str, fields: Mapping[str, Any], path: str, registry: Mapping[str, KindSpec] | None = None
) -> ValidatedFields:
    """The kind's field schema over a query's (or variant's) kind fields — the query minus
    `COMMON_QUERY_KEYS`. Raises KindFieldError(path, message)."""
    reg = REGISTRY if registry is None else registry
    spec = reg.get(kind)
    if spec is None:
        raise KindFieldError(f"{path}.kind" if path else "kind", f"unknown query kind: {kind}")
    own = {k: v for k, v in fields.items() if k not in COMMON_QUERY_KEYS}
    return spec.field_schema(own, path)


__all__ = [
    "COMMON_QUERY_KEYS",
    "FILE_SOURCES",
    "REGISTRY",
    "SOURCES",
    "KindFieldError",
    "KindSpec",
    "ValidatedFields",
    "get",
    "kind_refusal",
    "validate_query_fields",
]
