"""[1.11 stage C] Discovery: one mechanism for SNMP tables, interfaces and instances
(docs/design-1.11.md §1.4, §7 stage C; data-model.md § [1.11 stage C]).

A discovery rule (`discovery_rules`) belongs to a template link and finds objects
(`discovered_objects`) on the device. Three kinds run in 1.11:

- `snmp_table`: the "keep in sync" of a device template (ש5, 1.10) folded in: one rule per
  (device, template) whose sync was ever turned on. The rule and its objects are the runtime
  record; the 1.10 row of `device_template_sync` is written beside them in the same transaction
  (`store`, `netmon.services.template_sync`) so the 1.10 endpoints and a downgrade see exactly
  what 1.10 would have written.
- `snmp_interfaces`: new in 1.11 (`interfaces`), OFF until an admin creates and turns it on.
- `instance_set`: the service templates' instance sets. The collector's set sync keeps writing
  the 1.10 tables; migration 0052's triggers copy every change into the rule and its objects in
  the same transaction.

The same rules for every kind: an object no longer found is "gone": its sensor is paused and
kept, never deleted by itself; nothing starts monitoring unless the rule's auto-add is ON; one
event per sync, never one per object. The bounds are the settings of one group (`settings`)."""
