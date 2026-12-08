# ‏SQL Server: גישת קריאה בלבד ל-NetworkMonitor

מיועד ל-DBA של SQL Server. הגרסה האנגלית: `sqlserver-read-access.md`, והיא הקובעת כשיש הבדל.
החוזה: `docs/architecture.md` § IT.10 ‏(S5), ו-data-model.md / api.md § [infra-S5].

NetworkMonitor קורא מ-SQL Server **בלי סוכן ולקריאה בלבד**. הוא מתחבר ב-TDS (מוצפן, TLS 1.2), נכנס פעם אחת, ושולח
רק שאילתות קטלוג קבועות: `SERVERPROPERTY`, ‏`sys.databases`, תצוגות `sys.dm_*`, וב-`msdb` את היסטוריית הגיבויים
ואת היסטוריית משימות ה-Agent. הוא לא קורא טבלאות של משתמשים, לא שולח טקסט מממשק האינטרנט, ולא משנה שום דבר. מה
שבאמת שומר על כך הוא הכניסה (login): צרו אותה עם ההרשאות שלמטה ובלי שום הרשאה אחרת.

את כל הצעדים כאן מבצע **אתה**. NetworkMonitor לא יוצר כניסות, משתמשים או הרשאות.

> מצב (6.12.2026): נכתב מול בניית S5 (שרת הדמה והקונטיינרים 2017–2025). מה שמסומן **לא מאומת** נבדק בסבב הבדיקה
> של הבעלים (`docs/dev/infra-s5-stop.md`). ‏SQL Server 2017 ומעלה בתמיכת Microsoft; 2016 עובד „במאמץ סביר”.
> ההרשאה `CONNECT ANY DATABASE` קיימת מ-SQL Server 2014.

## 1. הכניסה

אחת משתי האפשרויות:

- **כניסת SQL Server** (המסלול שנבדק; השרת צריך אימות במצב מעורב):
  ```sql
  CREATE LOGIN [netmon_ro] WITH PASSWORD = N'<מוקלדת רק כאן>', CHECK_POLICY = ON, DEFAULT_DATABASE = [master];
  ```
  את הסיסמה מקלידים רק ב-SSMS, ואחר כך בטופס פרטי ההתחברות של NetworkMonitor. לא בכרטיס תקלה, לא בצ'אט ולא בקובץ
  סקריפט ששומרים.
- **כניסת Windows ל-Kerberos**, למשל חשבון הדומיין ממדריך Windows ‏(`windows-read-access.he.md`):
  ```sql
  CREATE LOGIN [CORP\svc-netmon-read] FROM WINDOWS WITH DEFAULT_DATABASE = [master];
  ```
  ‏Kerberos דרך ספריית ה-SQL של NetworkMonitor **לא מאומת** עדיין על שרתים אמיתיים (סעיף 4).

## 2. הרשאות ברמת השרת (בדיוק שלוש)

```sql
GRANT VIEW SERVER STATE    TO [netmon_ro];  -- תצוגות sys.dm_* (סשנים, המתנות, מונים, מצב AG)
GRANT VIEW ANY DEFINITION  TO [netmon_ro];  -- המטא-נתונים של כל המסדים
GRANT CONNECT ANY DATABASE TO [netmon_ro];  -- פתיחת כל מסד לגודל ולניצול היומן (2014 ומעלה)
```

ב-SQL Server 2022 ומעלה `VIEW SERVER STATE` עדיין עובדת וכוללת את ההרשאות המפוצלות החדשות
(`VIEW SERVER PERFORMANCE STATE`, ‏`VIEW SERVER SECURITY STATE`). אפשר גם לתת אותן במקומה: NetworkMonitor מחשיב
**כל הרשאת `VIEW …`** כקריאה.

## 3. ‏`msdb`: גיבויים ומשימות Agent

```sql
USE [msdb];
CREATE USER [netmon_ro] FOR LOGIN [netmon_ro];
ALTER ROLE [SQLAgentReaderRole] ADD MEMBER [netmon_ro];  -- תפקיד הקריאה של SQL Agent (לא ב-Express: אין Agent)
GRANT SELECT ON [dbo].[backupset] TO [netmon_ro];         -- הגיבוי המלא / ההפרשי / של היומן האחרון לכל מסד
GRANT SELECT ON [dbo].[sysjobs] TO [netmon_ro];           -- רשימת המשימות (לא ב-Express)
GRANT SELECT ON [dbo].[sysjobhistory] TO [netmon_ro];     -- הריצה האחרונה של כל משימה (לא ב-Express)
```

ב-Express מדלגים על השורות של `SQLAgentReaderRole`, ‏`sysjobs` ו-`sysjobhistory`. ‏NetworkMonitor לא שולח את שאילתת
המשימות ל-Express.

שאילתת משימות ה-Agent קוראת ישירות את הטבלאות `msdb.dbo.sysjobs` ו-`msdb.dbo.sysjobhistory`. תפקידי SQL Agent של
Microsoft (כולל `SQLAgentReaderRole`) **לא** נותנים `SELECT` על הטבלאות האלה (הם קוראים דרך `sysjobs_view` ודרך
הפרוצדורות `sp_help_job…`), ולכן בלי שתי שורות `GRANT SELECT` קבוצת "משימות Agent" נכשלת עם
`SQL error 229: The SELECT permission was denied on the object 'sysjobs', database 'msdb', schema 'dbo'.`

לידיעה: התפקיד `SQLAgentReaderRole` של Microsoft כולל את `SQLAgentUserRole`, ולכן הכניסה יכולה גם ליצור ולנהל
משימות SQL Agent משלה (הן רצות רק בהרשאות של הכניסה עצמה). ‏NetworkMonitor רק קורא: הוא אף פעם לא יוצר משימות ולא
משנה אותן. בדיקת החיבור (וגם בדיקת ההרשאות של הכניסה) מציגה זאת כשורת **מידע**, לא כאזהרה, וזה אף פעם לא עוצר את
האיסוף. אם המדיניות שלכם אוסרת גם את זה, פנו לצוות לפני שאתם משמיטים את התפקיד.

## 4. החיבור

- **ההצפנה תמיד פעילה.** ‏NetworkMonitor מבקש הצפנה („חובה (TLS)”, ‏TLS 1.2 בתוך TDS). לשרת צריך להיות אישור: מ-CA
  פנימי (מדביקים את אישור ה-CA בפרטי ההתחברות אם NetworkMonitor עוד לא סומך עליו), או האישור של השרת עצמו, נעוץ לפי
  טביעת האצבע SHA-256 שלו (בדיקת החיבור מציעה זאת).
- **הצפנה מחמירה (TDS 8) עדיין לא נתמכת.** שרת שמוגדר ל-*Force Strict Encryption* נכשל בבדיקת החיבור בשלב `tls`
  עם ההודעה „הצפנה מחמירה (TDS 8) עדיין לא נתמכת ב-NetworkMonitor. השתמשו בהצפנת חובה.”. משאירים את ההגדרה הזו
  כבויה בשרתים ש-NetworkMonitor קורא.
- **חומת אש:** ‏TCP 1433 (או הפורט של המופע) משרת NetworkMonitor. למופע בעל שם בלי פורט קבוע: גם UDP 1434 ‏(SQL
  Server Browser), ובפרטי ההתחברות מסמנים „איתור הפורט דרך SQL Server Browser (UDP 1434)”.
- **‏Kerberos:** מזינים את ההתקן לפי ה-**FQDN** שלו; ‏NetworkMonitor מבקש את ה-SPN ‏`MSSQLSvc/<FQDN>:<port>`. לחשבון
  השירות של SQL Server צריך להיות SPN רשום כזה. לבדיקה בלי לשנות דבר:
  `setspn -Q MSSQLSvc/sql01.corp.example:1433`. רישום SPN חסר הוא שינוי שלכם (`setspn -S`), לא של NetworkMonitor.
  איזו צורת SPN צריך מופע בעל שם שמגיעים אליו דרך ה-Browser — **לא מאומת**.
- **‏NTLM** נחסם אלא אם ההגנה „לאפשר NTLM” מופעלת. עדיף כניסת SQL או Kerberos.

## 5. מה לא לתת

‏NetworkMonitor בודק את הרשאות הכניסה בבדיקת החיבור, בתצוגה המקדימה של השיוך, בחיבור הראשון של כל סשן ופעם ביום.
כל אחד מאלה גורם לבדיקה לדווח **„יותר מהרשאות קריאה”**. כשההגנה „חסימת כניסות SQL Server שיכולות לשנות את השרת”
פעילה (ברירת המחדל), המופע לא נאסף עד שמנהל מקבל את הסיכון:

- כל **תפקיד שרת** קבוע: `sysadmin`, ‏`serveradmin`, ‏`securityadmin`, ‏`setupadmin`, ‏`processadmin`, ‏`diskadmin`,
  ‏`dbcreator`, ‏`bulkadmin`;
- כל **הרשאת שרת** מלבד `CONNECT SQL`, ‏`CONNECT ANY DATABASE` והרשאות `VIEW …`: למשל `CONTROL SERVER`,
  ‏`ALTER ANY LOGIN`, ‏`ALTER ANY DATABASE`, ‏`IMPERSONATE ANY LOGIN`, ‏`ALTER SETTINGS`, ‏`SHUTDOWN`;
- ב**כל** מסד: חברות ב-`db_owner`, ‏`db_ddladmin`, ‏`db_datawriter`, ‏`db_securityadmin` או `db_accessadmin`, או
  הרשאת מסד מלבד `CONNECT`, ‏`SELECT`, ‏`SHOWPLAN` והרשאות `VIEW …` (למשל `EXECUTE`, ‏`INSERT`, ‏`ALTER`, ‏`CONTROL`
  על המסד כולו).

וגם לא להוסיף את הכניסה ל-`db_datareader` ולא לתת `SELECT` על מסדים שלמים: הבדיקה מחשיבה זאת כקריאה, אבל
NetworkMonitor לא צריך את הנתונים שלכם, ועדיף שלא יוכל לקרוא אותם.

מה הבדיקה **לא** רואה: הרשאות על אובייקט בודד (למשל `SELECT` על `msdb.dbo.backupset`, או `EXECUTE` על פרוצדורה
אחת) — הן לא מדווחות, לא לטוב ולא לרע. מסדים שההגדרה „מסדי נתונים שבדיקת ההרשאות של SQL מדלגת עליהם” מציינת
(פריט בעלים 40, ריקה כברירת מחדל) לא נבדקים בכלל, ולכן הרשאות עודפות בתוכם לא יתגלו.

## 6. בדיקה לפני שמוסיפים ל-NetworkMonitor

‏`deploy/sqlserver-read-access/check-netmon-login.sql` הוא דוח **לקריאה בלבד**. פותחים אותו ב-SSMS בחיבור של
מנהל, כותבים את שם הכניסה בשורה `DECLARE @login` שמתחת לכותרת, ומריצים הכול
כאצווה אחת. הוא:
- מציג את הכניסה, תפקידי השרת והרשאות השרת שלה, ואת המשתמש, התפקידים והרשאות ה-`SELECT` על `backupset`, ‏`sysjobs`
  ו-`sysjobhistory` ב-`msdb`;
- מציג בכל מסד פעיל את המשתמש של הכניסה, התפקידים והרשאות המסד;
- חוזר על הבדיקה של המוצר **בשם הכניסה** (`EXECUTE AS LOGIN … REVERT`, אותן שאילתות ש-NetworkMonitor שולח),
  ומסיים בשורה אחת: `RESULT: READ-ONLY`, ‏`RESULT: EXCESS (…)` או `RESULT: MISSING (…)`
  (או `RESULT: NOT CHECKED AS THE LOGIN` כשההתחזות נדחתה).

אין בו סיסמה, והוא לא יוצר, לא נותן ולא משנה שום דבר. אם ההתחזות לכניסה נדחית (כניסת Windows שהשרת לא מגיע לדומיין
שלה), החלק הראשון עדיין רץ, והחלק האחרון אומר זאת.

## 7. בדיקה ב-NetworkMonitor

הגדרות ‹ „פרופילי חיבור” ‹ „הוספת פרופיל” ‹ סוג **„SQL Server”** (או בהתקן: עריכה ‹ „פרטי התחברות ל-SQL Server”),
ואז בדיקת החיבור („בדיקת חיבור SQL Server”) ל-FQDN של השרת. צפוי: כל השלבים עוברים (resolve / connect / tls /
login / about / privileges), וב„הרשאות הכניסה” כתוב „לחשבון ה-SQL הרשאות קריאה בלבד”.
