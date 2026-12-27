"""[1.11] Template links for both template schemas (docs/design-1.11.md §1-§3).

- `guard`: ORM statements see schema-2 rows of `template_bindings` only unless they opt in.
- `keys`: the item key of a linked sensor (schema 1: its identity; schema 2: its binding item).
- `thresholds`: the "follow the template" rules of a channel's thresholds (pure).
- `schema1`: link the sensors a device template creates; refresh followed thresholds.
- `schema2`: link the sensors a binding creates.
- `report`: the upgrade report (written by migrations 0050 and 0051).
- `kind`: [stage B] the one device-kind field (`devices.kind`, migration 0051).
- `catalog`: [stage B] the templates of both schemas that fit a device's kind.
- `device_links`: [stage B] a device's links with their sensors; unlink with a preview.
- `sensor_kinds`: [stage B] "Add sensor" by kind, candidates from the device.
- `discovery`: [stage C] discovery rules: SNMP tables (the keep-in-sync folded in), interfaces,
  instance sets; one runner, one settings group; gone = paused and kept."""
