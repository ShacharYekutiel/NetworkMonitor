# Upgrade notes — 1.11 shared cloud layer (stage I)

1.11 turns the AWS features of 1.10 into one provider-neutral cloud layer, with AWS as its first provider. Migration
0055 runs on upgrade. **Nothing stops or starts**: every connection, inventory account, traffic source, sensor and
flow exporter keeps its id, state and values; the toggles and settings keep their values under their new names;
stored secrets stay sealed exactly as they were. The flow-log record store is renamed, not copied, so the upgrade
takes seconds even with a large store. Contract details: `docs/api.md` and `docs/data-model.md`
§ "[1.11 stage I] Shared cloud layer".

## API clients: `/api/aws/*` is removed (no redirect)

A script or integration that calls `/api/aws/*` gets `404` after the upgrade and must move to the new paths. Bodies
and answers are unchanged unless noted.

| 1.10 | 1.11 |
|---|---|
| `/api/aws/connections`, `/api/aws/connections/{id}` (and `/default`, `/cert`, `/cert/csr`, `/cert/copy`) | `/api/cloud/connections`, `/api/cloud/connections/{id}` (and the same sub-paths) |
| `POST /api/aws/external-id` | `POST /api/cloud/external-id` |
| `POST /api/aws/connections/test` | `POST /api/cloud/test`, body + `"target": "connection"` |
| `POST /api/aws/connections/{id}/policies` | `POST /api/cloud/policy`, body + `"for": "connection", "connection_id": {id}` |
| `/api/aws/flowlogs/sources`, `/api/aws/flowlogs/sources/{id}` (and `/poll`) | `/api/cloud/traffic/sources`, `/api/cloud/traffic/sources/{id}` (and `/poll`) |
| `POST /api/aws/flowlogs/discover` | `POST /api/cloud/traffic/discover` |
| `POST /api/aws/flowlogs/test` | `POST /api/cloud/test`, body + `"target": "traffic_source"` |
| `POST /api/aws/flowlogs/policies` | `POST /api/cloud/policy`, body + `"for": "traffic_source"` |
| `POST /api/cloud/test` (inventory account) | unchanged (`target` defaults to `account`) |
| `GET /api/flows/cloud/filter`, `/records`, `/records.csv`, `/suggest`, `/records/status` | `GET /api/flows/search/…` with `source=cloud` |
| `GET /api/flows/device/filter`, `/records`, `/records.csv`, `/suggest`, `/records/status` | `GET /api/flows/search/…` with `source=device` |

The other cloud paths (`/api/cloud/accounts`, `resources`, `graph`, `changes`, `ip`, `lookup`, `status`, `refresh`,
`GET /api/cloud/policy`, `/api/flows/cloud/status`, `breakdown`, `entities`, `rr`, `exposure`) keep their paths.
API tokens are still refused on the connection, traffic-source and test paths (session only), as on `/api/aws/`.

## Toggles and settings renamed (values kept)

| 1.10 | 1.11 |
|---|---|
| feature `aws_inventory` (`feature_aws_inventory_enabled`) | `cloud_inventory` (`feature_cloud_inventory_enabled`), "Cloud inventory" |
| feature `aws_flow_logs` (`feature_aws_flow_logs_enabled`) | `cloud_traffic` (`feature_cloud_traffic_enabled`), "Cloud traffic logs" |
| `aws_inventory_*`, `aws_change_retention_days`, `aws_deleted_keep_days` | `cloud_inventory_*`, `cloud_change_retention_days`, `cloud_deleted_keep_days` |
| `aws_flowlogs_*` | `cloud_traffic_*` |

`PUT /api/settings` ignores keys it does not know, as it always has: a client that still sends an old key gets
`200` and **nothing changes**. Update such clients to the new keys. The AWS-only settings (`aws_cert_expiring_days`,
`aws_http_*`, `aws_stream_*`, `aws_metadata_timeout_s`) keep their names.

## What users see

- Settings › **AWS** is now Settings › **Cloud**, with one part per provider; old `?tab=aws` links open the Cloud
  tab.
- The transit gateway attachment sensor is now the **cloud resource state** sensor (same state, history and
  thresholds; its form shows provider, resource type, account, resource ID and location).
- Audit entries keep their 1.10 entity names (`aws_connection`, `aws_flowlog_source`, `aws_account`), so a search
  finds entries from before and after the upgrade.

## New, OFF by default

- **Cloud devices** (`cloud_inventory_devices_enabled`, Settings › Cloud › Cloud devices): cloud machines and
  gateways in the device list, joined to an existing device only when both an address and the name match one
  device; other matches wait for an admin. No sensor is ever added; a resource that disappears pauses its device.
- **Raw flow records** (`flow_records_enabled`, Settings › Flows): the on-prem flow search finds every NetFlow,
  IPFIX and sFlow record, not only the per-minute top conversations; kept `flow_records_retention_hours` (24) and
  at most `flow_records_max_per_day` (10 000 000) per day. About 100 bytes of disk per record.

## Downgrade to 1.10

`netmon migrate --to 0054` (or any 1.10 revision) reverses 0055 exactly: table, column and setting names come back,
the two 1.10 address tables are rebuilt with their rows. It is **refused** while a cloud device is linked or a raw
flow record is stored, because going back would lose them; set `NETMON_FORCE_DOWNGRADE=1` to go back anyway. The
devices created for cloud resources then stay as ordinary devices; the raw records and the cloud-device links are
dropped.

---

# הערות שדרוג — שכבת ענן משותפת ב-1.11 (שלב I)

ב-1.11 תכונות ה-AWS של 1.10 הופכות לשכבת ענן אחת שאינה תלויה בספק, ו-AWS הוא הספק הראשון שלה. בשדרוג רצה migration
0055. **שום דבר לא נעצר ולא מתחיל**: כל חיבור, חשבון מלאי, מקור תעבורה, חיישן ומייצא זרימות שומר את המזהה, המצב
והערכים שלו; המתגים וההגדרות שומרים את ערכיהם בשמות החדשים; סודות שמורים נשארים מוצפנים בדיוק כפי שהיו. מאגר רשומות
יומני הזרימה משנה שם ואינו מועתק, ולכן השדרוג לוקח שניות גם עם מאגר גדול. פרטי החוזה: `docs/api.md` ו-
`docs/data-model.md`, הסעיף "[1.11 stage I] Shared cloud layer".

## לקוחות API: ‏`/api/aws/*` הוסר (ללא הפניה)

סקריפט או חיבור שקורא ל-`/api/aws/*` יקבל `404` אחרי השדרוג ועליו לעבור לנתיבים החדשים (הטבלה באנגלית למעלה). גופי
הבקשות והתשובות לא השתנו, אלא אם צוין אחרת. הבדיקה והמדיניות של חיבור ושל מקור תעבורה עוברות ל-`POST /api/cloud/test`
(עם `target`) ול-`POST /api/cloud/policy` (עם `for`); החיפוש בזרימות עובר ל-`/api/flows/search/…` עם `source=device`
או `source=cloud`. אסימוני API עדיין נדחים בנתיבי החיבורים, מקורות התעבורה והבדיקה, כמו ב-`/api/aws/`.

## שמות מתגים והגדרות (הערכים נשמרים)

המתג `aws_inventory` נקרא עכשיו `cloud_inventory` ("מלאי ענן"), והמתג `aws_flow_logs` נקרא `cloud_traffic` ("יומני
תעבורה בענן"). ההגדרות `aws_inventory_*` ו-`aws_flowlogs_*` נקראות `cloud_inventory_*` ו-`cloud_traffic_*`. ‏
`PUT /api/settings` מתעלם ממפתח שאינו מכיר, כמו תמיד: לקוח ששולח עדיין מפתח ישן יקבל `200` ו**דבר לא ישתנה**. יש לעדכן
לקוחות כאלה למפתחות החדשים. ההגדרות שייחודיות ל-AWS שומרות את שמן.

## מה המשתמשים רואים

- הגדרות › **AWS** נקראת עכשיו הגדרות › **ענן**, עם חלק לכל ספק; קישורים ישנים עם `?tab=aws` פותחים את לשונית הענן.
- חיישן חיבור ה-Transit Gateway הוא עכשיו חיישן **מצב משאב ענן** (אותו מצב, היסטוריה וספים).
- רשומות הביקורת שומרות את שמות הישויות של 1.10, כך שחיפוש מוצא רשומות מלפני השדרוג ומאחריו.

## חדש, כבוי כברירת מחדל

- **התקני ענן** (`cloud_inventory_devices_enabled`): מכונות ושערים בענן ברשימת ההתקנים, מצורפים להתקן קיים רק כשגם
  כתובת וגם השם תואמים להתקן אחד; התאמות אחרות ממתינות למנהל. לעולם לא נוסף חיישן; משאב שנעלם משהה את ההתקן שלו.
- **רשומות זרימה גולמיות** (`flow_records_enabled`, הגדרות › זרימות): החיפוש בזרימות מקומיות מוצא כל רשומת NetFlow‏,
  IPFIX ו-sFlow, לא רק את השיחות המובילות בכל דקה; נשמרות `flow_records_retention_hours` ‏(24) שעות, ולכל היותר
  `flow_records_max_per_day` ‏(10,000,000) ביום. כ-100 בתים בדיסק לרשומה.

## חזרה ל-1.10

`netmon migrate --to 0054` מבטל את 0055 בדיוק: שמות הטבלאות, העמודות וההגדרות חוזרים, ושתי טבלאות הכתובות של 1.10
נבנות מחדש עם השורות שלהן. החזרה **נדחית** כל עוד התקן ענן מקושר או רשומת זרימה גולמית שמורה, כי החזרה תאבד אותם;
כדי לחזור בכל זאת יש להגדיר `NETMON_FORCE_DOWNGRADE=1`. ההתקנים שנוצרו למשאבי ענן נשארים אז התקנים רגילים.
