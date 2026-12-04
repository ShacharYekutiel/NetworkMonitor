# [infra-S6] Real-environment stop — Exchange Server SE (task S6-Q3) — DRAFT

Draft by the architect, 2026-12-04, in the structure of `infra-s3-stop.md`. **It is written before the S6 build**,
against `docs/dev/infra-s6-plan.md`; the contract (S6-AR0) is not written yet. QA completes it against the build
(S6-Q3).

**Basis:**
- infra-monitoring.md § 4.6 (option B), § 4.7.6 (every data item there is **unverified** for SE except the cmdlet's
  applicability), § 11 (Exchange SE at the owner's site; 2016 / 2019 are not tested on real equipment);
- owner items 24–29, whose provisional defaults this round shows.

**Prerequisites:**
- the S3 round on the Exchange servers (account, GPO, WinRM credential, `windows_server` bound);
- if the DAG has a cluster with an administrative access point, the S4 round on it.

Part A is the owner's script (Hebrew); Part B the same steps for the team. Step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere.** Passwords are typed only into Active Directory / Exchange tools when the
  admin creates accounts, and into NetworkMonitor's credential forms.
- NetworkMonitor never changes anything in Exchange or AD.
  - It reads WMI, counters and logs on the servers, and LDAP entries.
  - It probes SMTP **without sending mail**: banner, EHLO and STARTTLS only.
  - With option B, it runs **only** the seven approved `Get-*` cmdlets, as commands and never as script text.
- Account and role creation, and any test change (for example a database moved between servers), are done **by the
  owner's admin, by hand**, and are undone at the end.
- A step that is not safe is skipped and marked "not done".
- Screenshots: NetworkMonitor, the Exchange Admin Center, Exchange Management Shell output — **without mailbox or user
  names**.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor לבדיקה, על **בסיס נתונים לבדיקה בלבד**.
- סבב S3 (ואם רלוונטי, סבב S4) כבר בוצע על שרתי ה-Exchange.
- מנהל Exchange ו-AD לצעדים שמסומנים „אצל המנהל”.
- לחלק השני (פקודות ניהול, אופציונלי): הסכמה להפעיל אותו לזמן הבדיקה. אחר כך אפשר לכבות.
- בערך שעתיים וחצי, כולל החלק השני.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. הרשאות (אצל המנהל)
1. החשבון מסבב S3 (`svc-netmon-read`) מספיק לשרתי ה-Exchange. אין צורך בהרשאה חדשה.
2. קריאת AD: כל משתמש בדומיין יכול בדרך כלל לקרוא את הגדרות Exchange ב-Configuration. לרשום אם אצלכם זה חסום.
3. (לחלק השני) לפי `docs/setup/exchange-read-access.he.md`: משתמש ייעודי בקבוצת תפקידים עם תפקיד מצומצם לשבע הפקודות.
   לפי פריט 29, כרגע זו רשימת צעדים ולא סקריפט. לרשום אם הצעדים היו ברורים.

### 2. הפעלת התכונה
הגדרות ‹ תכונות ‹ **יישומים** ‹ להפעיל. את **פקודות הניהול** לא מפעילים עדיין (צעד 10).

### 3. פרטי גישה ל-AD ובדיקת חיבור
1. פרופיל חיבור מסוג **LDAP**, אחת משתי האפשרויות:
   - „להשתמש בחיבור של הגדרות הכניסה של AD”;
   - בקר תחום בשם מלא, LDAPS, ו-UPN עם סיסמה (מקלידים **רק כאן**).
2. „בדיקת חיבור”: לרשום את השלבים.

### 4. התקן הארגון ושיוך „ארגון Exchange”
1. התקן בשם הארגון, סוג „שירות”, ושיוך **ארגון Exchange**.
2. בתצוגה המקדימה לרשום:
   - שרתי ה-Exchange שנמצאו והגרסאות שלהם. צפוי SE עם „נתמך”;
   - ה-DAGs ומספר המסדים.
3. לקשר את השרתים להתקנים הקיימים שלהם מסבב S3.

### 5. שיוך „שרת Exchange” לכל שרת
בכל שרת: שיוך **שרת Exchange**, וגם „בדיקות כתובות Exchange” (המוצע כצמוד). לרשום אם הייתה שאילתה שסומנה „לא נתמך
בגרסה זו”.

### 6. השוואה: שירותים, תורים, מסדים
1. **שירותים:** מול services.msc בשרת: שירותי MSExchange*.
2. **תורים:** מול Queue Viewer או `Get-Queue` (בידי המנהל, ב-Exchange Management Shell). פריט 24: צהוב מעל 100,
   אדום מעל 500.
3. **מסדים ועותקים:** לכל מסד, השרת שעליו הוא מחובר עכשיו והשרת המועדף, מול EAC ‹ Servers ‹ Databases.

### 7. מסד שלא על השרת המועדף (אופציונלי, בחלון תחזוקה; פריט 26)
1. אצל המנהל: להעביר מסד בדיקה לעותק אחר (Activate). צפוי: המסד מסומן **צהוב**, עם שם השרת שעליו הוא רץ עכשיו.
2. להחזיר אותו.

### 8. בדיקות כתובות
1. ‏SMTP 25 / 587: באנר, STARTTLS. בקובץ הלוג של שרת ה-SMTP של Exchange (אם זמין למנהל) רואים רק EHLO ו-QUIT, **בלי**
   MAIL FROM.
2. **תעודות:** תאריכי התפוגה, מול EAC ‹ Servers ‹ Certificates. פריט 25: צהוב 60 יום ואדום 14 יום לפני התפוגה.
3. **‏OWA / EWS / autodiscover:** „זמין”.

### 9. שגיאות ביומן (מקורות MSExchange)
מול Event Viewer ‹ Application בשרת.

### 10. החלק השני — פקודות ניהול (אופציונלי; פריט 28)
1. הגדרות ‹ תכונות ‹ **פקודות ניהול** ‹ להפעיל.
2. בכרטיס הארגון ‹ „פקודות ניהול” ‹ להפעיל, לארגון הזה בלבד. נדרש אישור.
3. פרופיל חיבור עם המשתמש הייעודי מצעד 1.3 (Kerberos; הסיסמה **רק בטופס**). „בדיקת חיבור”: צפוי שלב „פקודות זמינות”
   עם „רק הפקודות המאושרות” (קריאה בלבד).
   - פריט 28: הכתובת היא `https://<server>/PowerShell`. אם היא לא עונה ב-HTTPS, לרשום. אל תפעילו HTTP בלי לדבר עם
     הצוות.
4. צפוי: בטבלת העותקים מופיע **מצב העותק** (Healthy / Failed / Suspended…) ואינדקס התוכן. להשוות ל-
   `Get-MailboxDatabaseCopyStatus` (בידי המנהל).
5. מצב רכיבי השרת (Get-ServerComponentState) ותעודות מופיעים בכרטיס.

### 11. חשבון עם יותר מדי פקודות (אופציונלי)
1. אצל המנהל: להוסיף זמנית למשתמש הייעודי תפקיד רחב יותר, למשל View-Only Organization Management.
2. „בדיקת הרשאות”: צפוי „יותר מהפקודות המאושרות”, והאיסוף בחלק השני **נחסם**.
3. לאשר ולבטל, ואחר כך להחזיר.

### 12. שרת במצב תחזוקה (אופציונלי; פריט 27)
אם יש חלון תחזוקה: להכניס שרת למצב תחזוקה לפי הנוהל שלכם. צפוי: צהוב, בלי חלון תחזוקה במערכת (ברירת המחדל של פריט
27).

### 13. כלי הלכידה
`netmon infra-capture --binding <id> --out exchange-capture.json`, לכל אחד משלושת השיוכים. בדקו שאין בקובץ שמות
ארגון, שרתים, מסדים או משתמשים שלכם. רק אז לשלוח. **לא** להשתמש ב-`--keep-free-text`.

### 14. החזרת המצב
- להחזיר את המסד מצעד 7;
- להחזיר את התפקיד של צעד 11;
- לכבות את פקודות הניהול אם רוצים: הן כבויות כברירת מחדל, ומכבים אותן בכרטיס הארגון ובהגדרות;
- את השיוכים אפשר להשאיר או לבטל.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם |
|---|---|---|---|---|
| 1 | הרשאות; צעדי התפקיד המצומצם (פריט 29) | ברורים | | |
| 3 | בדיקת חיבור LDAP | עברה | | |
| 4 | שרתים, גרסאות, DAGs | SE „נתמך” | | |
| 5 | שיוך לשרתים | בלי „לא נתמך” | | |
| 6 | שירותים, תורים (פריט 24), מסדים | זהים | | |
| 7 | מסד לא בשרת המועדף (פריט 26) | צהוב | | |
| 8 | ‏SMTP בלי מייל; תעודות (פריט 25); OWA / EWS | כמתואר | | |
| 9 | שגיאות ביומן | זהות | | |
| 10 | פקודות ניהול: HTTPS (פריט 28), מצב עותקים | זהה ל-EMS | | |
| 11 | חשבון עם יותר פקודות | נחסם | | |
| 12 | מצב תחזוקה (פריט 27) | צהוב | | |
| 13 | קובץ לכידה | בלי שמות | | |
| 14 | החזרת המצב | הוחזר | | |

---

## Part B — the same steps in English (team)

| Step | Proves / answers (all **unverified** until this round unless noted) | Recorded in |
|---|---|---|
| 1 | S3 account sufficient for Exchange servers' WMI / counters / logs; configuration-NC read for an ordinary account; the custom-role steps (item 29) | § 12 |
| 3 | `ldap` credential both sources, LDAPS bind, NL-1 / NL-2 on a real DC | § 12 |
| 4 | Exchange objects in the configuration NC (`msExchExchangeServer` `serialNumber` version, `msExchMDBAvailabilityGroup` attributes, database / copy objects and activation preference) on SE | § 12; template marks |
| 5–6, 9 | per-version Exchange service names, `MSExchangeTransport Queues`, `MSExchange Replication`, Active Manager / IS Store counters, MSExchange* event sources on SE; owner item 24 thresholds | § 12 |
| 7 | the mounted-on join (`exchange_db_mount` matcher) and owner item 26 | § 12 |
| 8 | `probe` modes on a real SE (no mail commands — the server's SMTP protocol log), certificates (item 25), HTTP endpoints' status codes | § 12 |
| 10 | **S6b**: psrpcore + our PSRP transport against the real `Microsoft.Exchange` endpoint (Kerberos, HTTPS per item 28); `Get-Command` in a restricted RBAC session as the excess check; CLIXML of `Get-MailboxDatabaseCopyStatus` etc. on SE (the remote endpoint's behaviour on SE is design § 12 **unverified**) | § 12; architecture IT.11 (from S6-AR0) |
| 11 | excess detection and block on a broader role | § 12 |
| 12 | component state / DAG pause seen; owner item 27 default | item 27 |
| 13 | S6-Q4 sanitiser on real LDAP / WS-Man / CLIXML answers → recorded SE fixtures | `tests/sim/*` |

**Not asked of the owner, on purpose:**
- any password outside the admin tools and the credential forms;
- sending mail (no mail-flow probe in S6);
- enabling HTTP on the PowerShell endpoint;
- any `Set-*` / `New-*` cmdlet;
- the `--keep-free-text` capture option.
