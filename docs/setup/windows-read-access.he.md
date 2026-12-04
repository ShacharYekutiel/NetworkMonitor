# שרתי Windows: גישת קריאה בלבד ל-NetworkMonitor ‏(WinRM)

מיועד למנהל שרתי ה-Windows שינוטרו. הגרסה האנגלית: `windows-read-access.md`, והיא הקובעת כשיש הבדל.

NetworkMonitor קורא משרתי Windows **בלי סוכן**, דרך WinRM ‏(WS-Management, ‏HTTPS בפורט 5986). הוא שולח רק פעולות
קריאה: מנייה של מחלקות WMI וקריאה של כמה ערכי Registry קבועים. הוא לא מריץ פקודות או PowerShell, ולא משנה שום דבר
בשרת. את כל הצעדים כאן מבצע **אתה**, מנהל השרתים. NetworkMonitor לא מריץ שום דבר על השרתים שלך.

> מצב (4.12.2026): זו טיוטת S3. הצעדים נבדקו מול התיעוד של Microsoft, אבל עוד לא על שרת מעבדה. סקריפט הבדיקה
> (סעיף 7) עוד לא הורץ על Windows; סבב הבדיקה של S3 יריץ אותו ראשון.

## 1. חשבון דומיין ייעודי, בלי הרשאות מנהל

- צור משתמש דומיין רק לניטור, למשל `svc-netmon-read`.
- **אל** תוסיף אותו ל-Administrators, ‏Domain Admins, ‏Server Operators, ‏Backup Operators, ‏Account Operators,
  ‏Print Operators או Hyper-V Administrators.
- אם החשבון יכול לשנות משהו בשרת, NetworkMonitor **מפסיק לאסוף** מהשרת הזה עד שמנהל מאשר את הסיכון במפורש.

## 2. קבוצות מקומיות בשרתים (GPO אחד)

ב-GPO שמקושר ל-OU של השרתים: ‏*Computer Configuration › Preferences › Control Panel Settings › Local Users and Groups*.
הוסף את החשבון לקבוצות המובנות האלה:

| קבוצה | למה |
|---|---|
| Remote Management Users | גישת WinRM |
| Performance Monitor Users | מוני ביצועים |
| Event Log Readers | יומני System ו-Application |

בבקרי תחום אלה קבוצות מובנות של הדומיין, ומוסיפים אליהן פעם אחת (*Active Directory Users and Computers › Builtin*).

## 3. הרשאת קריאה ל-WMI

החשבון צריך **Enable Account** ו-**Remote Enable** (שתיהן קריאה בלבד) על: ‏`root\cimv2`, ‏`root\default`, ובאשכולות גם
`root\MSCluster`. בשרת בודד עושים את זה דרך `wmimgmt.msc` › ‏WMI Control › ‏Properties › ‏Security. לפריסה על הרבה
שרתים משתמשים בכלי של הארגון. NetworkMonitor לא מספק סקריפט שמשנה הרשאות.

## 4. ‏WinRM על HTTPS

- WinRM עם מאזין **HTTPS ‏(5986)** ואישור מה-CA הפנימי.
- בחומת האש פותחים את TCP 5986 **רק מכתובת שרת NetworkMonitor**.
- ‏HTTP ‏(5985) חסום ב-NetworkMonitor כברירת מחדל.

## 5. ‏Kerberos (ברירת המחדל)

- מוסיפים שרתים **בשם המלא (FQDN)**, לא בכתובת IP.
- השעון של שרת NetworkMonitor צריך להיות בהפרש של עד 5 דקות מבקרי התחום.
- **מציאת בקרי התחום (KDC):**
  - אם **הכניסה ל-NetworkMonitor ב-Kerberos ‏(SSO) כבויה**, המערכת מוצאת אותם לבד דרך DNS.
  - אם **SSO ב-Kerberos מופעל**, חיפוש ה-KDC ב-DNS כבוי לכל התהליך. ב-Kerberos יש הגדרה אחת כזו לתהליך, ו-SSO
    מכבה אותה. במקרה הזה **יש להזין בפרטי הגישה של WinRM את ה-KDC** (בקר תחום אחד או יותר). בלי זה מוצגת אזהרה,
    ובדיקת החיבור נכשלת עם הסבר.
- **תחומים מקוננים.** אם תחום ה-WinRM הוא תחום-האב של תחום ה-SSO (למשל תחום WinRM ‏`EXAMPLE.COM` ותחום SSO
  ‏`CORP.EXAMPLE.COM`), קובץ ה-`krb5.conf` שהמערכת יוצרת ממפה גם את הדומיין של ה-SSO לתחום ה-SSO, עם שורת הערה
  שמסבירה למה. שרתים ב-`corp.example.com` נשארים בתחום ה-SSO, ושרתים אחרים ב-`example.com` משתמשים בתחום ה-WinRM.
  אין צורך לעשות שום דבר בשביל זה.
- ‏NTLM כבוי כברירת מחדל.

## 6. מה לא לעשות

- לא להשתמש בחשבון מנהל „כדי שזה יעבוד”. אם משהו חסום, התצוגה המקדימה בשיוך אומרת בדיוק איזו הרשאה חסרה.
- לא לפתוח WinRM לכל הרשת.

## 7. בדיקה

**בשרת (לא חובה, קריאה בלבד):** מריצים את `deploy/windows-read-access/Test-NetmonReadAccess.ps1` ב-PowerShell
כמנהל של אותו שרת, למשל `.\Test-NetmonReadAccess.ps1 -Account EXAMPLE\svc-netmon-read -NetworkMonitorAddress 10.0.0.15`.
**הסקריפט לא משנה כלום.** הוא רק קורא (פקודות Get-*, קריאות WMI, והפעולה שמחזירה את רשימת ההרשאות של namespace),
לא מתחבר למחשב אחר ולא מדפיס סודות. בדיקה במאגר הקוד נכשלת אם פקודה כותבת תיכנס אליו אי פעם. הוא בודק:
- את שירות WinRM, את מאזין ה-HTTPS בפורט 5986 ואת האישור שלו (שם ותוקף), ושתעבורה לא מוצפנת ואימות Basic כבויים;
- את כלל חומת האש של 5986 ואת טווח הכתובות שלו;
- חברות ישירה בשלוש הקבוצות מסעיף 2, ושהחשבון לא חבר בקבוצה מורשית;
- הרשאות Enable Account ו-Remote Enable על `root\cimv2`, ‏`root\default` ו-`root\MSCluster` (אם קיים);
- בצומת אשכול: `Get-ClusterAccess` (קריאה בלבד, אף פעם לא Full).

הפלט הוא טבלת PASS / WARN / FAIL, וקוד היציאה הוא 0 (הכול עבר), 1 (אזהרות), 2 (כשל) או 3 (לא הצליח לרוץ). חברות דרך
קבוצות דומיין מדווחת כאזהרה ולא נבדקת לעומק; את התשובה הסופית נותנת בדיקת החיבור.

**ב-NetworkMonitor:** ‏הגדרות › פרופילי חיבור › פרופיל WinRM › בדיקה, מול שרת אחד לפי FQDN. כל השלבים צריכים לעבור,
והשלב האחרון צריך להציג „קריאה בלבד”.

## 8. אשכולות כשל (S4)

- נותנים לאותו חשבון **גישת קריאה לאשכול**: מריצים `Grant-ClusterAccess -User <DOMAIN\svc-netmon-read> -ReadOnly`
  פעם אחת, כמנהל האשכול.
- מוסיפים את ההרשאה ל-`root\MSCluster` (סעיף 3) בכל צומת.
- לעולם לא `-Full`. גישה מלאה לאשכול נחשבת „יכולה לשנות”, והאיסוף נחסם עד אישור.
- הקריאה נעשית **דרך הצמתים**, ולכן כל צומת צריך את סעיפים 2–4.
