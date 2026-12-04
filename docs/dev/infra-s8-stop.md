# [infra-S8] Real-environment stop — custom script sensor (task S8-Q6) — DRAFT

Draft by the architect, 2026-12-04, in the structure of `infra-s7-stop.md`, written with the plan
(`docs/dev/infra-s8-plan.md`) and the contract (architecture § IT.13), before the build. QA completes it against the build
(S8-Q6).

**Basis:**
- infra-monitoring.md § 4.11 and decision **D11**: local files placed by an OS administrator, separate runner identity,
  OFF by default, admin only, audited, Nagios-compatible, a changed file stops until re-approved, a badge everywhere;
  not allowed: scripts pasted in the web UI, scripts run on targets;
- roadmap S8 row: "the owner's engineer tries his scripts";
- owner items 41–56, whose provisional defaults this round shows.

**Prerequisites:**
- a NetworkMonitor test build on **a throw-away database**, on the platform the owner will use (Docker, native Linux or
  native Windows; each platform the owner uses gets its own pass of steps 1–3);
- the feature `audit` ON (owner item 42);
- an OS administrator of the NetworkMonitor server (steps marked "OS admin"), and the engineer who asked for the
  feature with two or three of his own scripts.

Part A is the owner's script (Hebrew); Part B the same steps for the team. Step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted into a chat or a ticket.** A secret a script needs is typed only into NetworkMonitor's
  sensor form, or comes from a connection profile the admin granted.
- **The one exception, said plainly:** everywhere else NetworkMonitor only reads. A custom script is code: NetworkMonitor
  runs it but **cannot know what it does**. In this round the scripts must therefore be **read-only checks** chosen by
  the engineer; nothing that changes a server, a switch or a service.
- **A script can reach any host the runner's network allows.** NetworkMonitor's outbound-address protection does not
  cover scripts (owner item 56); the round says so to the engineer.
- Scripts run **on the NetworkMonitor server only**, never on the monitored servers; nobody pastes a script into the
  web page (the product does not allow it).
- Screenshots: NetworkMonitor and the server's file listing — **without passwords, user names or addresses**.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor לבדיקה, על **בסיס נתונים לבדיקה בלבד**.
- התכונה „יומן ביקורת” (Audit) מופעלת.
- מנהל מערכת ההפעלה של שרת NetworkMonitor (צעדים שמסומנים „אצל מנהל השרת”).
- המהנדס שביקש את התכונה, עם שניים–שלושה סקריפטים **לקריאה בלבד** שלו (למשל בדיקת פורט, בדיקת שירות ב-API).
- בערך שעתיים.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. הנחת הקבצים (אצל מנהל השרת)
1. להעתיק את הסקריפטים לתיקיית הסקריפטים:
   - Docker: `/etc/netmon/scripts` במחשב המארח;
   - Linux (התקנה רגילה): `/etc/netmon/scripts`;
   - Windows: `C:\Program Files\NetworkMonitor\scripts`.
2. הבעלים של הקבצים: root (ב-Windows: Administrators). ב-Linux: הרשאת הרצה (`chmod 755`).
3. לרשום את טביעת האצבע של כל קובץ: `sha256sum <file>` (ב-Windows: `Get-FileHash <file>`).

### 2. הפעלת „מריץ הסקריפטים” (אצל מנהל השרת)
המריץ מותקן אבל כבוי (פריט 41). להפעיל:
- Docker: `docker compose -f deploy/docker-compose.yml --profile scripts up -d`;
- Linux: `systemctl enable --now netmon-script-runner.socket`;
- Windows: בשירותים (services.msc) ‹ **NetMonScriptRunner** ‹ סוג הפעלה „אוטומטי” ‹ הפעלה.

### 3. הפעלת התכונה ובדיקת הבידוד
1. הגדרות ‹ תכונות ‹ **סקריפטים מותאמים** ‹ להפעיל.
2. הגדרות ‹ סקריפטים מותאמים: כרטיס „המריץ” צריך להראות **ירוק** בכל הבדיקות: זהות נפרדת, אין גישה לתיקיית הנתונים,
   אין הרשאת כתיבה לתיקיית הסקריפטים, ואין סיסמאות של המערכת בסביבת המריץ.
   אם בדיקה אחת אדומה — מופיע אירוע מערכת „מריץ הסקריפטים לא מבודד”, וכל חיישני הסקריפט „לא ידוע” עם הסיבה. סקריפט לא
   רץ בשום מקרה בתוך NetworkMonitor עצמו.
3. ביומן הביקורת: רשומה על הפעלת התכונה, עם השם שלכם והשעה.

### 4. אישור קובץ
1. ברשימת הקבצים: הסקריפטים מצעד 1 מופיעים כ„לא מאושר”.
2. טביעת האצבע ברשימה זהה לזו שרשמתם בצעד 1.
3. לאשר קובץ אחד. לקרוא את ההודעה בחלון האישור (NetworkMonitor לא יכול לדעת מה הסקריפט עושה).
4. ביומן הביקורת: שם הקובץ וטביעת האצבע — בלי תוכן הקובץ.

### 5. חיישן סקריפט
1. בהתקן שהסקריפט בודק: חיישן חדש מסוג **סקריפט מותאם**; לבחור את הקובץ המאושר.
2. פרמטרים: כפי שהמהנדס מריץ אותו ידנית; במקום כתובת ההתקן להשתמש ב-`{host}`.
3. „הרצת בדיקה” — ואז לשמור.
4. להשוות למה שהמהנדס מקבל כשהוא מריץ את הסקריפט ידנית על אותו שרת: אותו מצב (תקין / אזהרה / תקלה), אותה הודעה,
   ואותם ערכים (ערוצים) בגרף.
5. אם הסקריפט מחזיר ספים (warn / crit) — לבדוק שהם הופיעו כספי ברירת מחדל בערוצים, ושאפשר לשנות אותם.
   ספים שמתחילים ב-`@` („התראה בתוך טווח”) לא מוחלים אוטומטית: הערוץ מציג את הטווח של הסקריפט והערה. המצב של החיישן
   עדיין נקבע לפי קוד היציאה של הסקריפט, כך שההתראות ממשיכות לעבוד; ואפשר להגדיר לערוץ כזה ספים ידנית.

### 6. סיסמה לסקריפט (רק אם אחד הסקריפטים צריך סיסמה)
1. בחלון האישור של הקובץ: „מקבל סיסמה דרך משתנה סביבה” (או stdin).
2. בחיישן: פרמטר מסוג „סוד”; להקליד את הסיסמה **רק בטופס**. אפשרות אחרת: פרופיל חיבור שאושר לסקריפטים בדף הסקריפטים
   (פריט 44).
3. צפוי: הסיסמה לא מופיעה בשום מקום — לא בפרטי החיישן, לא ביומן הביקורת ולא בפלט. אם הסקריפט מדפיס אותה, רואים `****`.
4. אצל מנהל השרת, בזמן ריצה: רשימת התהליכים (`ps -ef` או Task Manager ‹ Details ‹ Command line) — הסיסמה לא מופיעה בשורת
   הפקודה.

### 7. מגבלות
1. סקריפט שנתקע (או פרמטר שגורם לו לחכות): אחרי 30 שניות החיישן מראה „הזמן הסתיים” ושם ההגדרה (פריט 48: „לא ידוע”,
   ואפשר לבחור „תקלה” בחיישן).
2. לרשום: האם 30 שניות מספיקות לסקריפטים שלכם, והאם מרווח מינימלי של 60 שניות מתאים.

### 8. קובץ שהשתנה
1. אצל מנהל השרת: להוסיף שורת הערה לסקריפט המאושר.
2. צפוי: עד 5 דקות (או בריצה הבאה) — הקובץ „השתנה”, והחיישן „לא ידוע: הסקריפט השתנה — יש לאשר שוב”. הסקריפט **לא
   רץ**.
3. לאשר שוב — החיישן חוזר לעבוד. ביומן הביקורת: טביעת האצבע הישנה והחדשה.

### 9. הסימון „סקריפט מותאם”
לבדוק שהסימון מופיע: ברשימת החיישנים, בדף ההתקן, בדף החיישן, בלוח מחוונים (להוסיף את החיישן לווידג'ט), בדוח, ובהתראה
(אם מוגדרת התראה — פריט 50).

### 10. כיבוי ותקלה במריץ
1. לכבות את התכונה: החיישנים „לא ידוע: התכונה כבויה”; הקבצים והאישורים נשמרים. להפעיל שוב — הכול חוזר.
2. לכבות את „יומן ביקורת”: מופיעה שאלת אישור שהסקריפטים ייעצרו. אחרי האישור: בדף התכונות „סקריפטים מותאמים” מסומן
   „לא פעיל — דורש יומן ביקורת”, והחיישנים „לא ידוע” עם הסיבה (יומן הביקורת כבוי). להפעיל את יומן הביקורת שוב — הכול
   חוזר, וביומן הביקורת רשומות „לא פעיל” ו„הופעל מחדש”.
3. אצל מנהל השרת: לעצור את המריץ. צפוי: החיישנים „לא ידוע: מריץ הסקריפטים לא זמין”, והכרטיס בדף מראה איך להפעיל
   אותו. להפעיל שוב.

### 11. הסקריפטים של המהנדס
לכל סקריפט נוסף של המהנדס: האם עבד כמו בהרצה ידנית? אם לא — מה חסר (כלי שלא מותקן במריץ, הרשאה, רשת). ב-Docker:
לרשום כלים חסרים (פריט 46).

### 12. החזרת המצב
- לכבות את התכונה ולעצור את המריץ (אם לא רוצים להשאיר);
- להסיר את קבצי הבדיקה מתיקיית הסקריפטים (אצל מנהל השרת).

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם |
|---|---|---|---|---|
| 2 | המריץ הופעל | פועל | | |
| 3 | בדיקות הבידוד; רשומת ביקורת | הכול ירוק; יש רשומה | | |
| 4 | טביעת אצבע; אישור; ביקורת | זהה; בלי תוכן הקובץ | | |
| 5 | מצב, הודעה, ערוצים מול הרצה ידנית | זהים | | |
| 6 | סיסמה: פרטים, ביקורת, פלט, רשימת תהליכים | לא מופיעה בשום מקום | | |
| 7 | הזמן הסתיים; 30 / 60 שניות מתאימים? | הודעה עם שם ההגדרה | | |
| 8 | קובץ שהשתנה | לא רץ עד אישור חוזר | | |
| 9 | סימון „סקריפט מותאם” | בכל המקומות | | |
| 10 | כיבוי; יומן ביקורת כבוי; מריץ עצור | „לא ידוע” עם הסיבה; „לא פעיל — דורש יומן ביקורת” | | |
| 11 | הסקריפטים של המהנדס | עובדים / מה חסר | | |
| 12 | החזרת המצב | הוחזר | | |

---

## Part B — the same steps in English (team)

| Step | Proves / answers (all **unverified** until this round unless noted) | Recorded in |
|---|---|---|
| 1 | the per-platform directory, ownership and mode the guide gives are what an OS admin actually does; `custom_scripts_require_admin_owned` accepts them (no false refusal, e.g. Windows inherited ACLs) | S8-AR guide; IT.13 |
| 2 | starting the runner per platform (compose profile, socket unit, Windows service under a virtual account — S8-D1 (5)); item 41 | S8-D2…D4 |
| 3 | **NL-S / NL-5 / NL-7 (c)** on the real platform: `hello` reports a separate identity, the data directory unreadable, the scripts directory not writable by app or runner, `runner_env_clean`; a failing check → a `custom_script_runner` event and every script sensor `unknown`, never an in-process run; toggle audit with `audit` ON (item 42) | IT.13 isolation note |
| 4 | listing hash = `sha256sum` / `Get-FileHash`; approval audit holds path, hash, size, secret mode, no content (item 51) | api § [infra-S8] |
| 5 | Nagios / JSON contract on real plugins: status, first line, perf data → channels, units, default thresholds from Nagios ranges (an `@` range: not applied, note shown, status still from the exit code, thresholds settable by hand); `{host}` placeholder and the egress check (NL-2) | S8-01 fixtures |
| 6 | **NL-1 / NL-3** with a real secret: env / stdin delivery, masking (plain and encodings), never in argv (process list), never in audit / API; granted profile path (item 44) | `tests/sim/scripts` |
| 7 | default timeout and interval floor fit real scripts; timeout status (item 48); limits messages name their settings | items 48; settings table |
| 8 | changed file stops before the next run and within `scan_interval_s`; re-approval resumes; audit shows both hashes (item 43) | IT.13 |
| 9 | badge in every listed place; notification marker (item 50) | S8-F3 |
| 10 | feature OFF = `unknown` "feature off", data kept; `audit` OFF while scripts ON = confirm, "Inactive — requires the audit log", sensors `unknown` naming the cause, audit `inactive` / `reactivated` (NL-11, item 42); runner down = `unknown` "script runner not reachable" with the start hint | § 9.1 row |
| 11 | the engineer's long-tail scripts on the owner's platform; tools missing in the Docker runner (item 46); network reach of the runner's own network `netmon-scripts` and how to tighten it (items 47, 56; NL-6) | items 46, 47, 56 |

**Checked by the team during this round without asking the owner:** the runner's own log shows file names, hash
prefixes, durations and exit codes only (no argv values, env, stdin or output); the app's log and the WS frames during
the round hold no secret marker; on Linux `/proc/<pid>/environ` of a running script is readable only by the runner's
identity, not by the app's.

**Not asked of the owner, on purpose:**
- any password in a chat, a ticket or on a command line;
- pasting a script into the web page (not possible), or running a script on a monitored server;
- any script that changes something (the round uses read-only checks only);
- giving the runner root / Administrator rights, `NET_RAW`, or the data volume;
- turning off the changed-file stop or the isolation check (not switchable in S8, item 43);
- the `--keep-free-text` capture option (script sensors are not captured).
