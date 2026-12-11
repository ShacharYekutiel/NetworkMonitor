Merged into docs/release-notes-1.10.md

# 1.10.0 — VPC Flow Logs search: release-notes draft

> Draft text for `docs/release-notes-1.10.md` (merged there when milestone C lands). Design: architecture.md
> § 15.2.21–15.2.33; API: api.md § 1.10.0 search; data model: data-model.md § 1.10.0 search. Milestones:
> A record store, B search, C requests vs replies.

## English

### Search VPC Flow Logs (feature `aws_flow_logs`, OFF by default; record storage OFF by default per source)

Search flow logs inside NetworkMonitor by names, IP, port and direction, and get the answer in seconds: no CloudWatch
query, no ENI-id hunting, no per-scan cost. Every search runs on NetworkMonitor's own database; nothing is sent to AWS.

- **Record storage per source.** In *Settings → AWS → VPC Flow Logs*, a source can keep every flow-log record as AWS
  wrote it (*Store records for search*, OFF by default). The source **Test** estimates the volume before you turn it
  on (records a day and the space at the retention). The source card shows the records stored today, the space they
  take and a warning when the daily budget is reached. Settings, each with its reason: retention (72 h), daily record
  budget per source (unlimited), compress after (6 h, TimescaleDB only: 8–15× smaller). The per-minute summaries keep
  working exactly as before, whatever the budget.
- **One search bar** above the Flows page (AWS scope) that applies to the whole page: the chart, top talkers,
  applications, conversations, the breakdown and the new **records table** (one row per AWS record; an address shows
  its instance name when known: `10.0.1.10 (web-1)`). Build a filter by picking a field and typing (autocomplete from
  the inventory: `web` → web-1, web-2, Subnet web-a), by clicking any value in a table (Alt-click excludes it), or by
  typing an expression with AND, OR, NOT and parentheses — an error is marked exactly where it is. Examples:
  `instance = web-1`, `dst_ip = 10.0.3.15 AND dst_port = 5432`, `dst_port IN (22, 3389) AND NOT src_ip = 10.0.0.0/8`.
- **Save and share:** filters saved by name; the filter is in the page URL (send the link, a colleague sees the same);
  CSV export (direct, or in the background for large results).
- **Requests vs replies.** When the filter narrows to one port or one conversation, a chart shows the requests and the
  replies over time; a window with requests and no or far fewer replies is red: "received 900 packets, sent 560
  replies (62%)". Click it to open the records of those minutes. With TCP flags in the format, connection attempts
  (SYN) without SYN-ACK are shown too. The red threshold is a setting (80 %).
- **Honest limits, on the page:** AWS counts packets per 1- or 10-minute window (not single packets; 1-minute windows
  recommended); no content; the cloud side only; AWS delivers with a few minutes' lag; NODATA / SKIPDATA windows are
  shown as missing data; records older than the retention can be filtered only by account, region, VPC, subnet, ENI,
  source and ACCEPT / REJECT (from the summaries), and the page marks that boundary; names need the AWS inventory.
- **Upgrade:** migration `0048` adds the record table (empty) and the per-source switch (OFF). Nothing changes until
  you turn storage on for a source.

## עברית

### חיפוש ביומני הזרימה של VPC (התכונה `aws_flow_logs` כבויה כברירת מחדל; שמירת רשומות כבויה כברירת מחדל בכל מקור)

מחפשים ביומני הזרימה בתוך NetworkMonitor לפי שמות, IP, פורט וכיוון, ומקבלים תשובה בתוך שניות: בלי שאילתות
CloudWatch, בלי לחפש מזהי ENI ובלי עלות לכל סריקה. כל חיפוש רץ על מסד הנתונים של NetworkMonitor; דבר אינו נשלח ל-AWS.

- **שמירת רשומות לכל מקור.** ב*הגדרות ← AWS ← יומני זרימה של VPC* אפשר לשמור כל רשומה כפי ש-AWS כתב אותה
  (*שמירת רשומות לחיפוש*, כבוי כברירת מחדל). **בדיקת** המקור מעריכה את הנפח לפני ההפעלה (רשומות ביום והנפח בזמן
  השמירה). כרטיס המקור מציג כמה רשומות נשמרו היום, כמה מקום הן תופסות ואזהרה כשהתקציב היומי נוצל. הגדרות, כל אחת עם
  הסיבה שלה: זמן שמירה (72 שעות), תקציב רשומות יומי לכל מקור (ללא הגבלה), דחיסה אחרי (6 שעות, TimescaleDB בלבד:
  קטן פי 8–15). הסיכומים לפי דקה ממשיכים לעבוד בדיוק כמו קודם, בכל תקציב.
- **שורת חיפוש אחת** מעל דף התעבורה (תחום AWS) שחלה על כל הדף: הגרף, המדברים המובילים, היישומים, השיחות, הפילוח
  ו**טבלת הרשומות** החדשה (שורה לכל רשומת AWS; ליד כתובת מופיע שם המכונה כשהוא ידוע: `10.0.1.10 (web-1)`). בונים
  סינון בבחירת שדה והקלדה (השלמה אוטומטית מהמלאי: `web` ← web-1, web-2, Subnet web-a), בלחיצה על ערך בטבלה (Alt+לחיצה
  מחריגה אותו), או בהקלדת ביטוי עם AND, OR, NOT וסוגריים — שגיאה מסומנת בדיוק במקומה.
- **שמירה ושיתוף:** סינונים נשמרים בשם; הסינון נמצא בכתובת הדף (שולחים קישור, והעמית רואה אותו דבר); ייצוא ל-CSV
  (ישיר, או ברקע לתוצאות גדולות).
- **בקשות מול תשובות.** כשהסינון מצטמצם לפורט אחד או לשיחה אחת, גרף מציג בקשות ותשובות לאורך הזמן; חלון עם בקשות
  וללא תשובות, או עם הרבה פחות תשובות, מסומן באדום: „התקבלו 900 מנות, נשלחו 560 תשובות (62%)”. לחיצה פותחת את
  הרשומות של אותן דקות. כשבפורמט יש דגלי TCP מוצגים גם ניסיונות התחברות (SYN) ללא SYN-ACK. סף האדום הוא הגדרה (80%).
- **מגבלות גלויות בדף:** AWS סופר מנות בחלונות של דקה או 10 דקות (לא מנות בודדות; מומלץ חלון של דקה); אין תוכן; צד
  הענן בלבד; AWS מוסר באיחור של כמה דקות; חלונות NODATA / SKIPDATA מוצגים כנתונים חסרים; לפני זמן השמירה אפשר לסנן
  רק לפי חשבון, אזור, VPC, תת-רשת, ENI, מקור ו-ACCEPT / REJECT (מהסיכומים), והדף מסמן את הגבול; שמות דורשים את מלאי AWS.
- **שדרוג:** ההגירה `0048` מוסיפה את טבלת הרשומות (ריקה) ואת המתג לכל מקור (כבוי). דבר אינו משתנה עד שמפעילים שמירה
  במקור.

---

## On-prem flows (NetFlow, IPFIX, sFlow) — search / זרימות מקומיות — חיפוש

> Draft for the same release notes (owner item ש1). Design: architecture.md § 15.2.34; API: api.md § "[1.10.0
> search] On-prem flows"; data model: data-model.md § "[1.10.0 search, on-prem]". No migration.

### English — Search for on-prem flows: off by default

**Search for on-prem flows is off by default; turn it on in Settings › Flows › "Search for on-prem flows".** While it
is off, the Flows page and its API are exactly as in 1.9. Once on, the Flows page's **On-prem** view (NetFlow v5 /
v9, IPFIX, sFlow) gets the same search as the AWS view, over the data NetworkMonitor already keeps — nothing new is
stored. The search limits (time limit, searches at once, CSV size) are on the same Settings › Flows tab while it is
on.

- **One search bar** above the page: pick a field and type (autocomplete from your devices and interfaces), click any
  value in a table (Alt-click excludes it), or type an expression with AND, OR, NOT and parentheses — an error is
  marked exactly where it is. Fields: source / destination / either IP or CIDR, ports and ranges, protocol,
  **exporter** (a device name or the exporter address) and **input / output interface** (ifName, ifAlias or ifIndex).
  Examples: `exporter = core-sw AND port = 443`, `out_if = Gi0/3 AND NOT ip = 10.0.0.0/8`,
  `dst_port IN (22, 3389)`.
- **Conversations per minute** table for the matching traffic, with the exporter, the interfaces in → out, the
  service port and the volume; CSV export (direct, or in the background for large results).
- **Save and share:** saved filters by name (kept apart from the AWS view's), the filter and the time range in the
  page URL, and a **Custom** time range next to the presets.
- **Honest limits, on the page:** on-prem flows are kept as summaries — per exporter and minute the top conversations
  (setting `flow_top_conversations`, 500); smaller flows are added to "other" and a filter cannot find them (the page
  shows how much traffic that is). Only the service port is kept (not the client's), no TCP flags, direction or
  accept / reject, and conversations are kept `flow_raw_retention_hours` (24 h): before that, the totals without a
  filter still cover the whole range. With sampling, volumes are estimates.
- **With the search on and no filter, the page shows the same numbers as before**; the exporter and side selectors and
  the Interfaces tab are unchanged (new: the bar, the Custom range and clickable values).

### עברית — חיפוש בזרימות מקומיות: כבוי כברירת מחדל

**החיפוש בזרימות מקומיות כבוי כברירת מחדל; מפעילים אותו בהגדרות › תעבורה › „חיפוש בזרימות מקומיות”.** כל עוד הוא כבוי,
דף התעבורה וה-API שלו בדיוק כמו בגרסה 1.9. אחרי ההפעלה, תצוגת **מקומי** בדף התעבורה (NetFlow v5 / v9, IPFIX, sFlow)
מקבלת את אותו חיפוש כמו תצוגת AWS, על הנתונים ש-NetworkMonitor כבר שומר — דבר חדש אינו נשמר. מגבלות החיפוש (מגבלת זמן,
חיפושים בו-זמניים, גודל CSV) מופיעות באותה לשונית הגדרות › תעבורה כל עוד החיפוש פעיל.

- **שורת חיפוש אחת** מעל הדף: בוחרים שדה ומקלידים (השלמה אוטומטית מההתקנים והממשקים שלכם), לוחצים על ערך בטבלה
  (Alt+לחיצה מחריגה אותו), או מקלידים ביטוי עם AND, OR, NOT וסוגריים — שגיאה מסומנת בדיוק במקומה. שדות: IP או CIDR
  של מקור / יעד / כל צד, פורטים וטווחים, פרוטוקול, **מייצא** (שם התקן או כתובת המייצא) ו**ממשק כניסה / יציאה**
  (ifName, ifAlias או ifIndex). דוגמאות: `exporter = core-sw AND port = 443`,
  `out_if = Gi0/3 AND NOT ip = 10.0.0.0/8`, `dst_port IN (22, 3389)`.
- טבלת **שיחות לפי דקה** לתעבורה המתאימה, עם המייצא, הממשקים (כניסה ← יציאה), פורט השירות והנפח; ייצוא ל-CSV
  (ישיר, או ברקע לתוצאות גדולות).
- **שמירה ושיתוף:** סינונים נשמרים בשם (בנפרד מאלה של תצוגת AWS), הסינון וטווח הזמן נמצאים בכתובת הדף, וטווח זמן
  **מותאם** לצד הטווחים הקבועים.
- **מגבלות גלויות בדף:** זרימות מקומיות נשמרות כסיכומים — לכל מייצא ובכל דקה השיחות המובילות (ההגדרה
  `flow_top_conversations`, 500); זרימות קטנות יותר מצטרפות ל„אחר” וסינון לא ימצא אותן (הדף מציג כמה תעבורה זו). נשמר
  רק פורט השירות (לא של הלקוח), אין דגלי TCP, כיוון או accept / reject, והשיחות נשמרות `flow_raw_retention_hours`
  (24 שעות): לפני כן, הסיכומים בלי סינון עדיין מכסים את כל הטווח. בדגימה, הנפחים הם הערכה.
- **כשהחיפוש פעיל ואין סינון, הדף מציג את אותם מספרים כמו קודם**; בוררי המייצא והצד ולשונית הממשקים לא השתנו (חדש:
  שורת החיפוש, טווח מותאם וערכים לחיצים).

---

## The assistant and the flow search / העוזר וחיפוש התעבורה

> Draft for the same release notes (owner item ש6, the flows part). Design: architecture.md § 15.2.35; tools:
> api.md § [3b] Tools. No migration, no new setting.

### English — Ask the assistant about flows

**Nothing changes while the flow search is off.** When the assistant is on and **VPC Flow Logs** (`aws_flow_logs`) or
the **search for on-prem flows** (`flows_device_search_enabled`) is on, the assistant can read the flow search too —
read-only, with the same filter language, limits and permissions as the Flows page:

- **Search flows:** "who talked to port 3343 in the last hour?", "top conversations of `exporter = core-sw AND
  out_if = Gi0/3` today" — a short summary (top talkers, applications or conversations and the totals), never a dump
  of records. It says how far back records reach and, on-prem, how much traffic is too small to search.
- **Requests vs replies** (AWS only): "are the requests on port 3343 being answered?" — the red windows as "received
  900, replied 560 (62%)", the minutes AWS did not deliver as **missing data** (never as zero traffic), and SYN
  without SYN-ACK when the records carry TCP flags. On-prem flows have no requests-vs-replies view, and the assistant
  says so.
- **Explain a filter:** where an expression is wrong (the exact position), which names are ambiguous and their
  candidates, and whether requests vs replies are available for it.
- The assistant never sees a bucket, prefix, log group, connection or key — the flow-log source by name only — and it
  treats names from AWS tags and device names as data, not instructions. Its searches share the page's time limit
  and "searches at once" limit (Settings › Flows / AWS).

### עברית — שאלו את העוזר על התעבורה

**דבר אינו משתנה כל עוד חיפוש התעבורה כבוי.** כשהעוזר פעיל ו**יומני הזרימה של VPC** (`aws_flow_logs`) או **החיפוש
בזרימות מקומיות** (`flows_device_search_enabled`) פעילים, העוזר יכול לקרוא גם את חיפוש התעבורה — לקריאה בלבד, באותה
שפת סינון, אותן מגבלות ואותן הרשאות כמו בדף התעבורה:

- **חיפוש בתעבורה:** „מי דיבר עם פורט 3343 בשעה האחרונה?”, „השיחות המובילות של
  `exporter = core-sw AND out_if = Gi0/3` היום” — סיכום קצר (המדברים, היישומים או השיחות המובילים והסכומים), אף פעם
  לא שפיכה של רשומות. העוזר מציין עד כמה אחורה יש רשומות, ובזרימות מקומיות — כמה תעבורה קטנה מכדי שיהיה אפשר לחפש בה.
- **בקשות מול תשובות** (AWS בלבד): „האם הבקשות לפורט 3343 נענות?” — החלונות האדומים בנוסח „התקבלו 900, נענו 560
  (62%)”, הדקות ש-AWS לא מסר כ**נתונים חסרים** (אף פעם לא כאפס תעבורה), ו-SYN ללא SYN-ACK כשהרשומות כוללות דגלי TCP.
  לזרימות מקומיות אין תצוגת בקשות מול תשובות, והעוזר אומר זאת.
- **הסבר סינון:** איפה ביטוי שגוי (המיקום המדויק), אילו שמות אינם חד-משמעיים ומה המועמדים, והאם בקשות מול תשובות
  זמינות עבורו.
- העוזר אינו רואה אף פעם bucket, prefix, log group, חיבור או מפתח — את מקור יומני הזרימה רק לפי שמו — ומתייחס לשמות
  מתגיות AWS ולשמות התקנים כנתונים ולא כהוראות. החיפושים שלו חולקים עם הדף את מגבלת הזמן ואת מגבלת „חיפושים בו-זמניים”
  (הגדרות › תעבורה / AWS).

## Internet exposure (Flows › AWS) — off by default

### English

**Nothing changes until you turn it on.** A new setting, **Show the Internet exposure view**
(`flows_exposure_enabled`, Settings › AWS › VPC Flow Logs › Limits, group "Internet exposure"), adds an **Internet
exposure** tab to Flows › AWS. It needs VPC Flow Logs on and at least one flow-log source with **Store records for
search** on; it reads only the stored records (nothing is asked of AWS).

- **Which of my ENIs do public addresses reach, and on which port?** One row per ENI, protocol and destination port
  for the page's time range: the target (instance name and ENI), the port, how many distinct public addresses tried,
  the ACCEPT / REJECT split (packets and bytes), the bytes and the first and last time seen.
- **Sensitive ports first** — remote access (SSH, RDP, VNC, WinRM, Telnet), Windows file sharing, databases, caches,
  search engines and the Docker API — marked with a sign and the word. The list is a setting (Sensitive ports).
- **Who knocked:** each row expands to its top public sources ("and 12 more"; how many is a setting).
- **Open in search** puts the row's exact filter in the search bar with the same time range, so the records table shows
  exactly the records counted in the row; **Save filter** keeps it among your saved filters. **Export CSV** as
  everywhere (direct or as a background export).
- "Public" means: not a private range (10/8, 172.16/12, 192.168/16, CGNAT 100.64/10, IPv6 unique-local), not
  link-local, loopback, multicast or unspecified, and not inside your **Named CIDR blocks** (same settings card).
- **What it cannot tell:** it is the cloud side only; a flow log shows connection attempts, not whether a service was
  exploited; names need the AWS inventory. Traffic through a load balancer may show the balancer's address.
- Records AWS delivered late are counted too: they are real connection attempts.
- When no source stores records, the tab says so and how to turn storage on. While the setting is off, the tab is not
  shown and the page and its API are exactly as before.

### עברית

**דבר אינו משתנה עד שמפעילים.** הגדרה חדשה, **הצגת תצוגת החשיפה לאינטרנט** (`flows_exposure_enabled`, הגדרות › AWS ›
VPC Flow Logs › מגבלות, קבוצה „חשיפה לאינטרנט”), מוסיפה ל-Flows › AWS לשונית **חשיפה לאינטרנט**. היא דורשת שיומני
הזרימה של VPC יהיו פעילים ושלפחות למקור יומני זרימה אחד תהיה מופעלת **שמירת רשומות לחיפוש**; היא קוראת רק את
הרשומות השמורות (שום דבר לא נשאל מ-AWS).

- **לאילו ENI שלי מגיעות כתובות ציבוריות, ובאיזה פורט?** שורה לכל ENI, פרוטוקול ופורט יעד בטווח הזמן של הדף: היעד (שם
  המכונה וה-ENI), הפורט, כמה כתובות ציבוריות שונות ניסו, החלוקה בין ACCEPT ל-REJECT (מנות ובתים), הבתים, ומתי נראה
  לראשונה ולאחרונה.
- **פורטים רגישים תחילה** — גישה מרחוק (SSH,‏ RDP,‏ VNC,‏ WinRM,‏ Telnet), שיתוף קבצים של Windows, מסדי נתונים,
  מטמונים, מנועי חיפוש וממשק Docker — מסומנים בסימן ובמילה. הרשימה היא הגדרה (פורטים רגישים).
- **מי דפק בדלת:** כל שורה נפתחת למקורות הציבוריים המובילים שלה („ועוד 12”; כמה מוצגים — הגדרה).
- **פתיחה בחיפוש** מכניסה את הסינון המדויק של השורה לסרגל החיפוש עם אותו טווח זמן, כך שטבלת הרשומות מציגה בדיוק את
  הרשומות שנספרו בשורה; **שמירת סינון** שומרת אותו בסינונים השמורים שלך. **ייצוא ל-CSV** כמו בכל מקום (ישיר או
  ייצוא ברקע).
- „ציבורי” פירושו: לא טווח פרטי (10/8,‏ 172.16/12,‏ 192.168/16,‏ CGNAT 100.64/10, כתובות IPv6 מקומיות ייחודיות), לא
  link-local,‏ loopback,‏ multicast או כתובת לא מוגדרת, ולא בתוך **גושי ה-CIDR בעלי השם** שלך (באותו כרטיס הגדרות).
- **מה היא לא יכולה לספר:** צד הענן בלבד; יומן זרימה מראה ניסיונות התחברות, לא אם שירות נוצל; שמות דורשים את מלאי
  AWS. תעבורה דרך מאזן עומסים עשויה להציג את כתובת המאזן.
- גם רשומות ש-AWS מסר באיחור נספרות: אלה ניסיונות התחברות אמיתיים.
- כשאף מקור אינו שומר רשומות, הלשונית אומרת זאת ומסבירה איך להפעיל את השמירה. כל עוד ההגדרה כבויה, הלשונית אינה
  מוצגת והדף וה-API שלו בדיוק כמו קודם.
