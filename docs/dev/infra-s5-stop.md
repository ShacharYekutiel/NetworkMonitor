# [infra-S5] Real-environment stop — SQL Server (task S5-Q3) — DRAFT

Draft by the architect, 2026-12-04, in the structure of `infra-s3-stop.md`. **It is written before the S5 build
exists**: against the plan `docs/dev/infra-s5-plan.md`, whose contract (S5-AR0) is still to be written. QA completes
this file against the build (S5-Q3), so step wording follows the real screens.

**Basis:**
- infra-monitoring.md § 4.7.5 (versions, topologies, queries, the minimum login) and § 11 (SQL Server: the owner's
  version is **unconfirmed**; owner item 23 asks);
- owner items 19–23 of `docs/dev/infra-pending-owner.md`, whose provisional defaults this round shows (each step names
  the item it shows).

Every query in § 4.7.5 is from recollection and **unverified** per version: each one has a step here. Results go into
infra-monitoring.md § 12. `verified: true` is set only for the owner's version and edition.

Part A is the owner's script (Hebrew); Part B the same steps for the team. Step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere.**
  - The SQL login's password is typed only into SQL Server Management Studio, when the DBA creates the login, and
    into NetworkMonitor's credential form.
  - With Windows authentication no new password exists at all.
- NetworkMonitor never changes anything on the instance. It runs only the fixed `SELECT` statements shipped with the
  product, each checked before it is sent.
- Everything that changes something is done **by the owner's DBA, by hand**, in a test database or on a test
  instance only, and is undone at the end (step 14). That covers creating the login and its grants, the optional
  failing test job, the optional blocking test, and the optional `sysadmin` test.
- A step that is not safe is skipped and marked "not done" with the reason.
- Screenshots: only of NetworkMonitor and SSMS lists. Database names may be replaced.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor לבדיקה, על **בסיס נתונים לבדיקה בלבד** (docs/dev/infra-team.md, „Migrations”).
- ‏DBA (אתם או מי שתמנו), לצעדים שמסומנים „אצל ה-DBA”.
- **מופע SQL Server אחד לבדיקה** (רצוי לא מופע ייצור קריטי). לרשום: גרסה, מהדורה (Standard / Enterprise / Express),
  Windows או Linux, שם המופע (או „ברירת מחדל”), והפורט. ראו פריט 23.
- אם יש: מופע באשכול (FCI) ש-S4 כבר מנטר את האשכול שלו, או קבוצת Always On (AG).
- (אופציונלי) מסד נתונים לבדיקה, שמותר ליצור בו משימת Agent שנכשלת ולייצר בו חסימה קצרה.
- בערך שעתיים.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. חשבון קריאה בלבד (אצל ה-DBA)
לפי `docs/setup/sqlserver-read-access.he.md` (הצוות שולח אותו יחד עם הגרסה). בקצרה, ב-SSMS:
1. Login חדש, למשל `netmon_ro`, עם הסיסמה (מקלידים **רק** ב-SSMS ובטופס של NetworkMonitor). אפשר גם Login של
   חשבון הדומיין מסבב S3.
2. הרשאות שרת: `VIEW SERVER STATE`, `VIEW ANY DEFINITION`, `CONNECT ANY DATABASE`.
3. ב-`msdb`: משתמש ל-Login, חבר ב-`SQLAgentReaderRole`, עם `SELECT` על `dbo.backupset`.
4. **לא** `sysadmin`, ולא `db_owner` באף מסד.

### 2. בדיקה מקומית של ההרשאות (אצל ה-DBA; קריאה בלבד)
להריץ ב-SSMS את `check-netmon-login.sql` (מ-`deploy/sqlserver-read-access`) עם שם ה-Login. הסקריפט רק קורא. לרשום מה
הוא הדפיס.

### 3. הפעלת התכונה
הגדרות ‹ תכונות ‹ „תשתית ולוחות מחוונים” ‹ **יישומים** ‹ להפעיל.

### 4. פרטי התחברות ובדיקת חיבור
1. הגדרות ‹ פרופילי חיבור ‹ סוג **מסד נתונים**:
   - אימות: SQL, או Kerberos עם חשבון הדומיין;
   - שם משתמש וסיסמה (**רק כאן**);
   - הפורט (או „SQL Browser” למופע בשם);
   - אישור: CA פנימי, או נעיצה. **לפני נעיצה — לפנות לצוות.**
2. **בדיקת חיבור** בשם המלא של השרת. לרשום:
   - אילו שלבים עברו (resolve / connect / tls / login / about / privileges);
   - הגרסה והמהדורה;
   - מצב ההצפנה (רגיל / strict);
   - „הרשאות החשבון”: צפוי „קריאה בלבד”.

### 5. שיוך התבנית „מופע SQL Server”
בדף השרת ‹ תבניות ‹ **מופע SQL Server** ‹ תצוגה מקדימה. לרשום:
- הגרסה;
- מצב התמיכה (למשל 2019 → „נתמך — תמיכה מורחבת עד 08.01.2030”);
- הטופולוגיה (רגיל / בשם / FCI / AG);
- מספר המסדים, ולכמה יש חיישן (פריט 20).

להחיל.

### 6. מסדי נתונים מול SSMS
בטבלת „מסדי נתונים”, מול SSMS (Object Explorer ‹ Databases ‹ Properties):
- מצב;
- מודל שחזור (Recovery model);
- גודל ומקום;
- **ניצול היומן** (מול `DBCC SQLPERF(LOGSPACE)`, שה-DBA מריץ; זו פקודה שרק קוראת).

לרשום הבדלים.

### 7. גיבויים (פריט 19)
לבחור 3 מסדים. להשוות את „גיבוי מלא אחרון” ו„גיבוי יומן אחרון” ל-SSMS (Database ‹ Reports ‹ Backup and Restore
Events).
- צבעים לפי פריט 19: מלא צהוב אחרי 7 ימים ואדום אחרי 14; יומן צהוב אחרי 4 שעות ואדום אחרי 24, רק במסדים במצב FULL.
- אם הגיבויים נעשים בכלי חיצוני (למשל Veeam): לרשום אם הם מופיעים.

### 8. משימות Agent (פריט 21; לא ב-Express)
1. בטבלת „משימות”: אותן משימות כמו ב-SSMS (SQL Server Agent ‹ Jobs), עם אותה תוצאה אחרונה.
2. (אופציונלי, אצל ה-DBA) משימה לבדיקה שנכשלת. צפוי: החיישן „משימות שנכשלו” **בצהוב**, עם שמה. אחרי שמסמנים אותה
   כ„קריטית” בשיוך: באדום. בסוף למחוק את המשימה.

### 9. חסימות (אופציונלי, מסד בדיקה)
ה-DBA פותח שתי חלונות SSMS על מסד הבדיקה ויוצר חסימה של דקה-שתיים (טרנזקציה פתוחה שנועלת שורה; חלון שני מחכה לה).
צפוי: חיישן „חסימות” מראה את ההמתנה. לרשום כמה זמן עבר עד שהופיעה. בסוף: Rollback.

### 10. ‏Always On / FCI (רק אם יש)
1. **AG:** בטבלאות הרפליקות ומסדי ה-AG: תפקיד, מצב סנכרון, ותורי שליחה / שחזור, מול AG Dashboard ב-SSMS. צפוי
   הצעה ליצור „התקן AG” (פריט 22). לאשר אותה, ולבדוק שהתמונה המלאה מופיעה.
2. **FCI:** בכרטיס המופע, „צומת בעלים” — נלקח מתבנית האשכול של S4. אם יש חלון תחזוקה: להעביר את התפקיד, ולבדוק
   שהצומת מתעדכן.

### 11. מוני ביצועים
‏Page life expectancy ו-Batch requests/sec, מול Performance Monitor בשרת. לרשום.

### 12. ‏Login עם הרשאות יתר (אופציונלי, מופע בדיקה)
1. אצל ה-DBA: להוסיף את `netmon_ro` לתפקיד `sysadmin` לכמה דקות.
2. „בדיקת הרשאות עכשיו”: צפוי „יותר מהרשאות קריאה”, והאיסוף נחסם.
3. לאשר את הסיכון, ואז לבטל.
4. להוציא את החשבון מ-`sysadmin`. צפוי: „קריאה בלבד”.

### 13. כלי הלכידה
`netmon infra-capture --binding <מספר השיוך> --out sql-capture.json`
- הקובץ מוסתר: שמות מסדים, Logins, משימות ושרתים מוחלפים.
- לבדוק שהשמות שלכם לא מופיעים, ורק אז לשלוח.
- **לא** להשתמש ב-`--keep-free-text`.

### 14. החזרת המצב
- למחוק את המשימה מצעד 8;
- לוודא שאין טרנזקציה פתוחה מצעד 9;
- להוציא את החשבון מ-`sysadmin` (צעד 12);
- את ה-Login אפשר להשאיר או למחוק;
- את השיוכים אפשר להשאיר או לבטל.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם / למה לא בוצע |
|---|---|---|---|---|
| 1 | Login לקריאה בלבד | נוצר | | |
| 2 | סקריפט הבדיקה | אין חוסרים | | |
| 3 | הפעלת „יישומים” | „מסד נתונים” מופיע | | |
| 4 | בדיקת חיבור | כל השלבים; „קריאה בלבד” | | גרסה / הצפנה: |
| 5 | תצוגה מקדימה ושיוך (פריט 20) | גרסה, תמיכה, טופולוגיה | | |
| 6 | מסדים ויומן | זהים ל-SSMS | | |
| 7 | גיבויים (פריט 19) | זהים; צבעים לפי הספים | | |
| 8 | משימות שנכשלו (פריט 21) | צהוב; אדום ל„קריטית” | | |
| 9 | חסימה | מופיעה | | כמה זמן: |
| 10 | ‏AG / FCI (פריט 22) | זהה ל-SSMS / לאשכול | | |
| 11 | מוני ביצועים | קרובים | | |
| 12 | ‏sysadmin: חסימה, אישור, ביטול | כמתואר | | |
| 13 | קובץ לכידה | בלי שמות שלכם | | |
| 14 | החזרת המצב | הכול הוחזר | | |

---

## Part B — the same steps in English (team)

| Step | Owner action | Proves / answers (all **unverified** until this round) | Recorded in |
|---|---|---|---|
| 1–2 | Login + grants per the guide; the read-only check script | that `VIEW SERVER STATE` + `VIEW ANY DEFINITION` + `CONNECT ANY DATABASE` + the msdb role / grant are enough for every shipped statement; whether `VIEW SERVER STATE` implies `VIEW DATABASE STATE` (design § 4.7.5); the 2022+ split permissions | § 12 (SQL login rights) |
| 3–4 | `db` credential; connection test by FQDN | pytds 1.17.1 against a real instance: TLS inside TDS with verify / pin **before the login packet**, strict / TDS 8 on 2022+ (plan "unverified"), SQL login or Kerberos (`MSSQLSvc` SPN through S3's gss); the privilege reader on a real read-only login | architecture IT.10 (from S5-AR0); § 12 |
| 5 | Bind preview: version probe (`SERVERPROPERTY`), support phase, topology, database counts | the version table of the plan on the owner's version (2025 major number 17 **unverified**); owner item 20 default | template `verified` (owner's version) |
| 6 | Databases, recovery model, size, log used vs SSMS / `DBCC SQLPERF(LOGSPACE)` | `sys.databases`, `sys.dm_db_log_stats` (2016 SP2+) or the perf-counter variant, `sys.master_files` + `sys.dm_os_volume_stats` | § 12 |
| 7 | Last full / log backup vs SSMS backup report; third-party backups | `msdb.dbo.backupset` rights and semantics (snapshot / VSS backups); owner item 19 thresholds in action | § 12; item 19 |
| 8 | Agent jobs vs SSMS; optional failing test job | `sysjobs` / `sysjobhistory` with `SQLAgentReaderRole`; Express detection; owner item 21 colours | § 12; item 21 |
| 9 | Optional blocking in a test database | `sys.dm_exec_requests` / `sys.dm_tran_active_transactions` read under our `LOCK_TIMEOUT` (our query must never wait on the block) | § 12 |
| 10 | AG: replicas / sync / queues vs AG Dashboard, AG device offer (item 22). FCI: owner node from the S4 cluster binding | `sys.dm_hadr_*` with the minimum login; the AG device assembled from replicas with no connection to the listener; the `cluster_role` cross-binding lookup | § 12; item 22 |
| 11 | Page life expectancy, batch requests vs PerfMon | `sys.dm_os_performance_counters` units (per-second counters need two samples) | § 12 |
| 12 | Optional `sysadmin` → `excess`, blocked; accept / withdraw; removed → `read_only` | the excess-rights block on a real server role | architecture IT.10 |
| 13 | Capture, checked by the owner | S5-Q4 sanitiser; the file becomes a stub fixture for the owner's version | `tests/sim/tds` |
| 14 | Undo | — | — |

**Not asked of the owner, on purpose:**
- any password outside SSMS and the credential form;
- user-written SQL (`infra_user_sql_allowed` stays OFF);
- `sysadmin` or `db_owner` outside the optional step 12;
- changes on a production instance.
