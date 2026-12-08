# NetworkMonitor 1.9.0: release notes

> Released 8 December 2026. Detail lives in the line notes:
> [release-notes-net-next.md](release-notes-net-next.md), [release-notes-ops.md](release-notes-ops.md),
> [release-notes-ws-burst.md](release-notes-ws-burst.md), [upgrade-notes-1.9-infra.md](upgrade-notes-1.9-infra.md).

1.9 brings together three lines: **infrastructure monitoring** (new), **My operations** (new) and the
**network line** fixes since 1.8.1.

## Infrastructure monitoring (new; every area OFF by default)

NetworkMonitor now monitors infrastructure as well as the network. Each area is switched on by an administrator under
*Settings › Features*. Until then nothing changes: there are no screens, no requests and no new sensors.

| Area | What it monitors |
|---|---|
| VMware vCenter / ESXi | Hosts, VMs, datastores, and power-state events |
| NetApp ONTAP | Cluster, nodes and HA takeover, aggregates, volumes, LIFs, support status, EMS events |
| Windows servers (WinRM, Kerberos) | CPU, memory, volumes, services, NICs, event-log errors, pending reboot, support status |
| Windows failover clusters | Nodes, roles, resources, networks and quorum, collected through any member node with failover |
| SQL Server | Instances, databases (size, state, backups, log use), Availability Groups, Agent jobs |
| Exchange Server SE | Organisation from AD, DAGs, databases and copies, services, endpoints, certificates. An optional second part runs only seven approved `Get-*` cmdlets (OFF) |
| SharePoint Server SE | Farm, servers and roles, sites, certificates, content databases |
| Dashboards / wall screens | Ready-made dashboards per system, and kiosk screens without a session |

**Read-only by design:**
- Every connection is checked for privileges before collection.
- An account that can change the system is **blocked** until an administrator explicitly accepts the risk, and the acceptance can be withdrawn.
- NetworkMonitor never changes anything on the monitored systems.

**Template upgrades are manual.** When a newer version of a template is available, the binding's card shows it with a
preview. Nothing changes until it is applied. An applied upgrade runs a fresh collection at once.

## My operations (new)

Long actions now run on the server and appear in one place: the activity button in the top bar.
- **What moved to the server:** discovery imports, template application, bulk sensor changes, tree moves and exports.
- **In the panel:** live progress, cancel and re-run. Closing the browser no longer stops an operation.
- **Exports:** they can run in the background at any size, and the file is kept for 72 hours.

Details in [release-notes-ops.md](release-notes-ops.md).

## Network line

- **Large outages:** open screens stay connected when hundreds of sensors change state at once ([release-notes-ws-burst.md](release-notes-ws-burst.md)).
- **No event-log flood after a restart:** after a restart, the event log is not flooded.
- **Deleting a device during a check:** deleting a device while it is being checked is safe.
- **Settings instead of fixed limits:**
  - SNMP table limits are settings now.
  - The configuration export no longer leaves a device out without notice.
- **Screens:**
  - Opening the topology map no longer saves its layout.
  - Buttons pressed right after a form fills itself send what the form shows.
  - Connection profiles save only what the form shows.
- **Two settings in one form:** two administrators editing the same settings no longer overwrite each other.

The full list is in [release-notes-net-next.md](release-notes-net-next.md).

## Fixed during the RC round (8 December)

| Area | Fix |
|---|---|
| SQL Server | **Kerberos login failed at once** ("Kerberos authentication failed", 0 ms). The SQL service principal is now requested with its realm. A failure shows MIT's own text, classified with its cause and a fix, and the real duration |
| SQL Server | **Agent jobs: `SQL error 229`.** The read-access guide, the hint and the check script now list `SELECT` on `msdb.dbo.sysjobs` and `dbo.sysjobhistory`. The 229 text names the failing set and the objects it reads |
| Privileges | **An accepted risk could be lost** when a privilege check finished at the same moment. It is now kept |
| Privileges | **Withdrawing an acceptance** and storing a privilege report now take their locks in one order, which removes a possible deadlock |
| Failover cluster | Template v3: states as words, the version as `12.6`, each role's own state, and the networks' subnet. Internal groups are hidden by default |
| NetApp ONTAP | Template v4: the takeover check works on ONTAP before 9.14.1, and cluster-scoped LIFs are kept |
| Instance sets | An applied template upgrade syncs the sets at once, instead of after the sync interval. An empty first sync no longer waits an hour |
| Failover cluster | Member node credentials are resolved on every pass, so a credential saved later is used at once |
| Exchange | Servers you don't link are **skipped** by default, not created |
| Wall screens | A kiosk screen with a "recent events" block failed with "useAuth outside AuthProvider". Fixed |
| Ports tab | An empty MAC table is a warning only on a switch. On a router or firewall it is a neutral information line |

## Upgrade notes (from 1.8.1)

- **Database:** the upgrade migrates the database automatically. Back up first, as for every release.
- **Discovery:** up to 200 discovery scans are kept (20 in 1.8.1).
- **My operations:**
  - Up to 20 operations can run in parallel per user (`0` turns the limit off).
  - Operation history is kept for 30 days.
  - An operation that was running when the server restarted is marked as stopped, and can be re-run.
- **Infrastructure:** every area is OFF after the upgrade.
- **Only for installations that bound infrastructure templates during the 1.9 test rounds** ([upgrade-notes-1.9-infra.md](upgrade-notes-1.9-infra.md)):
  - **Failover cluster v2 → v3:** the "User Manager Group" sensor turns **down** ("Instance no longer present"). Set it to not monitored, or delete it.
  - **Windows server v2 → v3:** volumes without a drive letter become *missing*.
  - **NetApp ONTAP ≤ 9.13:** upgrade the template to v4 for the takeover check.
- **SQL Server read-access logins set up earlier:** add `GRANT SELECT` on `msdb.dbo.sysjobs` and `msdb.dbo.sysjobhistory`.
  `SQLAgentReaderRole` stays for now: no statement needs it any more, and dropping it is an open owner decision (§58).

## Known issues

| Issue | Workaround / plan |
|---|---|
| No right-click menu on dashboards | Use the dashboard's buttons. Planned for 1.9.1 |
| A quick operation can show its completion toast over its own open dialog | Cosmetic. Planned for 1.9.1 |
| A background export does not show when its file expires (72 hours) | The file is kept for 72 hours as set. The expiry time will be shown in 1.9.1 |
| A fixed SPN override on a shared connection profile gives a bare "HTTP 401" on other hosts | An SPN names one host: leave the override empty. Better diagnostics are planned for 1.9.1 |
| A collection that started just before a risk was accepted can report "blocked" once | It heals on the next privilege check |
| Check Point gateways report no LLDP neighbours | Depends on LLDP and SNMP settings in Gaia. Not a NetworkMonitor defect |
| Lenovo ENOS / CNOS switches have no dedicated template | Bind "Generic SNMP device". A template is planned for 1.9.1 |
| SharePoint Server SE was not verified on a real farm before the release | It will be verified on production after the release. The area is OFF by default and read-only |
| Custom scripts (S8) | Not part of 1.9 |

## Coming in 1.9.1

- An **(i)** help button next to every setting
- A "Sync now" button for instance sets
- Logged-on users on Windows and Linux servers (optional)
- Right-click menus on dashboards
- A "Shared account" credential
- A Lenovo switch template
- SPN diagnostics in the login step

---

## בקצרה (עברית)

**ניטור תשתיות (חדש, כל תחום כבוי כברירת מחדל).**
- **מה מנוטר:** ‏vCenter, ‏NetApp ONTAP, שרתי Windows, ‏cluster, ‏SQL Server, ‏Exchange ו-SharePoint, וגם לוחות ומסכי קיר.
- **קריאה בלבד:** המערכת בודקת את ההרשאות של כל חיבור לפני האיסוף. חשבון שיכול לשנות משהו נחסם עד שמנהל מאשר את הסיכון במפורש.
- **הגדרות במכשירים:** המערכת אף פעם לא משנה הגדרות במערכות שהיא מנטרת.
- **שדרוג תבניות:** ידני בלבד, מהכרטיס, אחרי תצוגה מקדימה.

**הפעולות שלי (חדש).** פעולות ארוכות רצות בשרת ומוצגות בחלונית אחת בסרגל העליון, עם התקדמות, ביטול והרצה חוזרת. סגירת הדפדפן לא עוצרת אותן.

**קו הרשת.** המסכים נשארים מחוברים גם בהשבתה גדולה, ונכללים בגרסה גם תיקונים רבים מאז 1.8.1.

**תוקן בסבב ה-RC (8 בדצמבר):**
- ‏Kerberos ל-SQL;
- הרשאות SQL Agent;
- אישור סיכון שנדרס, ונעילה הדדית בביטול האישור;
- תבניות cluster ‏v3 ו-ONTAP ‏v4;
- סנכרון מיידי אחרי שדרוג תבנית;
- ברירת המחדל "דילוג" ב-Exchange;
- מסך קיר עם "אירועים אחרונים";
- הודעת טבלת ה-MAC.

**בשדרוג מ-1.8.1:**
- נשמרות 200 סריקות.
- עד 20 פעולות במקביל למשתמש.
- ההיסטוריה נשמרת 30 יום.
- תחומי התשתית כבויים.
- לכניסות SQL קיימות צריך להוסיף שתי הרשאות SELECT ב-msdb.

**בעיות ידועות:**
- אין קליק ימני בלוחות.
- הודעה קופצת מעל החלון של פעולה מהירה.
- זמן התפוגה של קובץ ייצוא לא מוצג.
- הודעת ה-401 כשמוגדר SPN קבוע.
- דיווח "חסום" חד-פעמי.
- ‏LLDP ב-Check Point.
- אין תבנית ל-Lenovo.
- ‏SharePoint ייבדק בפרודקשן.
