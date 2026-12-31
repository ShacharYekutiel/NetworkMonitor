# NetworkMonitor 1.11.0: release notes

> Release date: to be set at release.
>
> 1.11 makes templates, discovery and the infrastructure areas one model, and AWS the first provider of one cloud
> layer. New: template links for both template kinds with "follow the template" thresholds, one discovery for table
> rows, interfaces and instances (gone objects are paused and kept), one device-kind field, nested templates, the
> cloud layer with cloud devices and raw NetFlow / IPFIX / sFlow records, and four read-only server and hardware
> collectors (Hyper-V, Linux over SSH, Redfish, IPMI). Fewer switches: the five area toggles and the cmdlets toggle are gone (the new
> collector switches are OFF), and 13 protections become 8 (none weaker). The system's own status messages now show
> in Hebrew too. Design: [design-1.11.md](design-1.11.md). Contracts: [api.md](api.md), [data-model.md](data-model.md).
> Upgrade details: [cloud layer](upgrade-notes-1.11-cloud.md), [server collectors](upgrade-notes-1.11-servers.md),
> and [Upgrade notes](#upgrade-notes) below. Hebrew summary: [בעברית](#hebrew).

## One template model: template links (stage A)

A device template (schema 1) and a service template (schema 2) are now linked to a device the same way: a
**template link**, one per device, template and instance. A sensor that came from a template remembers its link and
the template item it came from; the template owns the definition and the sensor keeps only what you changed
(**overrides**). A template upgrade updates everything you did not change.

- **Thresholds follow the template.** A threshold left empty on a sensor follows the template; one you set is your
  own and survives upgrades. The same rule for both template kinds.
- **Upgrade report.** The upgrade writes one admin event with the counts and keeps a report
  (`GET /api/upgrade-report`, shown on the admin page `/upgrade-report`): the links it created, template sensors
  it left standalone (with the reason), paused links, protection exceptions, discovery counts and devices whose
  kind was ambiguous. Names and ids only.
- The API keeps its names: a template link is a row of `/api/bindings` (`template_bindings`); the UI says
  "template link" everywhere (see *Names* below).

## Sensor per service, one device kind (stage B)

- **One device-kind field** (H8): router, switch, access point, firewall, printer, NAS, server, workstation,
  hypervisor, VM, storage, BMC, service or unknown, filled from the two 1.10 fields on upgrade (contradicting ones
  become `unknown` and are listed in the report).
- **Add sensor** per kind, with the candidates read from the device; **one Templates tab** for every device
  (template links, "from template" badges, unlink with a preview that lists every sensor and what happens to it:
  keep as standalone, pause, or remove).
- One tab bar for every device; tabs and rows only when the device has matching data.

## One discovery (stage C)

SNMP table rows, interfaces and schema-2 instance sets are found by one mechanism with one settings group. An object
no longer found is marked **gone** and its sensors are **paused and kept, never deleted silently** (H3). Removal after
N days is an opt-in per rule (`keep_days`, at most `discovery_keep_days_max`, default 365), and every removal writes
an event. 1.10's "keep a device template in sync" is part of it: its rows became the link's table rules.

## Fewer switches, only what the device needs (stage D)

- **The five area toggles are gone** (`infra_servers`, `infra_virtualization`, `infra_storage`, `infra_hardware`,
  `infra_applications`) and the management-cmdlets toggle (`infra_mgmt_cmdlets`). Monitoring of an area starts when a
  service template is linked to a device. A link whose area was OFF in 1.10 stays **paused** with "area switch
  removed in 1.11 — resume?" and one event per device: nothing starts by itself.
- **Exchange management cmdlets** are a per-sensor risk acceptance; where 1.10 ran them, the acceptance is carried
  over (`origin = upgrade`).
- **Protections 13 → 8** (H2): `infra_block_excess_privileges` (from the vSphere, storage, WinRM, SQL and cmdlet
  ones) and `infra_encrypted_transport_only` (WinRM HTTPS, Exchange PSRP HTTPS). An old key that was OFF becomes an
  exception of its area, shown in the UI with one event, so nothing that ran stops.
- **SQL Server, Exchange and SharePoint** (H1): their dedicated cards, pages and settings sections are removed; the
  seven templates stay ordinary linked templates and keep collecting; their sensors show on the device page.
- **Dashboards and user teams** stay two toggles (H6).

## More unification (stage G)

- **Credentials in one list:** shared logins are rows of Settings › Connection profiles (kind "Shared login"); the
  separate card is gone. Nothing is re-sealed or moved.
- **LDAP connections in one list:** the connection profiles of kind LDAP, plus the sign-in directory as a read-only
  row; the AD computer import picks its connection from that list.
- **Add devices in one place:** Discovery opens with one "Add devices" card that lists every way to add devices.
- **Connection health for SNMP and SSH too**, from stored data only. **G-Q1 (owner, 2026-12-30): the page keeps its
  gate** — it shows while infrastructure is in use or the cloud inventory is ON; a network-only installation's menu
  is unchanged.
- **The device form shows the credentials of the device's kind**; "Show all connection types" shows the rest.

## Shared cloud layer (stage I)

AWS moves onto one provider-neutral cloud layer (connections, accounts, resources, traffic logs, state sensors,
permissions); nothing of 1.10 is copied, the tables are renamed in place.

- **`/api/aws/*` is removed, without a redirect** (H10). Every path and its replacement:
  [upgrade-notes-1.11-cloud.md](upgrade-notes-1.11-cloud.md).
- **Two cloud toggles** (H13): `cloud_inventory` ("Cloud inventory") and `cloud_traffic` ("Cloud traffic logs"),
  values carried over from `aws_inventory` / `aws_flow_logs`.
- **One flow search, two sources** (H11): `/api/flows/search/…` with `source=device` or `source=cloud`.
- **Raw flow records** (`flow_records_enabled`, OFF): the on-prem flow search finds every NetFlow, IPFIX and sFlow
  record, kept `flow_records_retention_hours` (24) and at most `flow_records_max_per_day` (10 000 000) per day.
- **Cloud devices** (H12, `cloud_inventory_devices_enabled`, OFF): instances, NAT and transit gateways and
  site-to-site VPN connections in the device list; joined to an existing device automatically only when both an
  address and the name match one device, otherwise "Matches to approve". A resource deleted in the cloud never
  deletes its device (below: when it stays active). No sensor is added.
- **VPN connections** in the inventory (`ec2:DescribeVpnConnections`, read-only); the answer's pre-shared keys and
  customer gateway configuration are dropped while reading.
- Settings › AWS is Settings › **Cloud** (one part per provider); `?tab=aws` opens it. The transit gateway attachment
  sensor is the **cloud resource state** sensor.
- A deleted or missing cloud resource now takes its resource-state sensors down and raises a normal alert; a linked
  cloud device with an enabled sensor stays active so the down is visible, and a device with no sensor is paused as
  before.
- Turning cloud devices on refreshes the inventory at once; the card shows the refresh and the next one.
- The device page shows its linked cloud resource (new card, only with cloud inventory on).
- A row that matches a device by name only now says so.
- Cloud events and Test steps read in Hebrew; in flow search a NAT gateway, load balancer or endpoint interface is
  named after its owner.

<!-- [1.11 exposure rollup] begin -->
### Internet exposure: blocked scans as one row (setting `cloud_traffic_exposure_reject_rollup`, OFF by default)

A port scan that the security groups reject used to take one row per port in *Flows › AWS › Internet exposure* and
could fill the row limit (`cloud_traffic_search_page_max`, default 1,000). With the new setting on (Settings › Cloud ›
VPC Flow Logs › Limits, "Internet exposure"), the ports of one ENI and protocol where every record was rejected are
merged into one row once there are at least `cloud_traffic_exposure_rollup_min_ports` of them (default 10): the row
shows the port range and the number of ports, for example "1000–1099/tcp (99 ports)", with the packets, bytes and
records added up and the distinct public sources across them. Ports with accepted traffic and sensitive ports always
keep a row of their own. "Open in search" opens exactly the merged records, and the CSV export follows the same
setting (a `rollup_ports` column is added while it is on). Off by default: while it is off the view, its API and its
CSV are exactly as before. No migration.

### חשיפה לאינטרנט: סריקות חסומות כשורה אחת (ההגדרה `cloud_traffic_exposure_reject_rollup`, כבויה כברירת מחדל)

סריקת פורטים שקבוצות האבטחה דוחות תפסה עד כה שורה לכל פורט ב-*Flows › AWS › חשיפה לאינטרנט* ויכלה למלא את מגבלת
השורות (`cloud_traffic_search_page_max`, ברירת מחדל 1,000). כשההגדרה החדשה פעילה (הגדרות › ענן › VPC Flow Logs ›
מגבלות, „חשיפה לאינטרנט”), הפורטים של ENI ופרוטוקול אחד שכל הרשומות בהם נדחו ממוזגים לשורה אחת כשיש לפחות
`cloud_traffic_exposure_rollup_min_ports` כאלה (ברירת מחדל 10): השורה מציגה את טווח הפורטים ואת מספרם, למשל
„1000–1099/tcp (99 פורטים)”, עם סכום החבילות, הבתים והרשומות ומספר כתובות המקור הציבוריות השונות בכולם. פורטים עם
תעבורה שהתקבלה ופורטים רגישים תמיד נשארים בשורה משלהם. „פתח בחיפוש” פותח בדיוק את הרשומות הממוזגות, וייצוא ה-CSV
פועל לפי אותה הגדרה (נוספת עמודה `rollup_ports` כשהיא פעילה). כבויה כברירת מחדל: כשהיא כבויה התצוגה, ה-API שלה
וה-CSV שלה בדיוק כמו קודם. בלי מיגרציה.
<!-- [1.11 exposure rollup] end -->

## Server and hardware collectors (stage E)

Four read-only collectors, each behind its own switch under **Server and hardware collectors** (all OFF):
**Hyper-V** over WinRM, **Linux over SSH** (key, or an encrypted password; H4), **Redfish** (HTTPS GET only) and
**IPMI** (read commands, via `ipmitool` or a built-in client; H5). The host key of a Linux server is pinned on first use; a changed key is
refused until it is accepted on the device page or on Config backups. Details:
[upgrade-notes-1.11-servers.md](upgrade-notes-1.11-servers.md).

IPMI on Windows: without ipmitool, the IPMI collector now uses a built-in client (pyghmi) with the same read-only
commands; ipmitool is still used where it is installed (setting `infra_ipmi_backend`).

## Nested templates (H7)

A template may `include:` other templates; linking the parent links the children under it. Cycles and duplicate
items are refused; depth is the setting `template_include_max_depth` (3). An include removed pauses and keeps the
child link; an include added is linked by the next apply, never by a sync. No shipped template uses it, so nothing
changes until a file does.

## Names, messages and closing (stage F)

- **The system's own messages in Hebrew.** Sensor status messages and event texts that NetworkMonitor writes itself
  ("No longer present on the device", "No longer included by its parent template: paused", the 32-bit counter note,
  the blocked interface re-point, the cloud resource state, the template sync summaries, "collector is off" and the
  others) carry a stable code, so the UI shows them in the viewer's language. The stored English text stays the
  API's text for notifications, exports and scripts; rows written before 1.11 show in Hebrew too (nothing is
  migrated). The collectors' own details (SSH, Redfish, IPMI) are translated as well, and so are the cloud
  events (one set of templates for both languages). The flow-log source events (state, limits, record store) and
  the flow-log source Test's step details read in Hebrew while cloud traffic logs are on; with them off, those
  events read exactly as before. Contract: [api.md § Message codes](api.md).
- **Names:** "template link" everywhere in the UI (Link a template / Unlink), as on the device's Templates tab; the
  Features card is "Dashboards, cloud and server collectors"; "Open Settings › Cloud".
- **Dashboard import** says "widget needs a feature that is OFF (Settings › Features)", also when a template's
  collector switch is OFF. A template without a feature name needs nothing.
- **A binding-list parameter** whose template is not offered says so by the template's name.
- **`/api/flows/top/*` and `/api/flows/series`:** the largest `limit` is the setting `flow_top_limit_max` (default
  100, the old fixed bound; 10–5000), with its field and help on Settings › Flows.
- **The upgrade report page** (`/upgrade-report`, admins, en / he): the links the upgrade created, sensors left
  standalone with the reason, paused links, links paused because their area switch was removed, devices whose kind
  was undecided, protection exceptions and discovery counts, each device linked. The upgrade's own events
  ("Upgrade to 1.11: …") are shown in the viewer's language and link to it (or to the protections).
- **Phones:** the Connection profiles card title no longer overlaps its Columns button at 390 px.
- Help (i) on the IPMI test's port field and on the template's instance-list field.

## Upgrade notes
<a id="upgrade-notes"></a>

**With every new switch at its default, nothing stops or starts on upgrade**, every value is kept, and credentials
stay sealed exactly as they were (same ciphertext).

### Migrations

Six migrations, in this order; each works on TimescaleDB and plain PostgreSQL, and every backfill is batched
(`NETMON_MIGRATION_BATCH_SIZE`).

| Migration | What it does |
|---|---|
| `0050_template_links` | `template_bindings` becomes the link table of both template kinds; sensors get `link_id`, `item_key`, `overrides` (`origin` is still written); discovery rules and objects; the upgrade report |
| `0051_device_kind` | the device-kind field, filled from the two 1.10 fields |
| `0052_discovery_runtime` | discovery rules and objects become the runtime record (1.10 tables kept in step) |
| `0053_fewer_toggles` | protection exceptions, area holds, cmdlet risk acceptances; the old rows are only read |
| `0054_port_names` | port settings follow a port that comes back under a new ifIndex |
| `0055_cloud_layer` | the AWS tables renamed in place to the cloud layer, `provider = 'aws'` added, the two address tables merged |

### Removed in 1.11

- `/api/aws/*` (no redirect; the replacements are in [upgrade-notes-1.11-cloud.md](upgrade-notes-1.11-cloud.md)).
- The five area toggles `feature_infra_servers_enabled`, `feature_infra_virtualization_enabled`,
  `feature_infra_storage_enabled`, `feature_infra_hardware_enabled`, `feature_infra_applications_enabled`, and
  `feature_infra_mgmt_cmdlets_enabled` (their rows stay in the database for a downgrade).
- The seven merged protection keys (§5 of the design): `infra_vsphere_block_excess_privileges`,
  `infra_storage_block_excess_privileges`, `infra_winrm_block_excess_privileges`,
  `infra_sql_block_excess_privileges`, `infra_mgmt_cmdlets_block_excess`, `infra_winrm_https_only`,
  `infra_exchange_psrp_https_only` (now `infra_block_excess_privileges` and `infra_encrypted_transport_only`).
- The SQL Server, Exchange and SharePoint cards, pages and settings sections (the templates and their collection
  stay).
- The separate "Shared accounts" card (its rows are in the connection-profiles list).
- The settings keys `aws_inventory_*`, `aws_flowlogs_*`, `aws_change_retention_days`, `aws_deleted_keep_days` and
  the toggles `aws_inventory`, `aws_flow_logs` under their old names (values carried to the new names;
  `PUT /api/settings` ignores an old key, so a client that still sends one changes nothing).

### New features and settings (defaults)

| Feature / setting | Default |
|---|---|
| `cloud_inventory_devices_enabled` (cloud devices) | OFF |
| `flow_records_enabled` / `flow_records_retention_hours` / `flow_records_max_per_day` | OFF / 24 / 10 000 000 |
| `server_collectors`, `hyperv`, `linux_ssh`, `redfish`, `ipmi` | OFF |
| `discovery_keep_days_max` | 365 |
| `template_include_max_depth` | 3 |
| `flow_top_limit_max` | 100 |
| `cloud_traffic_exposure_reject_rollup` / `cloud_traffic_exposure_rollup_min_ports` | OFF / 10 |
| `infra_ipmi_backend` (API only: `auto` / `ipmitool` / `pyghmi`) | auto |
| `infra_block_excess_privileges`, `infra_encrypted_transport_only` (protections) | ON |

### What to do

- **Inventory IAM policy:** add the read-only action `ec2:DescribeVpnConnections` to each inventory account's policy
  to see VPN connections. Until then the rest of the inventory keeps working and the account lists the missing
  permission. The call's answer includes the tunnels' pre-shared keys: NetworkMonitor drops them while reading and
  never stores, logs or shows them; leave the action out if your policy forbids the reading identity to see them.
- **API clients of `/api/aws/*`** move to the new paths.
- **Linux over SSH / IPMI:** see [upgrade-notes-1.11-servers.md](upgrade-notes-1.11-servers.md) (the IPMI collector
  uses `ipmitool` where it is installed, otherwise its built-in client; `infra_ipmi_backend`).
- **Links paused by the upgrade** (an area that was OFF in 1.10) are listed in the upgrade report; resume them when
  wanted.

### Rollback (downgrade)

Every 1.10 table and setting comes back exactly. A downgrade is **refused** while 1.11 holds something going back
would lose; `NETMON_FORCE_DOWNGRADE=1` goes back anyway:

- `0055`: refused while a cloud resource is linked to the device list or a raw flow record is stored (forced: the
  cloud devices stay as ordinary devices; the links and raw records are dropped).
- `0054`: refused while a port setting is remembered for a port not seen since it left (forced: those remembered
  settings are dropped).
- `0053`: refused while a merged protection was stored, an exception was ended or a cmdlet acceptance was changed
  in 1.11.
- `0051`: refused while a device kind chosen in 1.11 cannot be expressed by the 1.10 fields.
- `0050`: refused while a template link, rule or override exists that only 1.11 made (forced: those sensors stay
  ordinary 1.10 sensors with `origin` set).

## Limits of this release's testing

Everything outside NetworkMonitor was **simulated**: no real AWS account (the repository's fake AWS and fixtures),
no real BMC (Redfish and IPMI simulators), no real Hyper-V host (a WinRM simulator), no real Linux server over SSH
beyond the SSH simulator, and no real switch or access point (snmpsim and the lab simulators). The upgrade from
1.10.0 was tested with seeded 1.10 data on TimescaleDB and plain PostgreSQL by the committed script
`tests/upgrade/upgrade_110.py` (seeded through the 1.10.0 API; credentials checked against the simulators; the
downgrade refusals and the forced downgrade included).

---

<a id="hebrew"></a>
## בקצרה (עברית)

> מועד השחרור: ייקבע בזמן השחרור.
>
> ‏1.11 מאחדת את התבניות, הגילוי ותחומי התשתית למודל אחד, והופכת את AWS לספק הראשון של שכבת ענן אחת. כל התכונות
> החדשות כבויות כברירת מחדל, ושום דבר לא נעצר ולא מתחיל בשדרוג. פרטים מלאים באנגלית למעלה.

## מודל תבניות אחד: קישורי תבנית (שלב A)

תבנית התקן (סכמה 1) ותבנית שירות (סכמה 2) מקושרות עכשיו להתקן באותה דרך: **קישור תבנית**, אחד לכל התקן, תבנית
ומופע. חיישן שהגיע מתבנית זוכר את הקישור שלו; התבנית מחזיקה את ההגדרה, והחיישן שומר רק את מה ששיניתם. סף שנשאר ריק
בחיישן הולך אחרי התבנית; סף שקבעתם נשאר שלכם גם אחרי עדכון. השדרוג כותב אירוע אחד למנהל ושומר דוח
(`GET /api/upgrade-report`, מוצג בדף `/upgrade-report` למנהלים).

## חיישן לכל שירות, סוג התקן אחד (שלב B)

שדה אחד לסוג ההתקן (H8), "הוספת חיישן" לפי סוג עם מועמדים שנקראים מההתקן, לשונית תבניות אחת לכל התקן, וניתוק עם
תצוגה מקדימה של כל חיישן (להשאיר כעצמאי, להשהות או להסיר).

## גילוי אחד (שלב C)

שורות טבלת SNMP, ממשקים ומופעים נמצאים במנגנון אחד. אובייקט שלא נמצא עוד מסומן **נעלם** והחיישנים שלו **מושהים
ונשמרים, ולעולם לא נמחקים בשקט** (H3). הסרה אחרי N ימים היא בחירה לכל כלל, וכל הסרה נרשמת כאירוע.

## פחות מתגים (שלב D)

חמשת מתגי התחומים ומתג פקודות הניהול הוסרו; ניטור של תחום מתחיל כשמקשרים תבנית שירות להתקן. קישור שהתחום שלו היה
כבוי ב-1.10 נשאר **מושהה** עם הצעה לחדש אותו, ושום דבר לא מתחיל מעצמו. ‏13 הגנות הפכו ל-8 (H2), אף אחת לא נחלשה;
מפתח ישן שהיה כבוי הופך לחריגה של התחום שלו. הכרטיסים, הדפים וסעיפי ההגדרות של SQL Server‏, Exchange ו-SharePoint
הוסרו (H1); שבע התבניות נשארות ואוספות. לוחות מחוונים וצוותי משתמשים נשארים שני מתגים (H6).

## איחוד נוסף (שלב G)

פרטי גישה ברשימה אחת (התחברויות משותפות הן שורות בפרופילי החיבור), חיבורי LDAP ברשימה אחת, "הוספת התקנים" במקום אחד,
ובריאות החיבורים גם ל-SNMP ול-SSH. **G-Q1 (הבעלים, 30.12.2026): הדף שומר על התנאי שלו** — הוא מוצג כשנעשה שימוש
בתשתית או כשמלאי הענן פעיל; התפריט של התקנה לרשת בלבד לא משתנה.

## שכבת ענן משותפת (שלב I)

‏`/api/aws/*` הוסר ללא הפניה (H10); שני מתגי ענן (H13): "מלאי ענן" ו"יומני תעבורה בענן"; חיפוש זרימות אחד עם שני
מקורות (H11) ורשומות זרימה גולמיות (כבוי); התקני ענן ברשימת ההתקנים (H12, כבוי), שמצורפים להתקן קיים רק כשגם כתובת
וגם השם תואמים; חיבורי VPN במלאי. הגדרות › AWS נקראת עכשיו הגדרות › **ענן**.

- משאב ענן שנמחק או לא נמצא מוריד עכשיו את חיישני מצב המשאב שלו לתקלה ומעלה התראה רגילה; התקן ענן מקושר עם חיישן
  פעיל נשאר פעיל כדי שהתקלה תיראה, והתקן בלי חיישן מושהה כמו קודם.
- הפעלת התקני הענן מרעננת את המלאי מיד; הכרטיס מציג את הרענון ואת הרענון הבא.
- דף ההתקן מציג את משאב הענן המקושר אליו (כרטיס חדש, רק כשמלאי הענן פועל).
- שורה שמתאימה להתקן לפי השם בלבד אומרת זאת עכשיו.
- אירועי הענן ושלבי הבדיקה מוצגים בעברית; בחיפוש הזרימות, שער NAT, מאזן עומסים או ממשק נקודת קצה נקראים על שם
  הבעלים שלהם.

## אוספי שרתים וחומרה (שלב E)

ארבעה אוספים לקריאה בלבד, כל אחד במתג משלו (כבוי): ‏Hyper-V ‏(WinRM), ‏Linux דרך SSH ‏(מפתח או סיסמה מוצפנת, H4),
‏Redfish ‏(GET בלבד) ו-IPMI ‏(H5). פרטים: [upgrade-notes-1.11-servers.md](upgrade-notes-1.11-servers.md).

‏IPMI ב-Windows: בלי ipmitool, אוסף ה-IPMI משתמש עכשיו בלקוח מובנה (pyghmi) עם אותן פקודות קריאה בלבד; ipmitool עדיין משמש היכן שהוא מותקן (ההגדרה `infra_ipmi_backend`).

## תבניות מקוננות (H7)

תבנית יכולה לכלול (`include:`) תבניות אחרות; העומק מוגבל בהגדרה `template_include_max_depth` ‏(3). אף תבנית מובנית
לא משתמשת בזה, ולכן דבר לא משתנה עד שקובץ ישתמש.

## שמות, הודעות וסגירה (שלב F)

- **ההודעות של המערכת עצמה בעברית:** הודעות מצב של חיישנים ואירועים שהמערכת כותבת (למשל "כבר לא קיים בהתקן",
  הערת מוני 32 הסיביות, סיכומי סנכרון התבניות) מוצגות בשפת המשתמש. הטקסט באנגלית נשאר הטקסט של ה-API, ושורות
  מלפני 1.11 מוצגות גם הן בעברית. כך גם אירועי הענן, ואירועי מקורות יומני הזרימה (מצב, מגבלות, שמירת רשומות) ושלבי
  הבדיקה של מקור יומני זרימה כשיומני התעבורה בענן פועלים; כשהם כבויים, האירועים האלה מוצגים בדיוק כמו קודם.
- **שמות:** "קישור תבנית" בכל הממשק (קישור תבנית / ניתוק); כרטיס התכונות נקרא "לוחות מחוונים, ענן ואוספי שרתים".
- **ייבוא לוח מחוונים:** "רכיב דורש תכונה כבויה (הגדרות › תכונות)", גם כשרכיב האיסוף של תבנית כבוי.
- **`/api/flows/top/*` ו-`/api/flows/series`:** ה-`limit` המרבי הוא ההגדרה `flow_top_limit_max` ‏(ברירת מחדל 100).
- **דף דוח השדרוג** (`/upgrade-report`, למנהלים, בעברית ובאנגלית): קישורי התבניות שהשדרוג יצר, חיישנים שנשארו
  עצמאיים והסיבה, קישורים מושהים, קישורים שהושהו כי מתג התחום הוסר, התקנים שסוגם לא הוכרע, חריגי הגנות ומוני
  הגילוי, וכל התקן מקושר. אירועי השדרוג ("שדרוג לגרסה 1.11: …") מוצגים בשפת המשתמש ומקשרים לדף (או להגנות).
- **טלפון:** הכותרת של כרטיס פרופילי החיבור לא מסתירה עוד את כפתור העמודות ב-390 פיקסלים.

## הערות שדרוג

- **מה הוסר:** ‏`/api/aws/*`, חמשת מתגי התחומים ומתג פקודות הניהול, שבעת מפתחות ההגנה שאוחדו, הכרטיסים והדפים של
  SQL Server‏, Exchange ו-SharePoint, הכרטיס הנפרד של ההתחברויות המשותפות, ושמות ה-`aws_*` הישנים של ההגדרות
  והמתגים (הערכים עברו לשמות החדשים).
- **מה לעשות:** להוסיף את פעולת הקריאה `ec2:DescribeVpnConnections` למדיניות של כל חשבון מלאי כדי לראות חיבורי VPN.
  התשובה כוללת את המפתחות המשותפים מראש של המנהרות: ‏NetworkMonitor משמיט אותם בזמן הקריאה ולעולם אינו שומר, רושם או
  מציג אותם; אם המדיניות שלכם אוסרת על הזהות הקוראת לראות אותם, השאירו את הפעולה בחוץ.
- **חזרה ל-1.10:** כל טבלה והגדרה של 1.10 חוזרת בדיוק. החזרה **נדחית** כל עוד 1.11 מחזיקה משהו שהחזרה תאבד (0055:
  התקן ענן מקושר או רשומת זרימה גולמית; 0054: הגדרת פורט שנזכרת לפורט שלא נראה; 0053, ‏0051, ‏0050: מה שרק 1.11
  יצרה); ‏`NETMON_FORCE_DOWNGRADE=1` חוזר בכל זאת.
- **מגבלות הבדיקה:** כל מה שמחוץ ל-NetworkMonitor היה **מדומה**: בלי חשבון AWS אמיתי, בלי BMC, ‏Hyper-V, מתג או
  נקודת גישה אמיתיים. השדרוג מ-1.10.0 נבדק עם נתוני 1.10 על TimescaleDB ועל PostgreSQL רגיל, בסקריפט
  `tests/upgrade/upgrade_110.py` שנמצא במאגר (כולל בדיקת הפרטים המוצפנים מול הסימולטורים, הסירובים לחזור ל-1.10 והחזרה
  הכפויה).
