# ‏Exchange Server: גישת קריאה בלבד ל-NetworkMonitor

מיועד למנהל Exchange ו-Active Directory. הגרסה האנגלית: `exchange-read-access.md`, והיא הקובעת כשיש הבדל.
המדריך נבנה על מדריך שרתי Windows ‏(`windows-read-access.he.md`).

NetworkMonitor מנטר את Exchange **בלי סוכן ובקריאה בלבד**, בשני חלקים:
- **חלק א' (תמיד):** קורא כל שרת Exchange כמו שרת Windows (שירותים, מוני ביצועים, יומן Application, מפתח Registry אחד
  לגרסה); קורא את הגדרות Exchange מ-Active Directory (**חיפוש LDAP בלבד**); ובודק מבחוץ את הכתובות של השרת (‏SMTP
  **בלי לשלוח מייל**, תעודות, OWA / EWS / autodiscover בלי כניסה).
- **חלק ב' (אופציונלי, כבוי כברירת מחדל):** מריץ **שבע פקודות `Get-*` קבועות** (ועוד `Get-Command` לבדיקת ההרשאות)
  ב-PowerShell של Exchange, כדי לקרוא את מצב עותקי המסדים. אלה פקודות בודדות, אף פעם לא טקסט של סקריפט, עם חשבון
  שהתפקיד שלו לא מאפשר שום דבר אחר.

את כל הצעדים מבצע **אתה**. NetworkMonitor לא יוצר חשבונות, תפקידים או הגדרות ב-Exchange או ב-AD.

> מצב (4.12.2026): טיוטת S6. מה שמסומן **לא מאומת** ייבדק בסבב הבדיקה על Exchange SE. רק Exchange Subscription
> Edition בתמיכת Microsoft; ‏2019 ו-2016 עובדים „במאמץ מיטבי”.

## 1. שרתי Exchange (חלק א', WinRM)

לבצע את סעיפים 1–5 של מדריך שרתי Windows בכל שרת Exchange, עם אותו חשבון (למשל `svc-netmon-read`). אין צורך ביותר.
- הגרסה נקראת מהמפתח `HKLM\SOFTWARE\Microsoft\ExchangeServer\v15\Setup`. אם משתמש שאינו מנהל לא יכול לקרוא אותו (**לא
  מאומת**), הגרסה נלקחת מ-AD.
- להוסיף כל שרת לפי **שם מלא (FQDN)**, ולשייך **שרת Windows** ו-**שרת Exchange**. החלון מציע גם **כתובות Exchange**
  (סעיף 3).

## 2. קריאה מ-Active Directory (חלק א', LDAP)

NetworkMonitor קורא את אובייקטי Exchange ב-**Configuration** (הארגון, השרתים, ה-DAGs, המסדים והעותקים). הוא שולח רק
**חיפוש** LDAP, ואף פעם לא מוסיף, משנה או מוחק.

**חשבון** — אחד מהשניים:
- **הגדרות הכניסה של AD ב-NetworkMonitor** (אם כבר יש כניסה ב-AD דרך LDAPS או StartTLS): בפרופיל LDAP לבחור „להשתמש
  בהגדרות הכניסה של AD”. בלי חשבון וסיסמה חדשים.
- **משתמש דומיין ייעודי**, למשל `svc-netmon-ldap`, בלי קבוצות מעבר ל-Domain Users. בדרך כלל כל משתמש מחובר יכול לקרוא
  את הגדרות Exchange; אם הקשחה אצלכם חסמה את זה (**לא מאומת**), בדיקת החיבור תראה.

**הצפנה:** ‏LDAP רגיל נדחה תמיד.
- ‏**LDAPS** (פורט 636, ברירת המחדל) או **StartTLS** בפורט 389.
- התעודה של בקרי התחום מה-CA הפנימי (להדביק את תעודת ה-CA בפרופיל אם צריך), או נעיצת טביעת אצבע SHA-256.
- כניסה עם **UPN** וסיסמה, רק מעל TLS.

**בקרי תחום:** עד ארבעה לפי שם, או שם הדומיין (ואז הם נמצאים ב-DNS).

## 3. בדיקות מבחוץ (חלק א')

התבנית **כתובות Exchange** בודקת כל שרת מהשרת של NetworkMonitor, בלי כניסה ו**בלי לשלוח מייל**: ב-SMTP נשלחים רק
`EHLO`, ‏`STARTTLS` ו-`QUIT` (אף פעם לא `MAIL FROM`).

| בדיקה | פורט |
|---|---|
| ‏SMTP | ‏25 ו-587 (באנר, STARTTLS, תעודה) |
| תעודת HTTPS | ‏443 |
| ‏OWA, ‏EWS, ‏autodiscover | ‏443, ‏`GET` אחד לכל כתובת, בלי פרטי גישה; 200, 302 או 401 = „זמין” |

חומת אש: לפתוח את הפורטים האלה **רק מהכתובת של NetworkMonitor**.

## 4. סיכום גישת רשת

| מ-NetworkMonitor אל | פורט | חלק |
|---|---|---|
| כל שרת Exchange | ‏5986 ‏(WinRM HTTPS) | א' |
| כל שרת Exchange | ‏25, ‏587, ‏443 | א' |
| בקרי תחום | ‏636 ‏(LDAPS) או 389 ‏(StartTLS) | א' |
| בקרי תחום | ‏88 ‏(Kerberos), ‏53 ‏(DNS) | א', ב' |
| כל שרת Exchange | ‏443 ‏(`https://<FQDN>/PowerShell/`) | ב' |

## 5. פקודות ניהול (חלק ב', אופציונלי)

חלק ב' **כבוי** עד שמנהל NetworkMonitor מפעיל *הגדרות › תכונות › פקודות ניהול* **וגם** את המתג בכרטיס הארגון. בלי
שניהם לא נפתח שום חיבור PowerShell.

### 5.1 חשבון ייעודי
משתמש דומיין **חדש** רק לזה, למשל `svc-netmon-exch`. לא החשבון של סעיף 1, ובלי קבוצות תפקידים אחרות.

### 5.2 תפקיד מותאם עם שבע הפקודות בלבד

`Get-MailboxDatabaseCopyStatus`, ‏`Get-MailboxDatabase`, ‏`Get-DatabaseAvailabilityGroup`, ‏`Get-ExchangeServer`,
‏`Get-ServerComponentState`, ‏`Get-Queue`, ‏`Get-ExchangeCertificate` (מטא-דאטה של התעודה בלבד, אף פעם לא המפתח
הפרטי). ‏`Get-Command` היא פקודה רגילה בכל חיבור מרוחק ל-Exchange (לא חלק מהתפקיד); משתמשים בה רק לבדיקת ההרשאות
(**לא מאומת** שהיא תמיד קיימת).

**לא** להשתמש בקבוצה המובנית View-Only Organization Management: היא קוראת גם את המאפיינים של כל תיבות הדואר.

ב-Exchange Management Shell, כמנהל ארגון Exchange (השמות לדוגמה):
1. `New-ManagementRole -Name "NetworkMonitor Read" -Parent "View-Only Configuration"`
2. `Get-ManagementRoleEntry "NetworkMonitor Read\*"` — רשימת הפקודות בתפקיד.
3. להסיר **כל** פקודה שאינה אחת משבע הפקודות (הפקודה המלאה בגרסה האנגלית, סעיף 5.2), ולבדוק שוב: בדיוק שבע.
4. `New-RoleGroup -Name "NetworkMonitor Read Group" -Roles "NetworkMonitor Read" -Members svc-netmon-exch`

**לא מאומת:** שכל שבע הפקודות נמצאות ב-View-Only Configuration בגרסה שלכם. אם אחת חסרה, **לא** לבחור תפקיד רחב יותר:
להודיע לצוות. הנתונים של הפקודה הזו יוצגו „לא מורשה”, והשאר יעבוד. (פריט 29: כרגע אלה צעדים מתועדים, בלי סקריפט
שיוצר את התפקיד.)

### 5.3 ‏PowerShell של Exchange דרך HTTPS
- הכתובת: `https://<FQDN של השרת>/PowerShell/`. ‏**HTTPS נדרש** כברירת מחדל (הגדרות › הגנות). לוודא שהכתובת עונה ב-443.
- התעודה ב-443 צריכה להיות מהימנה **ולכלול את ה-FQDN של השרת**. אם היא כוללת רק `mail.example.com`: להוסיף את שמות
  השרתים, או לנעוץ את טביעת האצבע שלה בפרופיל.
- ‏HTTP רק אם מכבים את ההגנה, ואז עדיין רק עם הצפנת Kerberos. ממליצים על HTTPS.

### 5.4 ‏Kerberos בלבד
- כניסה ב-**Kerberos בלבד** (לא NTLM, לא Basic): UPN וסיסמה, או keytab, בפרופיל „פקודות Exchange” בלבד.
- שם השירות `HTTP/<FQDN של השרת>`; להוסיף שרתים לפי FQDN. שעון עד 5 דקות הפרש מבקרי התחום.
- אם הכניסה ל-NetworkMonitor ב-Kerberos ‏(SSO) פעילה, להזין בקר תחום כ-KDC בפרופיל.

### 5.5 בדיקת ההרשאות (יותר מדי הרשאות = האיסוף נעצר)
בבדיקת חיבור, בהפעלה ופעם ביום, NetworkMonitor מריץ `Get-Command` ומשווה לשבע הפקודות ולפקודות הרגילות של החיבור
(הרשימה המדויקת **לא מאומתת**).
- **יותר** (למשל פקודת `Set-*`) → האיסוף בחלק ב' **נעצר** עד שמנהל NetworkMonitor מאשר את הסיכון במפורש. הכרטיס מציג
  את הפקודות העודפות.
- פקודה חסרה אינה „יותר מדי”: הנתונים שלה מוצגים „לא מורשה”.
- אם אי אפשר לקרוא את הרשימה: אזהרה, והאיסוף ממשיך.

לבדיקה בעצמך (קריאה בלבד): `Get-ManagementRoleAssignment -RoleAssignee svc-netmon-exch` ו-
`Get-ManagementRoleEntry "NetworkMonitor Read\*"`. צפוי: הקצאה אחת ושבעה שמות.

## 6. בדיקה ב-NetworkMonitor
*הגדרות › פרופילי חיבור › בדיקה*:
- **LDAP:** ‏resolve → connect → tls → bind → read, ושם הארגון שנמצא.
- **פקודות Exchange:** ‏resolve → connect → tls → auth → runspace → commands; בשלב האחרון צפוי „רק הפקודות המאושרות”.

## 7. מה לא לעשות
- לא לתת לאף חשבון הרשאות מנהל, Organization Management או View-Only Organization Management.
- לא לפתוח WinRM, ‏LDAP או את PowerShell של Exchange לכל הרשת — רק מהשרת של NetworkMonitor.
- לא להדביק סיסמאות בשום מקום חוץ מהטפסים של NetworkMonitor.
