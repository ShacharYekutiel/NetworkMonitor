# [infra-S5] Real-environment stop — SQL Server (task S5-Q3)

Drafted by the architect (fb90716) in the structure of `infra-s3-stop.md`. **Completed by QA against the build**
(S5-Q3, 2026-12-04; the S5 backend and UI complete on `infra`):
- every step's wording follows the real screens (the build's he / en strings);
- Part B says what the team already verified before the round (the TDS stub, the browser E2E, the nightly SQL Server
  containers), so the owner's round covers only what is still **unverified**.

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
3. ב-`msdb`: משתמש ל-Login, חבר ב-`SQLAgentReaderRole`, עם `SELECT` על `dbo.backupset`, ‏`dbo.sysjobs`
   ו-`dbo.sysjobhistory` (התפקיד לא נותן `SELECT` על שתי טבלאות המשימות).
4. **לא** `sysadmin`, ולא `db_owner` באף מסד.

### 2. בדיקה מקומית של ההרשאות (אצל ה-DBA; קריאה בלבד)
להריץ ב-SSMS את `check-netmon-login.sql` (מ-`deploy/sqlserver-read-access`) עם שם ה-Login. הסקריפט רק קורא. לרשום מה
הוא הדפיס.

### 3. הפעלת התכונה
הגדרות ‹ תכונות ‹ „תשתיות ולוחות מחוונים” ‹ **יישומים** ‹ להפעיל. אחרי ההפעלה מופיעות שורות ההגדרות של SQL Server
(פריטים 19, 21, 22) תחת „מתקדם — מגבלות וכוונון”; לא לשנות אותן בסבב הזה.

### 4. פרטי התחברות ובדיקת חיבור
1. הגדרות ‹ פרופילי חיבור ‹ הוספת פרופיל ‹ סוג **SQL Server** (או בהתקן עצמו: עריכה ‹ „פרטי התחברות ל-SQL Server”):
   - שיטת כניסה: „כניסת SQL Server”, או „Kerberos (חשבון Windows)” עם חשבון הדומיין. („NTLM” רק אם ההגנה „לאפשר
     NTLM” פעילה — לא בסבב הזה);
   - שם הכניסה והסיסמה (**רק כאן**);
   - שם המופע (ריק = ברירת מחדל) והפורט, או „איתור הפורט דרך SQL Server Browser (UDP 1434)” למופע בשם בלי פורט;
   - הצפנה: „חובה (TLS)”. האפשרות „מחמירה (TDS 8)” מוצגת אבל **עדיין לא נתמכת**;
   - אישור: CA פנימי (בדיקת התעודה), או נעיצה. **לפני נעיצה — לפנות לצוות.**
2. **„בדיקת חיבור SQL Server”** בשם המלא של השרת. לרשום:
   - אילו שלבים עברו (resolve / connect / tls / login / about / privileges);
   - הגרסה והמהדורה;
   - אם השרת מוגדר לדרוש הצפנה מחמירה (TDS 8): הבדיקה נכשלת בשלב tls עם ההודעה „הצפנה מחמירה (TDS 8) עדיין לא נתמכת
     ב-NetworkMonitor” — לרשום זאת (זו התשובה לשאלה הפתוחה);
   - „הרשאות הכניסה”: צפוי „לחשבון ה-SQL הרשאות קריאה בלבד”.

### 5. שיוך התבנית „מופע SQL Server”
בדף השרת ‹ לשונית „תבניות” ‹ „שיוך תבנית” ‹ **מופע SQL Server** ‹ „בדיקה מול ההתקן”. לרשום:
- הגרסה;
- מצב התמיכה (למשל 2019 → „נתמך — תמיכה מורחבת עד 08.01.2030”);
- הטופולוגיה (רגיל / בשם / FCI / AG);
- מספר המסדים, ולכמה יש חיישן (פריט 20);
- אם מופיעה מסגרת אדומה „הכניסה הזו יכולה לשנות את השרת” — לעצור ולפנות לצוות (צעד 1 לא הושלם כראוי).

ללחוץ „שיוך”. אחרי האיסוף הראשון מופיע בדף השרת הכרטיס „SQL Server (מופע ברירת מחדל)” (או „מופע SQL Server <שם>”).
חיישני המסדים מקבלים ערכים באיסוף הבא של המסדים (עד 5 דקות); עד אז הסיכום בכרטיס אומר „עדיין לא נקרא”.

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
2. (אופציונלי, אצל ה-DBA) משימה לבדיקה שנכשלת. צפוי: החיישן „משימות Agent שהריצה האחרונה שלהן נכשלה” **בצהוב**,
   עם שמה. אחרי שמוסיפים את שמה לפרמטר „משימות Agent קריטיות” של השיוך: באדום. בסוף למחוק את
   המשימה.

### 9. חסימות (אופציונלי, מסד בדיקה)
ה-DBA פותח שתי חלונות SSMS על מסד הבדיקה ויוצר חסימה של דקה-שתיים (טרנזקציה פתוחה שנועלת שורה; חלון שני מחכה לה).
צפוי: החיישן „הפעלות חסומות” מראה את ההמתנה. לרשום כמה זמן עבר עד שהופיעה. בסוף: Rollback.

### 10. ‏Always On / FCI (רק אם יש)
1. **AG:** בטבלאות הרפליקות ומסדי ה-AG: תפקיד, מצב סנכרון, ותורי שליחה / שחזור, מול AG Dashboard ב-SSMS. צפוי
   בכרטיס המופע, ליד שם הקבוצה, הכפתור „יצירת התקן…” (פריט 22: ההתקן רק מוצע). ללחוץ, לבדוק שהמארח הוא שם ה-listener
   ושהקבוצה היא קבוצת השרת, וליצור. לבדוק שהתמונה המלאה מופיעה בהתקן ה-AG.
2. **FCI:** בכרטיס המופע, „הצומת הבעלים:” — נלקח מתבנית האשכול של S4 (אם האשכול לא מנוטר: „הצומת הבעלים אינו
   ידוע”). אם יש חלון תחזוקה: להעביר את התפקיד, ולבדוק שהצומת מתעדכן.

### 11. מוני ביצועים
‏Page life expectancy ו-Batch requests/sec, מול Performance Monitor בשרת. לרשום.

### 12. ‏Login עם הרשאות יתר (אופציונלי, מופע בדיקה)
1. אצל ה-DBA: להוסיף את `netmon_ro` לתפקיד `sysadmin` לכמה דקות.
2. בכרטיס המופע ‹ „הרשאות הכניסה” ‹ „לבדוק עכשיו”: צפוי „יותר מהרשאות קריאה”, והאיסוף ממתין (הודעה בכרטיס).
3. לאשר את הסיכון בחלון (סימון התיבה ואז אישור), לבדוק שהאיסוף חוזר; ואז לבטל את האישור.
4. להוציא את החשבון מ-`sysadmin`. צפוי: „קריאה בלבד”.

### 13. כלי הלכידה
`netmon infra-capture --binding <מספר השיוך> --out sql-capture.json`
- הקובץ מוסתר: שמות מסדים, Logins, משימות, קבוצות AG ושרתים מוחלפים (`db-1`, `login-1`, `job-1`, `ag-1`, `HOST-1`;
  מסדי המערכת master, msdb, model, tempdb נשארים). השאילתות מופיעות רק לפי מזהה, בלי טקסט ה-SQL.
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
| 8 | Agent jobs vs SSMS; optional failing test job | `sysjobs` / `sysjobhistory` with their `SELECT` grants (and `SQLAgentReaderRole`); Express detection; owner item 21 colours | § 12; item 21 |
| 9 | Optional blocking in a test database | `sys.dm_exec_requests` / `sys.dm_tran_active_transactions` read under our `LOCK_TIMEOUT` (our query must never wait on the block) | § 12 |
| 10 | AG: replicas / sync / queues vs AG Dashboard, AG device offer (item 22). FCI: owner node from the S4 cluster binding | `sys.dm_hadr_*` with the minimum login; the AG device assembled from replicas with no connection to the listener; the `cluster_role` cross-binding lookup | § 12; item 22 |
| 11 | Page life expectancy, batch requests vs PerfMon | `sys.dm_os_performance_counters` units (per-second counters need two samples) | § 12 |
| 12 | Optional `sysadmin` → `excess`, blocked; accept / withdraw; removed → `read_only` | the excess-rights block on a real server role | architecture IT.10 |
| 13 | Capture, checked by the owner | S5-Q4 sanitiser; the file becomes a stub fixture for the owner's version | `tests/sim/tds` |
| 14 | Undo | — | — |

### Verified by the team before the round (S5-Q1 … S5-Q4, the nightly containers)

What the round does **not** have to prove again, and what only the owner's environment can show. "Stub" = the TDS
stub (`tests/sim/tds`, synthetic fixtures for 2016 / 2017 / 2019 / 2022 / 2025 / Express, the shipped statements
only). "Nightly" = `.github/workflows/mssql-nightly.yml`: SQL Server **Developer** Linux containers 2017 / 2019 /
2022 / 2025, both DB modes. Its tests are `test_infra_sql_mssql_server.py` (verified TLS, version facts, an unknown
CA refused) and `test_infra_sql_mssql_bind.py`. The bind test runs, per version: the dry run with every shipped
statement, the bind, one collection and a capture, with the `sa` login. The per-version nightly results are recorded
by the lead after the first run on `infra`.

| Step | Verified by the team (where) | Still unverified: the owner's round |
|---|---|---|
| 1–2 | — (the nightly uses `sa`, not the minimum login) | that the guide's grants suffice for every statement; `VIEW SERVER STATE` vs `VIEW DATABASE STATE`; the 2022+ split names |
| 3 | OFF is today, every S5 entry point (browser E2E i29; backend `test_infra_off.py`) | — |
| 4 | <ul><li>TLS verified or pinned **before** LOGIN7, no login packet otherwise; encryption off and strict refused; routing never followed (stub; `test_infra_sql_session.py`, `test_infra_tds_sim.py`).</li><li>SQL login and NTLM end to end; Kerberos against the MIT KDC sim with mutual authentication (`test_infra_tds_sspi.py`).</li><li>Verified TLS with the run's CA on 2017–2025 (nightly).</li></ul> | strict / TDS 8 required by the owner's 2022 / 2025 server; Kerberos against the owner's AD, and the SPN form of a named instance (IT.10.13 #3) |
| 5 | <ul><li>Version probe, support phase and topology for every fixture (stub; `test_infra_mssql_template.py`, `test_infra_sql_e2e.py`).</li><li>The bind dialog's SQL block, he / en (browser E2E i30).</li><li>Every shipped statement answers on 2017–2025 Developer; `sa` reported as `sysadmin` → `excess` (nightly).</li></ul> | the owner's version and edition (item 23); Standard / Enterprise / Express on real hardware; Windows hosts |
| 6 | <ul><li>The joined `databases` statement runs on 2017–2025, its `dm_db_log_stats` variant included (nightly).</li><li>Sensors, states and log use from the synthetic rows (stub).</li></ul> | the values against SSMS / `DBCC SQLPERF(LOGSPACE)`; the perf-counter variant (2016 before SP2) on a real server |
| 7 | <ul><li>Backup ages and item 19 thresholds from the settings; a setting change applies without a rebind; a binding param overrides it; the skip list (stub; `test_infra_sql_e2e.py`, browser E2E i31).</li></ul> | real backup history and third-party / VSS backups in `msdb.dbo.backupset` |
| 8 | <ul><li>Failed jobs → warning / down per `infra_sql_job_failed_status`; Express skips the Agent query (stub; E2E i31).</li><li>The `jobs` statement runs on the containers (nightly).</li></ul> | the owner's jobs and outcomes vs SSMS; the critical-jobs param on a real job |
| 9 | <ul><li>The blocking row shape without SQL text; our session batch (`LOCK_TIMEOUT`, `DEADLOCK_PRIORITY LOW`) before each statement (stub).</li></ul> | a real block, read under our lock timeout |
| 10 | <ul><li>AG replica sets, the AG device offer and creation with `member_of`, no connection to the listener (stub; `test_infra_sql_e2e.py`, E2E i31).</li><li>The FCI owner node from an S4 cluster binding's rows; it follows a role move and is never read from SQL Server (`test_infra_sql_e2e.py`, `test_infra_sql_fci.py`).</li></ul> | a real AG and FCI. The S4 cluster simulator has no SQL Network Name resource, so the cross-binding match against a **collected** cluster is shown only here |
| 11 | <ul><li>The aggregated `perf` row and the rate channel (stub); the statement runs on 2017–2025 (nightly).</li></ul> | units against PerfMon |
| 12 | <ul><li>A sysadmin login blocks collection: only the privilege reads reach the server until accepted; accept / withdraw; `409 privileges_changed` on a stale digest (stub; `test_infra_sql_e2e.py`, E2E i30 / i31).</li><li>The real `sysadmin` → `excess` (nightly).</li></ul> | — (optional on the owner's instance) |
| 13 | <ul><li>`netmon infra-capture` of a db binding: names replaced, statements by query id only; the stub serves the file and a binding on it collects the same sensors (`test_infra_sql_capture.py`).</li><li>A capture of each container version's real answers (nightly).</li></ul> | that the owner's names are all replaced before the file leaves the site |

**Not asked of the owner, on purpose:**
- any password outside SSMS and the credential form;
- user-written SQL (`infra_user_sql_allowed` stays OFF);
- `sysadmin` or `db_owner` outside the optional step 12;
- changes on a production instance.
