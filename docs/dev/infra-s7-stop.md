# [infra-S7] Real-environment stop — SharePoint Server SE (task S7-Q6) — DRAFT

Draft by the architect, 2026-12-04, in the structure of `infra-s6-stop.md`, written with the contract (architecture
§ IT.12) and before the S7 build. QA completes it against the build (S7-Q6).

**Basis:**
- infra-monitoring.md § 4.7.7 (every SharePoint data item there is **unverified** for SE), § 11 (SharePoint SE at the
  owner's site; 2016 / 2019 are not tested on real equipment);
- architecture § IT.12.15 (open technical questions), owner items 30–39, whose provisional defaults this round shows.

**Prerequisites:**
- the S3 round on the SharePoint servers (account, GPO, WinRM credential, `windows_server` bound);
- the S5 round on the SQL Server instance(s) that hold the farm's databases (`mssql_instance` bound).

Part A is the owner's script (Hebrew); Part B the same steps for the team. Step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere.** S7 needs no new account and no new password.
- NetworkMonitor never changes anything in SharePoint, IIS, SQL Server or Windows.
  - On the servers it reads services, performance counters, the Application log and three registry values (version,
    server role, farm identity). It **never** reads the configuration-database connection string next to them.
  - To the sites it sends plain **GET** requests **without signing in**, and TLS handshakes for the certificates.
  - It sends **no SQL** for SharePoint; database sizes come from the SQL Server monitoring set up in S5.
- Any test change (an application pool stopped, a site stopped) is done **by the owner's admin, by hand**, on a test
  web application only, and undone at the end. A step that is not safe is skipped and marked "not done".
- Screenshots: NetworkMonitor, Central Administration, IIS Manager — **without user names or document names**.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor לבדיקה, על **בסיס נתונים לבדיקה בלבד**.
- סבב S3 על שרתי ה-SharePoint וסבב S5 על שרת ה-SQL של החווה כבר בוצעו.
- מנהל SharePoint לצעדים שמסומנים „אצל המנהל”.
- כתובת האתר הראשי (למשל `https://intranet...`), וכתובת ה-Load Balancer אם יש.
- בערך שעתיים.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. הרשאות (אצל המנהל)
אין חשבון חדש: החשבון מסבב S3 (`svc-netmon-read`) משמש גם כאן. לרשום אם משהו נחסם בצעדים הבאים.

### 2. רשימת מחלקות המונים (אצל המנהל, קריאה בלבד)
על שרת SharePoint אחד, ב-PowerShell **רגיל** (לא SharePoint Management Shell), להריץ:
`Get-CimClass -ClassName Win32_PerfRawData_* | Where-Object CimClassName -match 'SharePoint|ASPNET|APPPOOL|W3SVC|Search' | Select-Object -ExpandProperty CimClassName`
ולשלוח לצוות את הרשימה. הפקודה רק מציגה שמות; אין בה שמות משתמשים או מסמכים.

### 3. הפעלת התכונה
הגדרות ‹ תכונות ‹ **יישומים** ‹ להפעיל (אם עוד לא מופעל מ-S5).

### 4. שיוך „שרת SharePoint” לכל שרת
1. בכל שרת: שיוך **שרת SharePoint**.
2. לרשום בכל שרת: הגרסה, התפקיד (MinRole) ו„זהות החווה” — האם מופיעה, או שלא ניתן היה לקרוא אותה.
3. צפוי: SE עם „נתמך”, וחודש העדכון של הגרסה (פריט 37: רק מוצג).

### 5. השוואה בשרת
1. **שירותים:** מול services.msc: שירותי SharePoint ו-IIS. שירות שמוגדר „ידני” לא מסומן כתקלה.
2. **Application pools:** מול IIS Manager ‹ Application Pools: אותה רשימה ואותו מצב. pool שמוגדר אצלכם כעצור בכוונה —
   לרשום את שמו (פריט 36).
3. **אתרים:** מול IIS Manager ‹ Sites.
4. **שגיאות ביומן:** מול Event Viewer ‹ Application, מקורות SharePoint.

### 6. התקן החווה ושיוך „חוות SharePoint”
1. התקן חדש, סוג „שירות”, בשם החווה. הכתובת שלו: כתובת ה-Load Balancer (או השרת היחיד אם אין).
2. שיוך **חוות SharePoint**; „שרת התחלה”: אחד השרתים מצעד 4.
3. בתצוגה המקדימה לרשום: אילו שרתים הוצעו (לפי מזהה החווה). אם מזהה החווה לא ניתן לקריאה — להוסיף את השרתים לפי שם.
4. **אתרים (Web applications):** להדביק את הכתובות של האתרים („הדבקת כתובת אינטרנט”). להשאיר „בדיקה בכל שרת”
   מסומן (פריט 31).
5. **SQL:** ב„מופעי SQL Server של החווה”, לבחור את שיוך ה-SQL Server מ-S5. לבדוק שמספר „מסדי התוכן” נכון (פריט 33).
6. לאשר.

### 7. השוואה בכרטיס החווה
1. **שרתים:** מול Central Administration ‹ System Settings ‹ Manage servers in this farm — אותם שרתים, אותם תפקידים.
   האם כולם על אותה גרסה (פריט 38)?
2. **אתרים:** כל אתר „זמין”, עם זמן תגובה. פריט 30: צהוב מעל 2 שניות, אדום מעל 10. „ציון עומס” (0–10) — לרשום אם
   מופיע.
3. **בכל שרת:** אותו אתר, שרת-שרת.
4. **תעודות:** תאריך התפוגה מול הדפדפן. פריט 32: צהוב 60 יום, אדום 14.
5. **מסדי תוכן:** מול Central Administration ‹ Application Management ‹ Manage content databases — אותם שמות, וגודל
   קרוב לגודל ב-SQL Server Management Studio. פריט 34: מעל 200GB מסומן צהוב בטבלה בלבד.

### 8. שרת אחד לא עונה (אופציונלי, בחלון תחזוקה, באתר בדיקה בלבד)
1. אצל המנהל: לעצור את ה-Application pool של **אתר בדיקה** בשרת אחד בלבד.
2. צפוי: ה-pool אדום בשרת (פריט 36), והאתר מסומן „נכשל ב: X” בכרטיס החווה — גם אם דרך ה-Load Balancer הוא עדיין
   עובד.
3. להפעיל אותו מחדש.

### 9. כלי הלכידה
`netmon infra-capture --binding <id> --out sharepoint-capture.json`, לשיוך של שרת אחד ולשיוך החווה. לבדוק שאין בקובץ
שמות שרתים, אתרים או דומיין שלכם. רק אז לשלוח. **לא** להשתמש ב-`--keep-free-text`.

### 10. החזרת המצב
- להחזיר את ה-pool מצעד 8 (אם לא הוחזר);
- את השיוכים אפשר להשאיר או לבטל.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם |
|---|---|---|---|---|
| 2 | רשימת מחלקות המונים | נשלחה | | |
| 4 | גרסה, תפקיד, מזהה חווה | SE „נתמך”; מזהה מופיע | | |
| 5 | שירותים, pools (פריט 36), אתרים, יומן | זהים | | |
| 6 | שרתים מוצעים; מסדי תוכן (פריט 33) | נכונים | | |
| 7 | שרתים וגרסאות (פריט 38); אתרים (פריט 30); תעודות (פריט 32); מסדי תוכן (פריט 34) | זהים | | |
| 8 | pool עצור בשרת אחד | אדום בשרת; „נכשל ב: X” | | |
| 9 | קובץ לכידה | בלי שמות | | |
| 10 | החזרת המצב | הוחזר | | |

---

## Part B — the same steps in English (team)

| Step | Proves / answers (all **unverified** until this round unless noted) | Recorded in |
|---|---|---|
| 1 | the S3 account is enough for every `sharepoint_server` read on SE (registry, counters, services, Application log) — no new account | design § 12; IT.12.14 |
| 2 | exact performance-counter class names (`APPPOOLWAS`, `W3SVC_WebService`, `ASPNET`, SharePoint Foundation / Search) on SE → written into `sharepoint_server` at its next version | IT.12.15-2 |
| 4 | `registry.sharepoint_setup` on SE: `…\16.0` `Version`, `…\16.0\WSS` `ServerRole`, `…\16.0\Secure\ConfigDb` `Id`; whether the non-admin S3 account may read the `Secure` key (if not: manual membership, and S7-AR decides on the optional one-key ACE); the fallback `CIM_DataFile` version vs the registry build; SE build month (item 37) | IT.12.4, IT.12.15-1 / -8 |
| 5 | SE service names (Distributed Cache in SE), MinRole and StartMode (no false "stopped"); APPPOOLWAS state codes; stopped pool / site instances; SharePoint event sources; item 36 ignore list | IT.12.6, IT.12.15-2 / -3 / -4 |
| 6 | membership by farm id vs Central Administration's server list; add by name; content-database pattern `(?i)content` (item 33) on real names | IT.12.3; item 33 |
| 7 | `vhost` checks through the LB and per member on real web applications; which status an unauthenticated GET gets (401 / 302 / 200); presence of `X-SharePointHealthScore`, `MicrosoftSharePointTeamServices`, `SPRequestDuration` on those answers; certificates per vhost; content-database sizes vs Central Administration; items 30, 32, 34, 38 | IT.12.7, IT.12.15-5 |
| 8 | per-member check finds a single failing server behind the LB; app-pool state change seen; item 36 status | IT.12.6 / IT.12.7 |
| 9 | S7-Q5 sanitiser on real WS-Man / HTTP answers → recorded SE fixtures | `tests/sim/*` |

**Checked by the team during this round without asking the owner:** the HTTP log of the NetworkMonitor test build
shows no `Authorization` header and only `GET`; the SQL Server's own session list during a farm pass shows no
NetworkMonitor statement in a SharePoint database (only the S5 `mssql_instance` reads, in `master` / `msdb`).

**Not asked of the owner, on purpose:**
- any password or new account;
- reading the configuration database, its connection string, or any SharePoint database with SQL;
- SharePoint Management Shell or any `*-SP*` cmdlet;
- installing the IIS "Management Scripts and Tools" feature;
- stopping anything outside a test web application;
- the `--keep-free-text` capture option.
