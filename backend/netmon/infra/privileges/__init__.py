"""[infra-S2] The privilege state shared by the source tables (architecture § IT.7.6): S1
decision 4 — an account that can change the monitored system collects nothing until an admin
accepts the risk — for `infra_vsphere_sources` (S1) and `infra_storage_sources` (S2).

- `state.py` (pure): the rules, parameterised by `PrivilegeSource`.
- `store.py`: the database side (store a report, warning marks of devices from every source
  table in one statement)."""
