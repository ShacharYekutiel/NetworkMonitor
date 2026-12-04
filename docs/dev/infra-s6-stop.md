# [infra-S6] Real-environment stop — Exchange Server SE (task S6-Q3)

Draft by the architect (2026-12-04, d668f5b), written before the build. Completed by QA (S6-Q3, 2026-12-04) against the
build:
- every step of Part A was checked against the built screens in Hebrew and English (the labels quoted are the UI's,
  `frontend/src/i18n/locales/infra.{he,en}.json` and the template names);
- Part B says what the team already verified before the round (the S6 simulators, the browser E2E i32–i35, the
  backend tests), so the owner's round covers only what is still **unverified**, and lists what must be fixed first.

**Basis:**
- infra-monitoring.md § 4.6 (option B), § 4.7.6 (every data item there is **unverified** for SE except the cmdlet's
  applicability), § 11 (Exchange SE at the owner's site; 2016 / 2019 are not tested on real equipment);
- architecture § IT.11 (NL-1…NL-4, the allow-list, the settings of IT.11.13);
- owner items 24–29, whose provisional defaults this round shows (each step names the item it shows).

**Prerequisites:**
- the S3 round on the Exchange servers (account, GPO, WinRM credential, `windows_server` bound);
- if the DAG has a cluster with an administrative access point, the S4 round on it;
- the setup guide `docs/setup/exchange-read-access.he.md` (task S6-AR). **It is not in the tree yet** (Part B).

Part A is the owner's script (Hebrew); Part B the same steps for the team. Step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere.** Passwords are typed only into Active Directory / Exchange tools when the
  admin creates accounts, and into NetworkMonitor's credential forms.
- NetworkMonitor never changes anything in Exchange or AD.
  - It reads WMI, counters and logs on the servers, and LDAP entries (searches only).
  - It probes SMTP **without sending mail**: banner, EHLO and STARTTLS only.
  - It checks OWA / EWS / Autodiscover with one unauthenticated request each and never follows a redirect.
  - With option B, it runs **only** the seven approved `Get-*` cmdlets, as commands and never as script text.
- **Kerberos devices are entered by their FQDN** (`exch01.corp.example`, never `exch01` or an IP address): the
  Exchange servers (option B's PowerShell connection) and every server collected over WinRM with Kerberos.
  NetworkMonitor asks the KDC for `HTTP/<host as entered>`: its krb5.conf sets `qualify_shortname = ""`, so the
  collector's DNS search domain never changes the name, and a domain KDC knows the servers' SPNs under their FQDN
  only. A device entered by a short name gets "the KDC does not know the service principal HTTP/<name>@<REALM>"
  (reason `spn_unknown`), and the bind preview warns "Kerberos needs the device's full DNS name (FQDN)" (network lead,
  2026-12-04; E2E i35).
- Account and role creation, and any test change (for example a database moved between servers), are done **by the
  owner's admin, by hand**, and are undone at the end (step 14).
- A step that is not safe is skipped and marked "not done".
- Screenshots: NetworkMonitor, the Exchange Admin Center, Exchange Management Shell output — **without mailbox or user
  names**.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor לבדיקה, על **בסיס נתונים לבדיקה בלבד**.
- סבב S3 (ואם יש DAG עם כתובת ניהול, גם סבב S4) כבר בוצע על שרתי ה-Exchange.
- מנהל Exchange ו-AD לצעדים שמסומנים „אצל המנהל”.
- המדריך `docs/setup/exchange-read-access.he.md` (הצוות שולח אותו יחד עם הגרסה).
- לחלק השני (פקודות ניהול, אופציונלי): הסכמה להפעיל אותו לזמן הבדיקה. אחר כך אפשר לכבות.
- בערך שעתיים וחצי, כולל החלק השני.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. הרשאות (אצל המנהל)
1. החשבון מסבב S3 (`svc-netmon-read`) מספיק לשרתי ה-Exchange. אין צורך בהרשאה חדשה.
2. קריאת AD: בדרך כלל כל משתמש בדומיין יכול לקרוא את הגדרות Exchange ב-Configuration. אפשר להשתמש בחשבון הקריאה
   שכבר קיים לכניסת AD. לרשום אם אצלכם הקריאה הזו חסומה.
3. (לחלק השני) לפי המדריך: משתמש ייעודי בקבוצת תפקידים עם תפקיד מצומצם לשבע הפקודות. לפי פריט 29, כרגע זו רשימת
   צעדים ולא סקריפט. לרשום אם הצעדים היו ברורים.

### 2. הפעלת התכונה
הגדרות ‹ תכונות ‹ „תשתיות ולוחות מחוונים” ‹ **יישומים** ‹ להפעיל.
- מתחת ל„יישומים” מופיעה השורה **„פקודות ניהול של Exchange”**. לא מפעילים אותה עדיין (צעד 10).
- אחרי ההפעלה, תחת „מתקדם — מגבלות וכוונון”, מופיעות שורות Exchange (פריטים 24–27). לא משנים אותן בסבב הזה.

### 3. התקן הארגון ופרטי הגישה ל-AD
1. התקן חדש בשם הארגון, מסוג **„שירות”**. הכתובת שלו היא לתצוגה בלבד: NetworkMonitor לא מתחבר אליה.
2. בהתקן ‹ עריכה ‹ **„פרטי התחברות לספרייה (LDAP, ‏Exchange)”** (או: הגדרות ‹ פרופילי חיבור ‹ הוספת פרופיל ‹
   סוג „LDAP ‏(Exchange)”). אחת משתי האפשרויות בשדה „חיבור”:
   - **„שימוש בהגדרות הכניסה של AD”**: אין מה להזין;
   - **„הגדרות משלו”**: „בקרי תחום” בשם מלא (או „תחום”), אבטחה **LDAPS**, „חשבון קישור (UPN)” והסיסמה (מקלידים
     **רק כאן**). LDAP בלי הצפנה לא מוצע.
3. **„בדיקת חיבור”**. לרשום אילו שלבים עברו, ואם מופיעה השורה „ארגון Exchange: <שם הארגון שלכם>”.

### 4. שיוך „ארגון Exchange” והשרתים
1. בהתקן הארגון ‹ לשונית „תבניות” ‹ „שיוך תבנית” ‹ **„ארגון Exchange”** ‹ „בדיקה מול ההתקן”.
2. בתצוגה המקדימה לרשום:
   - שם הארגון;
   - כל גרסה, כמה שרתים יש בה, ומה כתוב לידה. צפוי ל-SE: „נתמך על ידי היצרן”;
   - ה-DAGs ומספר מסדי הנתונים.
3. ברשימת „שרתי Exchange”, לכל שרת: **„קישור להתקן הקיים”** (ההתקן שלו מסבב S3), ולסמן:
   - „ניטור השרת הזה (תבנית שרת Exchange)”;
   - „בדיקה גם של נקודות הקצה והאישורים שלו”.
   אם כתוב „יותר מהתקן אחד מתאים”, לבחור את ההתקן הנכון ברשימה. אם שרת לא נמצא, לרשום אותו.
   **כתובת ההתקן של כל שרת Exchange חייבת להיות השם המלא שלו (FQDN)**, למשל `exch01.corp.example`, ולא `exch01`
   או כתובת IP: Kerberos מבקש מבקר התחום את השם כפי שהוזן, ובקר התחום מכיר את השרתים רק בשמם המלא. אם השיוך מציג
   אזהרה על שם קצר, לתקן את כתובת ההתקן לפני צעד 10.
4. „שיוך”. בדף ההתקן מופיע הכרטיס **„ארגון Exchange <שם>”**, עם החברים (השרתים שקושרו).

### 5. בכל שרת: „שרת Exchange” ו„נקודות קצה של Exchange”
בדף כל שרת ‹ לשונית „תבניות”: צפויים שני השיוכים **„שרת Exchange”** ו**„נקודות קצה של Exchange”**.
- לרשום אם בבדיקות של השיוך מופיע „גרסה לא נתמכת” או „לא קיים”.
- שרת שלא קושר בצעד 4: „שיוך תבנית” ‹ „שרת Exchange”, ולסמן „בדיקה גם של נקודות הקצה והאישורים של השרת הזה”.

### 6. השוואה: שירותים, תורים, מסדים
1. **שירותים:** החיישן „שירותי Exchange שנעצרו” והטבלה „שירותי Exchange” בדף השרת, מול services.msc בשרת.
2. **תורים (פריט 24):** החיישן „תורי שליחה” בדף השרת, והחלק „תורי העברה” בכרטיס הארגון, מול Queue Viewer או
   `Get-Queue` (בידי המנהל, ב-Exchange Management Shell). ברירת המחדל: צהוב מעל 100 הודעות, אדום מעל 500; תור הודעות
   פגומות: צהוב מההודעה הראשונה.
3. **מסדים ועותקים:** בכרטיס הארגון ובטבלאות שלו, לכל מסד: השרת שעליו הוא מחובר עכשיו והשרת המועדף. מול EAC ‹ Servers
   ‹ Databases.

### 7. מסד שלא על השרת המועדף (אופציונלי, בחלון תחזוקה; פריט 26)
1. אצל המנהל: להעביר מסד בדיקה לעותק אחר (Activate). צפוי, אחרי האיסוף הבא:
   - בכרטיס, בחלק „מסדי נתונים שאינם בשרת המועדף”: „<מסד> רץ ב-<שרת> (מועדף: <שרת>)”;
   - החיישן „מסדים שאינם על השרת המועדף שלהם” בהתקן הארגון: **צהוב**.
2. להחזיר אותו.

### 8. נקודות קצה ואישורים
1. **SMTP 25 / 587:** החיישנים „SMTP 25” ו„SMTP הגשה 587”: באנר, ו-„STARTTLS מוצע”. בקובץ הלוג של שרת ה-SMTP של
   Exchange (אם זמין למנהל) רואים רק EHLO, STARTTLS ו-QUIT, **בלי** MAIL FROM.
2. **אישורים (פריט 25):** בכל חיישן, „ימים עד פקיעת התעודה”, מול EAC ‹ Servers ‹ Certificates. ברירת המחדל: צהוב 60 יום
   ואדום 14 יום לפני התפוגה. אישור שמתקרב לתפוגה מופיע גם בכרטיס, בחלק „אישורים שתוקפם מסתיים בקרוב”.
3. **OWA / EWS / Autodiscover:** החיישנים „OWA”, „EWS” ו-„Autodiscover”: „ענה”.

### 9. שגיאות ביומן (מקורות MSExchange)
החיישן „שגיאות ואזהרות Exchange” ויומן האירועים של השרת ב-NetworkMonitor, מול Event Viewer ‹ Application בשרת.

### 10. החלק השני — פקודות ניהול (אופציונלי; פריט 28)
1. הגדרות ‹ תכונות ‹ **„פקודות ניהול של Exchange”** ‹ להפעיל.
2. בהתקן הארגון ‹ עריכה ‹ **„פרטי התחברות לניהול Exchange ‏(PowerShell)”**: המשתמש הייעודי מצעד 1.3 (UPN), הסיסמה
   (**רק כאן**), התחום (realm) ו-KDC אם צריך, HTTPS.
   - פריט 28: החיבור הוא `https://<server>/PowerShell`. אם השרת לא עונה ב-HTTPS, לרשום. אל תכבו את ההגנה
     „פקודות Exchange ב-HTTPS בלבד” בלי לדבר עם הצוות.
3. **„בדיקת חיבור”**: לרשום את השלבים. צפוי בסוף „הרשאות החשבון: קריאה בלבד”.
4. בכרטיס הארגון ‹ „פקודות ניהול (אפשרות B)” ‹ **„שימוש בפקודות ניהול…”**. בחלון מופיעות שבע הפקודות המאושרות
   (רשימה קבועה). לסמן „הבנתי: להשתמש בפקודות הניהול לארגון הזה” ‹ „הפעלה”. זה חל על הארגון הזה בלבד.
5. צפוי, אחרי האיסוף הבא:
   - בכרטיס: „פעיל מאז …”, ו„מוגש דרך: <שרת>”;
   - לכל עותק של מסד, חיישן „עותק <מסד>\<שרת>” עם „מצב העותק” (Healthy / Failed / Suspended…) ו„אינדקס התוכן”.
     להשוות ל-`Get-MailboxDatabaseCopyStatus` (בידי המנהל);
   - „מצב רכיבי השרתים” ו„תעודות Exchange” בטבלאות הארגון.

### 11. חשבון עם יותר מדי פקודות (אופציונלי)
1. אצל המנהל: להוסיף זמנית למשתמש הייעודי תפקיד רחב יותר, למשל View-Only Organization Management.
2. בכרטיס ‹ **„לבדוק עכשיו”**. צפוי: „האיסוף ממתין: החשבון יכול להריץ יותר מהפקודות המאושרות…”, ורשימת הפקודות
   הנוספות. האיסוף בחלק השני **נחסם**.
3. „לאשר את הסיכון…” ‹ לסמן „אני מאשר את הסיכון בדיוק עבור ההרשאות האלה” ‹ „לאשר את הסיכון”. אחר כך „לבטל את
   האישור…” ‹ „לבטל”. צפוי שהאיסוף ייחסם שוב.
4. להחזיר את התפקיד, ושוב „לבדוק עכשיו”: צפוי „קריאה בלבד”.

### 12. שרת במצב תחזוקה (אופציונלי; פריט 27; צריך את צעד 10)
אם יש חלון תחזוקה: להכניס שרת למצב תחזוקה לפי הנוהל שלכם. צפוי: החיישן „שרתים במצב תחזוקה” בהתקן הארגון **צהוב**,
עם שם השרת. אין חלון תחזוקה במערכת (ברירת המחדל של פריט 27).

### 13. כלי הלכידה
`netmon infra-capture --binding <מספר השיוך> --out exchange-capture.json`, לכל אחד משלושת השיוכים: „ארגון Exchange”,
„שרת Exchange” של שרת אחד, ו„נקודות קצה של Exchange” שלו. הצוות שולח את מספרי השיוכים. לבדוק שאין בקובץ שמות ארגון,
שרתים, מסדים או משתמשים שלכם. רק אז לשלוח. **לא** להשתמש ב-`--keep-free-text`.

### 14. החזרת המצב
- להחזיר את המסד מצעד 7 ואת התפקיד מצעד 11;
- לכבות את פקודות הניהול אם רוצים: בכרטיס ‹ „הפסקת השימוש בפקודות ניהול…” ‹ „כיבוי”, ובהגדרות ‹ תכונות;
- את השיוכים אפשר להשאיר או לבטל.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם |
|---|---|---|---|---|
| 1 | הרשאות; צעדי התפקיד המצומצם (פריט 29) | ברורים | | |
| 3 | בדיקת חיבור לספרייה | עברה, שם הארגון | | |
| 4 | שרתים, גרסאות, DAGs; קישור | SE „נתמך על ידי היצרן” | | |
| 5 | שיוכים בשרתים | בלי „גרסה לא נתמכת” | | |
| 6 | שירותים, תורים (פריט 24), מסדים | זהים | | |
| 7 | מסד לא בשרת המועדף (פריט 26) | צהוב | | |
| 8 | ‏SMTP בלי מייל; אישורים (פריט 25); OWA / EWS | כמתואר | | |
| 9 | שגיאות ביומן | זהות | | |
| 10 | פקודות ניהול: HTTPS (פריט 28), מצב עותקים | זהה ל-EMS | | |
| 11 | חשבון עם יותר פקודות | נחסם | | |
| 12 | מצב תחזוקה (פריט 27) | צהוב | | |
| 13 | קובץ לכידה | בלי שמות | | |
| 14 | החזרת המצב | הוחזר | | |

---

## Part B — the same steps in English (team)

| Step | Owner action | Proves / answers (all **unverified** until this round) | Recorded in |
|---|---|---|---|
| 1 | S3 account; configuration-NC read; the custom role (item 29) | S3 account sufficient for the Exchange servers' WMI / counters / logs; configuration-NC read for an ordinary account (hardening may block it); the custom-role steps | § 12 |
| 2 | Applications ON | — | — |
| 3 | Organisation device; `ldap` credential (both sources); connection test | `ldap` credential against a real DC: LDAPS bind, the `login_settings` source, NL-1 / NL-2 | § 12 |
| 4 | Bind preview, member link | Exchange objects in the configuration NC on SE (`msExchExchangeServer` `serialNumber` version, `networkAddress` DNS name, `msExchMDBAvailabilityGroup` attributes, database / copy objects and activation preference); matching to the S3 devices by DNS name | § 12; template marks |
| 5–6, 9 | `exchange_server` / `exchange_endpoints` per server | per-version Exchange service names, `MSExchangeTransport Queues`, `MSExchange Replication`, Active Manager / IS Store counters, MSExchange* event sources on SE; owner item 24 thresholds | § 12 |
| 7 | Database moved | the mounted-on join (`exchange_db_mount` matcher) and owner item 26 | § 12 |
| 8 | Probes | `probe` modes on a real SE (no mail commands — the server's SMTP protocol log), certificates (item 25), the HTTP endpoints' status codes | § 12 |
| 10 | Option B | psrpcore + our PSRP transport against the real `Microsoft.Exchange` endpoint (Kerberos, HTTPS per item 28); `Get-Command` in a restricted RBAC session; CLIXML of `Get-MailboxDatabaseCopyStatus` etc. on SE (architecture IT.11.16 #1–#3) | § 12; architecture IT.11 |
| 11 | Broader role | excess detection and block on a real RBAC role | § 12 |
| 12 | Server in maintenance | `Get-ServerComponentState` on a real server in maintenance; owner item 27 default | item 27 |
| 13 | Capture | S6-Q4 sanitiser on real LDAP / WS-Man / CLIXML answers → recorded SE fixtures | `tests/sim/*` |
| 14 | Undo | — | — |

### Verified by the team before the round (S6-Q0 … S6-Q5)

What the round does **not** have to prove again, and what only the owner's Exchange can show.
- **Stubs:** the fake AD with the synthetic organisation (`tests/sim/ldap/exchange.yaml`), the PSRP stub
  (`tests/sim/psrp`, synthetic CLIXML for SE / 2019, Kerberos from the KDC sim, RBAC profiles exact / excess /
  missing), the WS-Man sim's Exchange overlays (`tests/sim/winrm/exchange`, SE / 2019 / 2016), the SMTP sink with
  `--no-mail`, the HTTP target with `--exchange`. Every fixture is synthetic; nothing was recorded from a real server.
- **E2E:** the browser specs `tests/e2e/specs/i32…i35` (he / en, 1280 / 390, real backend against the stubs).
- **Backend:** `test_infra_exchange_e2e.py` (both DB modes) and the unit / NL tests named below.

| Step | Verified by the team (where) | Still unverified: the owner's round |
|---|---|---|
| 1 | — (the stubs accept any bind of the test account) | that the S3 account reads the Exchange classes / counters / logs; that an ordinary account can read the configuration NC; the custom-role steps (item 29; the guide S6-AR is still to be written) |
| 2 | <ul><li>OFF is today: every S6 endpoint 409, the `ldap` / `psrp` kinds and their tests refused, no template, no setting row, no request (E2E i32; `test_infra_off.py::test_infra_s6_exchange_off`).</li><li>The cmdlets switch sits under Applications; "Inactive — requires Applications" while stored ON; the dependency refused by the API (`422 feature_dependency`) (E2E i32).</li></ul> | — |
| 3 | <ul><li>The `ldap` credential and its test: the credential's own DC only, LDAPS with the CA, searches only, plain LDAP refused, NL-1 `secret_required` (`test_infra_ldap_credentials.py`, `test_infra_ldap_kind.py`, `test_infra_exchange_e2e.py`).</li><li>No LDAP write-type request reached the fake AD in any E2E step (i33–i35).</li></ul> | the bind against the owner's DC; the `login_settings` source with the owner's AD login settings; DNS SRV discovery |
| 4 | <ul><li>The preview: organisation, servers with DNS name / version / DAG, 2 DAGs, 5 databases, versions; link by DNS name, create, skip; an ambiguous name skipped with its candidates; nothing created before the confirm; the confirm sends exactly the rows chosen; applying it on a second device of the same organisation is refused, naming the device that has it (E2E i33; `test_infra_exchange_org.py`).</li><li>The same choices confirmed from the card after the first collection link and bind the members as chosen (E2E i33; the apply path itself: "Fix before the round" 3).</li><li>The card: members, the "new server" notices of servers that are not members, the DAGs, the members re-confirm from `members/preview` without a remote call (E2E i34; `test_infra_exchange_notices.py`).</li></ul> | the real objects and attributes on SE (`serialNumber`, `networkAddress`, `msExchMDBAvailabilityGroup`, copies and activation preference); **each version's support: see "Fix before the round"** |
| 5–6, 9 | <ul><li>`exchange_server` on the WS-Man overlay: services, transport queues (item 24 bounds from the settings, changed without a rebind: E2E i35), mounted databases, events (E2E i34 / i35; `test_infra_exchange_templates.py`).</li><li>The companion `exchange_endpoints` offered with its params and preview (E2E i33).</li><li>Only read-only WS-Man operations reached the sim (E2E i33–i35).</li></ul> | the real service names, counter names / instances and event sources on SE; **members bound by the organisation's confirm: see "Fix before the round"** |
| 7 | <ul><li>Item 26 from option A (the member's counters joined): "DB-SE-02 runs on qa-exse-01 (preferred: QA-EXSE-02)" on the card, the rollup warning; "off" shown, never driving the status; back to warning (E2E i34 / i35; `test_infra_exchange_views.py`).</li></ul> | a real activation move and its timing |
| 8 | <ul><li>SMTP 25 / 587: banner, EHLO, STARTTLS, QUIT only — no MAIL / RCPT / DATA (SMTP sink violations empty in E2E i34 / i35; `test_infra_probe_smtp_sink.py`).</li><li>Certificates: days left on 25 / 587 / 443 and the CN on the card within the 60-day warning (E2E i34).</li><li>OWA / EWS / Autodiscover: one unauthenticated GET, no redirect followed (HTTP target violations empty).</li></ul> | the owner's SMTP protocol log; real certificates and the real status codes of OWA / EWS / Autodiscover |
| 10 | <ul><li>The opt-in: the fixed list of 7, the explicit confirm, the privilege check first, the audit rows (E2E i34; `test_infra_exchange_e2e.py`).</li><li>Kerberos only, HTTPS, one `Command` per pipeline, never script text, only allow-listed cmdlets with typed parameters, runspace closed after each job (PSRP stub log in every E2E step; `test_infra_psrp_readonly.py`, `test_infra_psrp.py`).</li><li>Collected: the serving server, QA-EXSE-02's queues from the cmdlets, copy status sensors (E2E i34; `test_infra_exchange_e2e.py`).</li><li>Opt-out: nothing more reaches the stub (E2E i34).</li></ul> | the real `/PowerShell` endpoint with psrpcore (IT.11.16 #1), the RBAC session's proxy set and `Get-Command` (#2), serialized-data signing (#3), HTTPS on the owner's servers (item 28) |
| 11 | <ul><li>An excess account: "collection waits", accept with the digest shown, withdraw → blocked again; only `Get-Command` while blocked (E2E i34; `test_infra_exchange_e2e.py`, `test_infra_psrp_privileges.py`).</li></ul> | a real broader role |
| 12 | <ul><li>Item 27: the server in maintenance (`ServerWideOffline` inactive in the stub) → the rollup warning naming the server; "off" shown, never driving the status (E2E i34 / i35).</li></ul> | a real server in maintenance |
| 13 | <ul><li>`netmon infra-capture` of the three bindings: names replaced, cmdlets by allow-list ref; the stubs serve the file (`test_infra_capture_exchange.py`).</li></ul> | that the owner's names are all replaced before the file leaves the site |

### Fix before the round (found by S6-Q2 / S6-Q3)

1. **Versions without support** (DEFECT_VERSIONS): `exchange_org.yaml` has no `supported_versions`, so the
   organisation's versions are "unknown" with no support in the bind dialog and on the card. Step 4 expects SE
   „נתמך על ידי היצרן”.
2. **Members bound by the organisation's confirm** (DEFECT_CONFIRM_BIND): an `exchange_server` bound there has no
   version until the daily version probe, so it collects nothing but its version for up to a day; its
   `exchange_endpoints` gets no certificate sets (no CN on the card). Steps 4–9 depend on it.
3. **The members are not linked by the bind dialog** (DEFECT_BIND_MEMBERS): the member confirm sent right after the
   apply is checked against the stored `servers` set, which only the first collection writes, so it is refused
   (`422 unknown_server`; the dialog's toast says the servers were not linked). Today the admin has to wait for the
   first collection and confirm again on the card („סקירת השרתים…”). Step 4.3–4.4 describe the intended flow.
4. **Connection-test steps untranslated**: the `ldap` steps `bind` / `read` and the `psrp` steps `runspace` /
   `commands` are shown as these raw words in both languages, and the `commands` detail is English only. Steps 3 and
   10 quote the UI around them.
5. **The setup guide** `docs/setup/exchange-read-access(.he).md` (S6-AR) is not in the tree; step 1 needs it.

**Not asked of the owner, on purpose:**
- any password outside the admin tools and the credential forms;
- sending mail (no mail-flow probe in S6);
- enabling HTTP on the PowerShell endpoint;
- any `Set-*` / `New-*` cmdlet;
- the `--keep-free-text` capture option.
