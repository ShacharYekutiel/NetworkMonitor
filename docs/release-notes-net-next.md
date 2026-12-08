# Release notes — next network release (unreleased)

> **Not released yet.** Changes on the network line (branch `net-next`) after 1.8.1. They are **not** part of
> 1.8.1 ([release-notes-1.8.1.md](release-notes-1.8.1.md)); the version number is set when this line is released.

## No event-log flood after a restart

After a restart that followed a few minutes of downtime, every sensor that was up wrote two status changes into
the event log (*up → unknown* at the start, *unknown → up* at its first check), a few hundred rows per restart on
a typical installation. A restart now writes no status change for a sensor whose state did not change. A sensor
that really changed while the server was down (for example, now down) is recorded as before. A sensor the poller
cannot reach for three of its intervals after the start still shows *unknown*.

## Caches right after the host started

Four in-memory caches (OIDC discovery / signing keys, the last good Active Directory server, the flow
exporter direction flags, the AI correlation graph) marked "never filled" with a timestamp of 0 on a clock that
starts at boot. Each was also guarded by a second check, so no wrong behaviour was observed, but a cache could have
looked fresh on a host that had been up for less than the cache lifetime. They now use a marker that is always
older than any lifetime.

## Deleting a device while it is being checked

Deleting a device or a group at the moment one of its sensors changed status could fail with a database deadlock
(the delete answered with an error, or the check result was lost). The check now takes its database locks in the
same order as the delete, so both complete.

## Large devices: SNMP table limits are settings now

Three limits on how many rows of an SNMP table are read were fixed numbers. Past them, data of very large devices
(chassis or stacks with thousands of interfaces, or devices with very many neighbours) was left out without any
notice. They are now settings with the same values as before (settings API; the settings page field follows; keys
`snmp_template_table_max_rows` 1000, `snmp_topology_max_rows` 5000, `snmp_port_table_max_rows` 5000), and whenever a
device has more rows than a limit, the event log says so once (which device, which table, which setting to raise).
Applying a template also reports such tables in its result. Nothing changes for devices below the limits.

## Configuration export: no device left out without notice

*Export all* on the configuration backups page put at most 2000 devices (the first 2000 by name) into the archive
and silently left out the rest. The limit is now a setting with the same value
(`config_export_direct_max_devices`, 1–10 000, Settings → Operations; it is shared with the release's background
export and is the only key for this limit: the archive is built in memory, and 10 000 devices is the measured safe
size; for more devices use the background export), and an export that reaches it says so: the archive contains a file `NETMON-EXPORT-INCOMPLETE.txt`
("contains 2000 of N devices", and which setting to raise), the event log has an entry, and the audit entry of the
export records the total. Exports of up to 2000 devices are unchanged.

## Topology map: opening the map no longer saves its layout

Opening or viewing the topology map (also zooming, panning, a click and a reload) no longer saves the arrangement
(`PUT /api/topology/layout`). Devices that have no saved position are still placed automatically, but only on the
screen. The arrangement is saved only when an administrator changes it: dragging a device (which saves the picture it
was dragged in, including the positions placed automatically), *Save layout*, *Arrange automatically* or *Reset*.
Before, every administrator who opened a map with a new or unplaced device saved positions for everyone.

## The report button never covers a page's buttons

At the very bottom of a page the floating report button could sit on top of a button at the end of the last row,
for example *Save* on a Settings tab. Every page now ends with free space at least as tall as the button's corner
(also on phones, with the device's safe-area inset, in Hebrew and English), so the last buttons stay visible and
clickable when the page is scrolled to its end.

## Buttons pressed right after a form filled itself send what the form shows

Some forms fill themselves after they open or load (stored settings, a preselected choice, the result of a previous
step). A button pressed in the instant right after the values appeared could still send the values the form had just
before: empty, default, or those of the previously opened item. Each of these now sends exactly what is on the
screen:

- **Single sign-on**: *Save* on the Kerberos card (realms, automatic login) and on the Microsoft Entra ID card (tenant,
  client, role values) right after they loaded no longer saves empty values.
- **Active Directory**: *Test user* uses the AD settings shown, not the ones before a reload.
- **Assistant connection**: the on/off switch after a successful connection test, and *List models* after the
  settings changed, use the current connection and test.
- **Assistant settings**: data sharing, prices, chat models and the knowledge base save what is shown.
- **Connection profile test**: a secret typed for one test device is never sent with the test of another device.
- **Apply template**: *Apply* right after the suggested template was preselected applies it (it sent no template).
- **Template draft from a device**: *Cancel walk* right after the walk started, and *Save* right after the draft
  appeared, act on that walk and that draft.
- **Home map settings**: *Save* right after the sheet loaded no longer resets the map to the defaults; *Save* waits
  until the stored settings are loaded.
- **Syslog protection**: *Delete* in the cleanup offer right after it appeared works (it failed).
- **Topology dependency suggestions**: *Apply selected* right after the suggestions appeared applies the preselected
  rows (it applied none).
- **Reports**: *Run now* right after opening the run dialog no longer keeps *Send to recipients* from the previous
  opening (which could email a report), and *Preview* right after opening a report previews that report.
- **SIEM forwarding**: *Test* right after opening a target sends the test message to that target, not to the one
  edited before.

## Built-in rules dialog: the rules are ticked

After turning on *Event alerts* (or *Config backup*), the dialog that offers to enable the built-in rules listed
them all unticked, so *Enable* stayed greyed out until each rule was ticked by hand. All of them are now ticked
when the dialog appears; rules the administrator unticks stay unticked.

## Alert rules: the existing-problems choice is the one saved

When a new alert rule (or a scope change) found sensors already failing, the choice about them (*nothing*, *one
summary*, *notify*) is now always the one chosen when *Save* was pressed. A different choice clicked while the save
was still in progress could replace it, for example sending individual notifications instead of one summary.

## Connection profiles: Save sends only what the form shows

*Save* in the connection-profile form now takes the name, description and credentials from the form at the moment
it is pressed. No faulty behaviour was observed; this closes the same kind of gap as the fixes above, for a form
that holds credentials.
