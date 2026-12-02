"""[1.8.1] Security hardening: settings an upgrade decides, and no plaintext secret copies.

No schema change. Settings rows only, decided from what the database holds (never guessed):

- `ingest_unknown_sources`: the code default becomes `drop` (a new installation drops syslog
  and traps from addresses that are not a device). An **existing** installation (it has a
  user) keeps the earlier behaviour: the row `store` is written when it is missing. An
  explicit value is never changed.
- `egress_allow_loopback`: 1.8.1 puts the SMTP server, the Active Directory servers and the
  SIEM forwarding targets behind the egress filter, which blocks targets on this server
  (loopback) unless this setting is on. An existing installation whose SMTP server, AD server
  or SIEM target is on this server (`localhost`, `127.x`, `::1`, or a name that resolves
  there, e.g. Debian's `127.0.1.1` host name) gets the setting turned on, so mail, sign-in
  and forwarding keep working; the server logs which target decided it, and the same branch
  writes `egress_allow_loopback_auto` = `{"at": <ISO time>, "targets": [{"kind": "smtp" |
  "ldap" | "siem", "host": "host:port"}]}` (no user info, no secret) so Settings can show it
  (cleared when an admin saves `egress_allow_loopback`). Link-local and cloud metadata stay
  blocked whatever the setting says.
- Plaintext copies of encrypted secrets (kept since 1.4.2 for a rollback to 1.4.1, see
  migration 0012) are removed: every stored secret is kept encrypted only, and the settings
  row `secrets_plaintext_removed` is set to true (`netmon secrets restore-plaintext` brings
  the copies back on purpose). The release this migration ships in and every release since
  1.4.2 read the encrypted copies.

Idempotent; works the same on plain PostgreSQL and TimescaleDB.

`downgrade()` changes nothing: 1.8.0 reads the encrypted copies and honours the settings
rows as they are (an explicit `store` / `drop` and the loopback setting keep their meaning).

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-02
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import logging
import socket
from datetime import UTC, datetime
from typing import Any

from alembic import op

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None

log = logging.getLogger("netmon.migrations")

RESOLVE_TIMEOUT_S = 3.0
AUTO_KEY = "egress_allow_loopback_auto"  # settings row: why the upgrade turned it on


def _secret_key() -> str:
    key = op.get_context().config.attributes.get("secret_key")
    if key:
        return str(key)
    from netmon.config import load_settings

    path = load_settings().data_dir / "secret.key"
    if path.is_file():
        value = path.read_text(encoding="utf-8").strip()
        if value:
            return value
    raise RuntimeError(f"migration 0028 needs the server's secret.key ({path} not found)")


def _setting(bind: Any, key: str) -> Any:
    from sqlalchemy import text

    row = bind.execute(text("SELECT value FROM settings WHERE key = :k"), {"k": key}).first()
    return None if row is None else row[0]


def _put(bind: Any, key: str, value: Any, *, overwrite: bool) -> None:
    from sqlalchemy import text

    conflict = "DO UPDATE SET value = EXCLUDED.value" if overwrite else "DO NOTHING"
    bind.execute(
        text(
            "INSERT INTO settings (key, value) VALUES (:k, CAST(:v AS jsonb)) "
            f"ON CONFLICT (key) {conflict}"
        ),
        {"k": key, "v": json.dumps(value)},
    )


def _is_loopback_host(host: str) -> bool:
    h = host.strip().strip("[]").rstrip(".").lower()
    if not h:
        return False
    if h in ("localhost", "ip6-localhost", "ip6-loopback") or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h.split("%", 1)[0])
    except ValueError:
        ip = None
    if ip is not None:
        from netmon.util.netguard import is_loopback_address

        return is_loopback_address(ip)
    # a name: what it resolves to on this server (bounded; an unknown name is not loopback)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(socket.getaddrinfo, h, None, type=socket.SOCK_STREAM)
        try:
            infos = fut.result(timeout=RESOLVE_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - unresolvable / slow: not decided by this name
            return False
    from netmon.util.netguard import is_loopback_address

    for info in infos:
        try:
            if is_loopback_address(ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])):
                return True
        except ValueError:
            continue
    return False


def _bare_host(host: str) -> str:
    """The host without user info (`user:pass@host` -> `host`): never stored or logged."""
    return host.strip().rsplit("@", 1)[-1]


def _host_port(host: str, port: Any) -> str:
    """`host:port` as configured (`[v6]:port` for an IPv6 literal; the host alone without a
    port)."""
    h = _bare_host(host)
    if ":" in h and not h.startswith("["):
        h = f"[{h}]"
    try:
        p = int(port)
    except (TypeError, ValueError):
        return h
    return f"{h}:{p}" if 0 < p < 65536 else h


def loopback_targets(smtp: Any, ldap: Any, siem: Any) -> list[dict[str, str]]:
    """The configured SMTP / AD / SIEM targets on this server (pure but for DNS):
    `[{kind: smtp | ldap | siem, host: "host:port", label}]` (`label` for the log only)."""
    from netmon.auth import ldap_pure

    found: list[dict[str, str]] = []
    if isinstance(smtp, dict) and isinstance(smtp.get("host"), str):
        if _is_loopback_host(_bare_host(smtp["host"])):
            hp = _host_port(smtp["host"], smtp.get("port"))
            found.append(
                {"kind": "smtp", "host": hp, "label": f"SMTP server {_bare_host(smtp['host'])}"}
            )
    if isinstance(ldap, dict):
        for server in ldap.get("servers") or []:
            try:
                host, port = ldap_pure.parse_server(
                    _bare_host(str(server)), ldap.get("security") or "ldaps"
                )
            except ValueError:
                continue
            if _is_loopback_host(host):
                found.append(
                    {
                        "kind": "ldap",
                        "host": _host_port(host, port),
                        "label": f"Active Directory server {host}",
                    }
                )
    for t in siem if isinstance(siem, list) else []:
        if not (isinstance(t, dict) and isinstance(t.get("host"), str)):
            continue
        if _is_loopback_host(_bare_host(t["host"])):
            found.append(
                {
                    "kind": "siem",
                    "host": _host_port(t["host"], t.get("port")),
                    "label": f"SIEM target {t.get('name') or _bare_host(t['host'])}",
                }
            )
    return found


def loopback_integrations(smtp: Any, ldap: Any, siem: Any) -> list[str]:
    """Labels of the configured SMTP / AD / SIEM targets on this server (for the log)."""
    return [t["label"] for t in loopback_targets(smtp, ldap, siem)]


def upgrade() -> None:
    from sqlalchemy import text

    from netmon.services import secretbox

    bind = op.get_bind()
    existing = bool(bind.execute(text("SELECT EXISTS (SELECT 1 FROM users)")).scalar())
    if existing:
        # item 5: an existing installation keeps storing unknown sources (explicit value kept)
        _put(bind, "ingest_unknown_sources", "store", overwrite=False)
        # item 2: SMTP / AD / SIEM targets on this server keep working behind the egress filter
        if _setting(bind, "egress_allow_loopback") is not True:
            found = loopback_targets(
                _setting(bind, "smtp"), _setting(bind, "ldap"), _setting(bind, "siem_targets")
            )
            if found:
                _put(bind, "egress_allow_loopback", True, overwrite=True)
                # what Settings shows the admin (cleared when the admin saves the setting)
                at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                targets = [{"kind": t["kind"], "host": t["host"]} for t in found]
                _put(bind, AUTO_KEY, {"at": at, "targets": targets}, overwrite=True)
                log.warning(
                    "Migration 0028: turned on 'Allow targets on this server (loopback)' "
                    "because these targets are on this server: %s",
                    "; ".join(t["label"] for t in found),
                )
    # item 9: encrypted copies only (no plaintext secret in any row)
    counts = secretbox.transform_all(bind, _secret_key, keep_plaintext=False)
    _put(bind, secretbox.STATE_KEY, True, overwrite=True)
    if any(counts.values()):
        log.info("Migration 0028: plaintext copies of stored secrets removed %s", counts)


def downgrade() -> None:
    """Nothing to undo: 1.8.0 reads the encrypted copies and these settings rows."""
