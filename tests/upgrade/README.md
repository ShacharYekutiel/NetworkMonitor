# Upgrade test: 1.10.0 -> 1.11

`upgrade_110.py` installs 1.10.0 from a checkout of the tag `v1.10.0` on a fresh database, seeds it through
1.10's own API (devices with SNMP v2c / v3 and a connection profile, sensors (one disabled), a printer with
its supplies table kept in sync, port overrides and a manual topology link, flap history, LDAP sign-in
settings, an SSH profile, a shared login, an AWS connection with an inventory account and a flow-log source,
toggles ON and OFF), then upgrades the same database in place with this checkout (`netmon migrate`,
0050 -> 0055) and checks:

- every 1.10 row and value is kept (renamed tables and settings keys followed), measurements and events
  included; the table sync became an active template link with its rule; no sensor or link was started,
  stopped or paused;
- every stored secret opens with the installation's key; SNMP v2c / v3 / profile sensors are up against
  snmpsim; the SSH profile logs in to the fake device; the LDAP test binds to the fake AD; the AWS connection
  test passes its identity step against the AWS mock (no real AWS, nothing outside 127.0.0.1);
- the downgrade is refused while a raw flow record (0055) or a template link made in 1.11 (0050) exists and
  leaves the database at 0055; `NETMON_FORCE_DOWNGRADE=1` goes back to 0049, every 1.10 row is again as
  before, the secrets open with 1.10.0's code and the 1.10.0 server's sensors are up again.

```
git worktree add --detach /path/to/v110 v1.10.0
python tests/upgrade/upgrade_110.py --old /path/to/v110 --mode ts --pg "postgresql://postgres@127.0.0.1:5432/postgres"
python tests/upgrade/upgrade_110.py --old /path/to/v110 --mode pg --pg "postgresql://postgres@127.0.0.1:5433/postgres"
```

`--mode pg` sets `NETMON_DISABLE_TIMESCALE=1` (plain PostgreSQL); `--mode ts` needs the TimescaleDB extension.
The Python that runs it needs this checkout's backend dependencies (with snmpsim). Each run uses its own
database and free ports; `--keep` keeps the database and the work directory (logs, `before.json`,
`after.json`, `down.json`). The exit code is the number of failed checks.
