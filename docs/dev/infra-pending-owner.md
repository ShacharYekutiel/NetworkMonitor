# החלטות שממתינות לבעלים — S2 NetApp ONTAP

Architect, 2026-12-03. The owner is away until Sunday; the line keeps building. Each decision below has a
**provisional default** the team builds behind now. Every default is a template value, a per-binding / per-set
setting or a global setting — so the owner's answer changes data, never needs a migration, and can be switched back.
Technical choices were settled by the architect and are not listed here (architecture.md § IT.7). Contract:
architecture.md § IT.7, data-model.md / api.md § [infra-S2]; tasks: `docs/dev/infra-s2-plan.md`.

## מה הבנתי

S2 פירושו שהמערכת תדע לנטר אשכול NetApp ONTAP מבלי להתקין עליו כלום ומבלי לשנות בו כלום: מוסיפים את כתובת הניהול של
האשכול כ„התקן שירות”, נותנים לו משתמש לקריאה בלבד (סיסמה מוקלדת רק בטופס של NetworkMonitor), ומשייכים את התבנית
„NetApp ONTAP”. מאותו רגע נאספים, דרך ה-REST של ONTAP (קריאות GET בלבד, HTTPS בלבד, עם בדיקת אישור או נעיצת אישור כמו
ב-VMware): מצב הצמתים וה-HA (האם השתלטות אפשרית), ה-aggregates (שכבות מקומיות) עם אחוז תפוסה ותחזית „ימים עד
מלא”, ה-volumes וה-LUNs, הדיסקים (תקולים, ספייר), ה-SVMs, הפורטים וה-LIFs (האם בבית), קשרי SnapMirror (תקינות
ופיגור), ואירועי EMS. כל ערך הוא חיישן רגיל או שורה בתצוגה — עם היסטוריה, ספים, כללי התראה, קיבוץ ותחזוקה — ויש לוח
מחוונים מוכן „אשכול NetApp” שכל משתמש מעתיק לעצמו ועורך. הכול מאחורי המתג „אחסון” שכבוי כברירת מחדל; כבוי = המוצר
בדיוק כמו היום. כמו ב-VMware: אם החשבון יכול **לשנות** משהו באשכול, האיסוף נחסם עד שמנהל מאשר במפורש „אני מקבל את
הסיכון” (ניתן לביטול). כל גרסאות ONTAP שבתמיכת NetApp נתמכות: לפי טבלת התאריכים של NetApp עצמה (נקראה היום), 9.10.1 עד
9.19.1 בתמיכה היום — כולל 9.12.1 שלך, שנמצאת בתמיכה מוגבלת עד 28.02.2028 (לפי ההחלטה שלך ש„תמיכה מוגבלת” נחשבת;
„שירות עצמי” לא נחשב). גרסאות ישנות יותר עובדות „במאמץ מיטבי”. בדיקה מול ה-9.12 שלך תהיה בסבב בדיקה נפרד עם תסריט
בעברית, כמו ב-VMware.

---

## 1. לאילו volumes יהיה חיישן משלהם?

**השאלה:** באשכול יכולים להיות מאות או אלפי volumes. כל volume מופיע תמיד בתצוגה (עם אחוז תפוסה), וחיישן מסכם
„volumes מעל 85% / 95%” מכסה את כולם. השאלה היא לאילו volumes ליצור **חיישן נפרד** (היסטוריה, גרף, תחזית „ימים עד
מלא”, התראה בשם ה-volume).

**האפשרויות:**
- א. כל volume של נתונים (סוג RW), חוץ מ-volume השורש של כל SVM — עד תקרה של 500 לאשכול (הגדרה שניתן להגדיל; מעבר
  לתקרה ה-volumes עדיין מופיעים ומכוסים בחיישן המסכם, ומוצגת הודעה שהתקרה הושגה).
- ב. רק volumes לפי כללים שהמנהל מגדיר (שם, SVM) — ברירת מחדל: אף אחד; רק החיישן המסכם.
- ג. כל ה-volumes כולל volumes של יעד SnapMirror (DP).

**ההמלצה:** א — זה מה שאיש אחסון מצפה לראות, ותחזית „ימים עד מלא” צריכה חיישן. volumes של יעד SnapMirror מתמלאים
לפי המקור, ולכן לא כדאי לאזעק עליהם בנפרד.

**ברירת המחדל הזמנית (כבר בבנייה):** א. הפיכה: כללי ההוספה והתקרה ניתנים לשינוי לכל שיוך ולכל תבנית, בלי מיגרציה.

## 2. volume (או LUN, או קשר SnapMirror) שנעלם מהאשכול — אזהרה או התראה?

**השאלה:** לפי ההחלטה שלך (D17) דבר שנעלם לא נמחק בשקט — הוא מסומן „לא קיים עוד” ומטופל לפי מדיניות. ב-NetApp
מחיקת volume היא בדרך כלל פעולה מכוונת של איש האחסון. מה יקרה לחיישן של volume שנמחק?

**האפשרויות:**
- א. **אזהרה (צהוב)** שנשארת עד שמשתמש מחליט (להשאיר / להשהות / למחוק את החיישן).
- ב. **התראה (אדום)** — כמו תקלה.
- ג. אדום ל-7 ימים ואחר כך השהיה אוטומטית (ברירת המחדל הכללית של התשתית).

שורות של volumes שנמחקו **בלי** חיישן נשארות גלויות כ„לא קיים עוד” 30 יום (אותה הגדרה כמו מכונות וירטואליות
שנמחקו) ואז נמחקות מהרשימה — אחרת רשימת ה-volumes גדלה בלי סוף.

**ההמלצה:** א — גלוי, לא רועש, ולא נעלם בשקט.

**ברירת המחדל הזמנית:** א. הפיכה: המדיניות היא הגדרה של כל קבוצת מופעים (per set) — שינוי בממשק, בלי מיגרציה.

## 3. אירועי EMS — מה מאזעק, מה נרשם?

**השאלה:** EMS הוא יומן האירועים של ONTAP. חלק מהאירועים מכפילים חיישנים שכבר יש לנו (למשל volume מלא, דיסק
שנכשל), כמו שהיה עם ההתראות של vCenter (החלטה 5 ב-VMware).

**האפשרויות:**
- רמות: (1) רק emergency + alert מאזעקים באדום, error בצהוב; (2) רק emergency + alert; (3) גם warning / notice.
- כפילויות: (א) רשימת החרגה ברירת מחדל של אירועים שמכפילים את החיישנים שלנו (לא נספרים, אבל נרשמים); (ב) הכול נספר.
- רישום: (א) כל אירוע error ומעלה נרשם גם ביומן האירועים של NetworkMonitor (עד 100 לכל איסוף; מעבר לזה אירוע סיכום
  אחד עם המספר — שום דבר לא נזרק בשקט); (ב) רק ספירה בחיישן.

**ההמלצה:** רמות (1), כפילויות (א), רישום (א) — כמו ההחלטה שלך ב-vCenter: בעיה אחת → התראה אחת, אבל הכול גלוי.

**ברירת המחדל הזמנית:** כמו ההמלצה. שמות האירועים ברשימת ההחרגה מסומנים „לא מאומתים” עד הבדיקה מול ה-9.12. הפיכה:
רשימת ההחרגה היא פרמטר של השיוך, הרמות הן ספים של החיישן, ו-„100 לאיסוף” היא הגדרה (0 = ספירה בלבד).

## 4. ביצועים (IOPS, השהיה, תפוקה) כבר ב-S2?

**השאלה:** תכנון S2 כולל בריאות וקיבולת. ONTAP מחזיר גם נתוני ביצועים (IOPS, השהיה, תפוקה) באותן קריאות, בלי עומס
נוסף משמעותי. לכלול אותם עכשיו?

**האפשרויות:**
- א. לכלול כערוצים (גרפים והיסטוריה) לאשכול, ל-aggregates ול-volumes שיש להם חיישן — **בלי ספי התראה** כברירת מחדל.
- ב. לכלול עם ספי השהיה (למשל אזהרה מעל 5 ms).
- ג. לדחות לשלב מאוחר.

**ההמלצה:** א — מקבלים היסטוריה מהיום הראשון, ולא ממציאים סף השהיה שלא מתאים לכל סביבה. מי שרוצה מגדיר סף בעצמו.

**ברירת המחדל הזמנית:** א (רק בגרסאות 9.10.1 ומעלה; בישנות יותר הערוץ מסומן „לא נתמך בגרסה זו”). הפיכה: גרסת
תבנית חדשה מוסיפה או מסירה ערוצים, בתצוגה מקדימה כרגיל.

## 5. איזה חשבון ממליצים, ומה נחשב „יותר מדי הרשאות”?

**השאלה:** החסימה (כמו ב-VMware) חלה על חשבון שיכול **לשנות** משהו. אבל גם התפקיד המובנה `readonly` של ONTAP קורא
יותר ממה שצריך — כולל הגדרות אבטחה (רשימת משתמשים, תפקידים, אישורים). אפשר להגדיר תפקיד מותאם שקורא רק את הנתיבים
שהתבנית צריכה, אבל זה יותר עבודה ודורש עדכון כשהתבנית גדלה.

**האפשרויות:**
- א. חוסמים רק על הרשאות שינוי; על „קריאה רחבה” מציגים שורת מידע (לא אזהרה) עם מתכון לתפקיד מותאם. מדריך ההתקנה
  ממליץ על `readonly` המובנה (פשוט), והתפקיד המותאם כאפשרות „מחמירה יותר”.
- ב. כמו א, אבל „קריאה רחבה” מסומנת כאזהרה קבועה על ההתקן.
- ג. דורשים תפקיד מותאם (חוסמים גם `readonly` המובנה עד אישור).

**ההמלצה:** א — `readonly` המובנה לא יכול לשנות כלום, NetApp לא מאפשרת לשנות תפקידים מובנים, וזה מה שרוב
הארגונים יגדירו; חסימה עליו תהיה רעש.

**ברירת המחדל הזמנית:** א. הפיכה: מעבר ל-ב או ג הוא שינוי קטן בקוד הבדיקה, בלי מיגרציה ובלי שינוי נתונים.

## 6. צמתי ONTAP (nodes) — התקנים בעץ או שורות בתוך האשכול?

**השאלה:** ב-VMware החלטת שכל ESXi יהיה התקן (כי מכונות וירטואליות תלויות בו ומצב תחזוקה צריך לעבור אליהן).
ב-NetApp אין תלות כזו: הצמתים הם חלק מהאשכול.

**האפשרויות:**
- א. הצמתים הם שורות + חיישן לכל צומת **בתוך התקן האשכול** (לא מופיעים כהתקנים נפרדים בעץ).
- ב. כל צומת הופך להתקן (אחרי תצוגה מקדימה ובחירת קבוצה, כמו ESXi), משויך לאשכול.

**ההמלצה:** א — פשוט יותר, בלי התקנים כפולים; ניטור החומרה של הצמתים (כרטיס ה-SP / BMC) ייכנס בשלב החומרה, ואז
אפשר לקשר.

**ברירת המחדל הזמנית:** א. הפיכה: בחירה ב-ב תוסיף בהמשך את אותו תהליך „תצוגה מקדימה ← אישור” של ESXi; שום דבר שנאסף
עכשיו לא הולך לאיבוד.

## 7. אימות תאריכי התמיכה של ONTAP (צריך כניסה לאתר התמיכה של NetApp)

**השאלה:** ב-3.12 קראנו את מאמר הידע של NetApp „What are the ONTAP Software Version Support dates”
(`kb.netapp.com`). ב-4.12 ניסינו לקרוא אותו שוב לאימות, והאתר מפנה עכשיו למסך הכניסה (SSO) של NetApp — אין לנו
חשבון שם. לך יש כניסה לאתר התמיכה. אפשר לפתוח את המאמר ולהשוות לרשימה שלמטה? אלה בדיוק התאריכים שבתבנית
(`netapp_ontap`, 14 טווחי גרסאות). לפיהם המערכת קובעת אוטומטית, לפי התאריך בלבד, מתי גרסה עוברת מ„בתמיכת היצרן”
ל„מאמץ מיטבי”.

| גרסה | סוף תמיכה מלאה | סוף תמיכה מוגבלת (נחשבת — עד אז „בתמיכה”) | סוף שירות עצמי (לא נחשב) |
|---|---|---|---|
| 9.19.1 | 2029-07-31 | 2031-07-31 | 2034-07-31 |
| 9.18.1 | 2029-01-31 | 2031-01-31 | 2034-01-31 |
| 9.17.1 | 2028-09-30 | 2030-09-30 | 2033-09-30 |
| 9.16.1 | 2028-02-26 | 2030-01-31 | 2033-01-31 |
| 9.15.1 | 2027-07-31 | 2029-07-31 | 2032-07-31 |
| 9.14.1 | 2027-01-31 | 2029-01-31 | 2032-01-31 |
| 9.13.1 | 2026-06-30 | 2028-06-30 | 2031-06-30 |
| 9.12.1 | 2026-02-28 | 2028-02-28 | 2031-02-28 |
| 9.11.1 | 2025-07-31 | 2027-07-31 | 2030-07-31 |
| 9.10.1 | 2025-01-31 | 2027-01-31 | 2030-01-31 |
| 9.9.1 | 2024-06-30 | 2026-06-30 | 2029-06-30 |
| 9.8 | 2023-12-31 | 2025-12-31 | 2028-12-31 |
| 9.7 | 2023-07-31 | 2025-07-31 | 2028-07-31 |
| 9.6 | 2022-06-30 | 2024-06-30 | 2027-06-30 |

שימו לב במיוחד ל-9.16.1: סוף התמיכה המלאה (26.02.2028) לא נופל בסוף חודש כמו בשאר הגרסאות. כך קראנו, אבל הקריאה
עברה דרך כלי סיכום, ולכן כדאי לבדוק את השורה הזו בעין. אם יש במאמר גרסה חדשה יותר מ-9.19.1, נשמח לשמוע.

**האפשרויות:**
- א. התאריכים תואמים — מסמנים אותם „אומתו מול היצרן”.
- ב. יש הבדלים — שלח לנו את השורות השונות (גרסה ותאריך), ואנחנו נעדכן את התבנית.

**ההמלצה:** לבדוק לפני סבב הבדיקה של S2. זה לוקח כמה דקות.

**ברירת המחדל הזמנית:** הטבלה שלמעלה, עם ההערה „התאריכים נקראו ממאמר הידע של NetApp ב-3.12; עדיין לא אושרו בקריאה
חוזרת”. הפיכה: תיקון תאריך הוא שינוי בקובץ התבנית (גרסת תבנית חדשה, עם תצוגה מקדימה כרגיל). אין צורך בשינוי קוד
ובמיגרציה.

## 8. רשימת אירועי ה-EMS שלא נספרים — לא נבדקה מול אשכול אמיתי

**לידיעתך (לא נדרשת החלטה עכשיו):** ברירת המחדל של החלטה 3 כוללת רשימת אירועי EMS שמכפילים חיישנים שכבר יש לנו.
אירועים ברשימה לא מאזעקים, אבל עדיין נרשמים ביומן האירועים. את השמות לקחנו מהזיכרון ומהתיעוד, ועוד לא בדקנו אותם מול
אשכול אמיתי:

`wafl.vol.full`, `monitor.volume.full`, `monitor.volume.nearlyFull`, `monitor.volume.ok`, `raid.disk.failed`,
`disk.outOfService`, `monitor.fan.failed`, `monitor.chassisPower.degraded`, `snapmirror.dst.resyncFailed`

**מה יקרה:** בסבב הבדיקה של S2 מול ה-9.12 שלך תראה אילו אירועים מגיעים בפועל. שם נסמן שמות שלא קיימים, ונוסיף אירועים
שמכפילים חיישן ולא נמצאים ברשימה.

**ברירת המחדל הזמנית:** הרשימה שלמעלה. הפיכה: הרשימה היא פרמטר של כל שיוך, וניתן לערוך אותה בממשק. אפשר לעדכן גם את
ברירת המחדל בגרסת תבנית חדשה.

---

# S3 — שרתי Windows (WinRM)

## מה הבנתי (S3)

S3 פירושו לנטר שרתי Windows **בלי סוכן ובלי לשנות בהם שום דבר**: NetworkMonitor פונה לכל שרת ב-WinRM (HTTPS
‏5986, אימות Kerberos כברירת מחדל) עם משתמש דומיין ייעודי שאינו מנהל, וקורא בלבד, בשאילתות WMI קבועות: מעבד, זיכרון,
כוננים (כולל תחזית „ימים עד מלא”), שירותים (ו„שירותים אוטומטיים שנעצרו”), כרטיסי רשת, זמן פעולה, „ממתין
לאתחול”, ושגיאות מיומני System ו-Application. אין PowerShell, אין פקודות ואין כתיבה, ובדיקה אוטומטית מוודאת שרק
פעולות קריאה נשלחות. ההרשאות שהחשבון צריך (חברות ב-Remote Management Users, ב-Performance Monitor Users
וב-Event Log Readers, והרשאת קריאה ל-WMI) נותנים **אנשי ה-IT שלך** דרך GPO, לפי מדריך שאנחנו כותבים. אנחנו לא
מריצים כלום על השרתים. יש גם ייבוא שרתים מ-Active Directory (קריאה בלבד, עם תצוגה מקדימה לפני שמשהו נוצר), ותבנית
כללית „שירות על Windows” שמאפשרת לבחור שירותים, תהליכים ומונים לכל מוצר. כמו ב-VMware וב-NetApp: אם החשבון יכול
**לשנות** משהו בשרת (למשל הוא חבר ב-Administrators), האיסוף בשרת הזה נחסם עד שמנהל מאשר „אני מקבל את הסיכון”.
גרסאות בתמיכת Microsoft: Windows Server 2016 (עד 12.01.2027), 2019, 2022 ו-2025. גרסאות ישנות יותר עובדות „במאמץ
מיטבי”. הכול מאחורי המתג „שרתים”, שכבוי כברירת מחדל.

## 9. חשבון עם יותר מדי הרשאות — אישור לכל שרת או לכל חשבון?

**השאלה:** ב-VMware וב-NetApp יש מכשיר אחד, ולכן אישור „אני מקבל את הסיכון” ניתן פעם אחת. ב-Windows אותו חשבון
משמש עשרות או מאות שרתים. אם החשבון מנהל, כל השרתים ייחסמו. איך מאשרים?

**האפשרויות:**
- א. **אישור לכל שרת**, עם כפתור „אשר את כולם” שמציג קודם רשימה של השרתים החסומים ומה נמצא בכל אחד. כל שרת נרשם
  ביומן הביקורת בנפרד. שרת חדש שיתווסף בעתיד ייחסם עד שיאושר בעצמו.
- ב. **אישור לחשבון**: אישור אחד שחל על כל השרתים שבהם נמצאו אותן הרשאות עודפות, כולל שרתים שיתווספו בעתיד.
- ג. אישור לכל שרת בלבד, בלי פעולה מרוכזת.

**ההמלצה:** א. היא שומרת על הכלל שלך („לא מקבלים סיכון בלי לראות אותו”), ונוחה גם עם הרבה שרתים.

**ברירת המחדל הזמנית:** א. הפיכה: מעבר ל-ב הוא שינוי קוד קטן (טבלת אישורים לחשבון), בלי לגעת באישורים שכבר ניתנו.

## 10. המדריך להרשאות: סקריפט בדיקה בלבד, או גם סקריפט שנותן את ההרשאות?

**השאלה:** כדי שחשבון שאינו מנהל יוכל לקרוא, איש ה-IT צריך להוסיף אותו לשלוש קבוצות ולתת לו הרשאת קריאה ל-WMI. את
זה עושים ב-GPO. אנחנו כותבים מדריך מפורט עם צילומי מסך, בעברית ובאנגלית. השאלה היא אם לצרף גם סקריפט.

**האפשרויות:**
- א. **סקריפט בדיקה בלבד** (קורא ומדווח מה חסר בשרת, ולא משנה כלום), והמדריך מסביר איך לתת את ההרשאות ידנית ב-GPO.
- ב. גם סקריפט שנותן את ההרשאות. איש ה-IT מריץ אותו בעצמו, לא NetworkMonitor, והסקריפט רק **מוסיף** הרשאות קריאה.
- ג. רק מדריך, בלי שום סקריפט.

**ההמלצה:** א. הכלל שלך הוא שהמערכת לא משנה הגדרות בשרתים, וגם סקריפט שאנחנו מספקים ומשנה הרשאות עלול להיראות
ככזה. GPO הוא הדרך שאנשי IT ממילא עובדים בה.

**ברירת המחדל הזמנית:** א. הפיכה: אפשר להוסיף סקריפט נתינה בגרסה הבאה. זה קובץ נפרד, בלי שינוי במוצר.

## 11. יומני אירועים של Windows — מה מאזעק ומה נרשם?

**השאלה:** ביומני System ו-Application יש הרבה שגיאות „רועשות” שלא מעידות על תקלה (למשל DCOM 10016). מה לעשות עם
שגיאות?

**האפשרויות:**
- רמה: (1) שגיאות ו-Critical נספרות בחיישן „שגיאות ביומן” שמתריע **בצהוב** בלבד; (2) Critical באדום ושגיאה בצהוב;
  (3) רק ספירה, בלי התרעה.
- רישום: (א) כל שגיאה נרשמת גם ביומן האירועים של NetworkMonitor ובלשונית „יומנים” של השרת (עד 100 לכל איסוף; מעבר
  לזה אירוע סיכום אחד עם המספר, ושום דבר לא נזרק בשקט); (ב) רק ספירה.
- רעש: (א) רשימת החרגה התחלתית של מזהי אירועים רועשים, שאפשר לערוך לכל שרת; (ב) בלי רשימה.

**ההמלצה:** רמה (1), רישום (א), רעש (א). התרעה צהובה מראה שיש מה לבדוק בלי להעיר אף אחד בלילה. התרעות אדומות
מגיעות מהחיישנים עצמם (שירות שנעצר, כונן מלא, שרת לא זמין).

**ברירת המחדל הזמנית:** כמו ההמלצה. רשימת ההחרגה ההתחלתית לא אומתה וייבדקה בסבב הבדיקה. הפיכה: הספים, רשימת
ההחרגה וה-„100” הם הגדרות ופרמטרים, בלי שינוי קוד.

## 12. מחשבי Windows 10/11 (לא שרתים) — לכלול?

**השאלה:** התבנית „שרת Windows” עובדת טכנית גם על Windows 10/11. לפי הכלל שלך („כל הגרסאות שבתמיכת היצרן”),
אם מכריזים שהם נתמכים, צריך לכסות ולבדוק את כל גרסאות הלקוח שבתמיכה.

**האפשרויות:**
- א. S3 הוא לשרתים בלבד. אפשר לשייך את התבנית גם למחשב לקוח, אבל הוא יסומן „לא מכוסה — מאמץ מיטבי”.
- ב. לכלול כבר עכשיו את Windows 10/11 כנתמכים, עם בדיקות לכל גרסה.
- ג. לחסום שיוך למחשבי לקוח.

**ההמלצה:** א. אין צורך בזה כרגע, וזה מוסיף הרבה גרסאות לבדוק. אם תרצה בעתיד, זו תבנית נפרדת.

**ברירת המחדל הזמנית:** א. הפיכה: תבנית נפרדת או טווחי גרסאות נוספים בתבנית, בלי שינוי קוד.

## 13. Windows Server 2016 יוצא מתמיכה ב-12.01.2027 (לידיעתך)

**לידיעתך, לא נדרשת החלטה:** לפי ההחלטה שלך (ESU בתשלום לא נחשב), שרת 2016 יעבור ב-13.01.2027 אוטומטית ל„מאמץ
מיטבי”. הוא ימשיך להיות מנוטר כרגיל, ויופיע לידו הסימון „מחוץ לתמיכת היצרן”. 90 יום לפני כן (מאמצע אוקטובר 2026,
כלומר כבר עכשיו) תופיע ההודעה „התמיכה מסתיימת בעוד N ימים”. אם יש אצלך שרתי 2016, תראה אותה מיד.

---

# S4 — אשכול כשל של Windows (Failover Cluster)

## מה הבנתי (S4)

S4 פירושו לנטר אשכול Windows Failover Cluster כ„התקן שירות” אחד, עם כל מה שקורה בו: הצמתים (פעיל / מושבת / בהשהיה),
התפקידים (roles: SQL, שרת קבצים, מכונות וירטואליות) ועל איזה צומת כל אחד רץ, המשאבים (כולל ה-Witness והקוורום), רשתות
האשכול, והדיסקים המשותפים (CSV) עם תחזית „ימים עד מלא”. כשתפקיד עובר לצומת אחר נרשם אירוע „תפקיד X עבר מצומת A לצומת
B”. אירועי האשכול מיומן System של כל צומת מופיעים ביומן האירועים. הקריאה נעשית **דרך הצמתים עצמם**, עם אותו חשבון
קריאה בלבד של S3 (WinRM), ולא דרך שם האשכול: אם צומת אחד לא זמין, צומת אחר ממשיך לאסוף. ההרשאה הנוספת היחידה היא
„גישת קריאה לאשכול” (`Grant-ClusterAccess -ReadOnly`), ואיש ה-IT שלך נותן אותה פעם אחת. אנחנו לא מריצים כלום ולא
משנים כלום באשכול. חשבון שיש לו גישה מלאה לאשכול (שיכול לשנות בו דברים) נחסם עד אישור „אני מקבל את הסיכון”, כמו בשלבים
הקודמים. גרסאות: כמו Windows Server (2016–2025). הכול תחת המתג „שרתים”, כבוי כברירת מחדל.

## 14. צומת חדש שנוסף לאשכול — ליצור התקן אוטומטית?

**השאלה:** בהגדרת האשכול מציגים את הצמתים, ואתה בוחר לקשר כל צומת לשרת קיים או ליצור אותו. מה יקרה כשצומת **חדש**
יצטרף לאשכול בהמשך?

**האפשרויות:**
- א. **אירוע אחד והצעה** בכרטיס האשכול („צומת חדש: X — להוסיף / לקשר”), בלי יצירה אוטומטית.
- ב. יצירה אוטומטית לקבוצה שנבחרה (כמו שהחלטת עבור מארחי ESXi), עם אירוע אחד.

**ההמלצה:** א. שרתי Windows בדרך כלל כבר מנוטרים כשרתים, ויש להם קבוצה ופרטי גישה משלהם. יצירה אוטומטית עלולה ליצור
כפילויות.

**ברירת המחדל הזמנית:** א. הפיכה: מעבר ל-ב הוא שינוי קוד קטן (כמו מנגנון ה-ESXi הקיים), בלי שינוי נתונים.

## 15. אירועי האשכול — מה מאזעק?

**השאלה:** אירועי האשכול (מקור FailoverClustering ביומן System של כל צומת) כוללים גם הודעות שגרתיות. מה יאזעק?

**האפשרויות:**
- א. כמו ביומני Windows (סעיף 11): שגיאות ואזהרות של האשכול נספרות בחיישן שמתריע **בצהוב**, ונרשמות ביומן האירועים
  עם שם הצומת. התרעה אדומה מגיעה רק מחיישני המצב (צומת למטה, תפקיד נכשל, Witness לא זמין).
- ב. רשימת מזהי אירועים „קריטיים” (למשל אובדן קוורום, צומת שהוצא מהאשכול) מתריעה באדום גם מהיומן.

**ההמלצה:** א. אותן בעיות כבר מתריעות באדום דרך חיישני המצב, וכך יש בעיה אחת → התרעה אחת.

**ברירת המחדל הזמנית:** א. הפיכה: הספים ורשימת המזהים הם פרמטרים של השיוך.

## 16. תפקידים (roles) — לכולם חיישן?

**השאלה:** באשכול Hyper-V כל מכונה וירטואלית היא „תפקיד”, ואפשר שיהיו מאות כאלה. חלקן כבויות בכוונה.

**האפשרויות:**
- א. חיישן לכל תפקיד **שאינו מכונה וירטואלית** (SQL, שרת קבצים וכו'). תפקידי VM מופיעים בתצוגה, וחיישן מסכם
  „תפקידי VM שנכשלו” מתריע עליהם. VM כבויה לא נחשבת תקלה.
- ב. חיישן לכל תפקיד, כולל VMs (עד תקרה שאפשר לשנות).
- ג. רק תפקידים שהמנהל בוחר.

**ההמלצה:** א. VMs מנוטרות ממילא כחלק מהווירטואליזציה. מה שחשוב באשכול הוא שהשירותים המרכזיים רצים.

**ברירת המחדל הזמנית:** א. הפיכה: כללי ההוספה ניתנים לשינוי לכל שיוך.

## 17. צומת בהשהיה (Pause / Drain) — כמו „מצב תחזוקה”?

**השאלה:** ב-VMware, כשמארח נכנס למצב תחזוקה, המערכת פותחת חלון תחזוקה והתרעות עליו ועל ה-VMs שלו מושתקות. כשמשהים
צומת באשכול Windows (בדרך כלל לפני עדכונים), להתנהג אותו דבר?

**האפשרויות:**
- א. צומת בהשהיה מסומן **בצהוב** בלבד, בלי חלון תחזוקה.
- ב. צומת בהשהיה פותח חלון תחזוקה לשרת הזה (עם מתג כיבוי), כמו ב-VMware.

**ההמלצה:** ב, עם מתג. זה עקבי עם ההחלטה שלך ב-VMware וחוסך התרעות בזמן עדכונים מתוכננים. זה דורש שינוי קטן בטבלת
חלונות התחזוקה המשותפת, ולכן נתאם אותו קודם עם צוות הרשת.

**ברירת המחדל הזמנית:** א (צהוב, בלי חלון), עד שתחליט. הפיכה: ב נבנה כתוספת נפרדת (משימה S4-08) רק אם תבחר בה.

# S2-15 — קישור אחסון בתצוגות (תוספת)

## 18. עדכון תבנית שרק מוסיף עמודות — להחיל אוטומטית?

**השאלה:** כשיוצאת גרסה חדשה של תבנית, המערכת מחילה אותה אוטומטית רק אם היא „מוסיפה בלבד”. בגרסאות החדשות של תבניות
VMware ‏(v3) ו-NetApp ‏(v2) נוספו עמודות לתצוגות קיימות, ושום דבר לא הוסר ולא השתנה. ובכל זאת בדיקת „מוסיפה בלבד”
מחשיבה כל שינוי בתצוגה או בקבוצה כשינוי, ולכן העדכון לא מוחל לבד: המשתמש צריך לאשר אותו ידנית.

**האפשרויות:**
- א. להשאיר כמו היום: שינוי בתצוגה או בקבוצה דורש אישור של המשתמש, גם כשהוא רק מוסיף.
- ב. להחשיב תצוגה או קבוצה שרק נוספו לה עמודות או שדות כ„מוסיפה בלבד”, כמו שכבר נעשה בשאילתות, ולהחיל אוטומטית.

**ההמלצה:** ב. הוספת עמודה לא משנה שום ערך, סף או התרעה קיימים, וזה עקבי עם הכלל שכבר חל על שאילתות. המשתמש יראה
את העמודות החדשות בלי פעולה נוספת. אם יש חשש, אפשר להוסיף מתג לכיבוי.

**ברירת המחדל הזמנית:** א (אישור ידני). הפיכה: שינוי בבדיקה אחת בתצוגה המקדימה של העדכון, בלי שינוי בנתונים.

---

# S5 — ‏SQL Server

## מה הבנתי (S5)

S5 פירושו לנטר מופעי SQL Server **בלי סוכן ובלי לשנות בהם שום דבר**: NetworkMonitor מתחבר לכל מופע עם חשבון SQL
ייעודי (או חשבון דומיין) שיכול רק לקרוא, ומריץ רק רשימה קבועה של שאילתות `SELECT` שמגיעות עם המוצר. כל שאילתה עוברת
בדיקה אוטומטית שחוסמת כל פקודה שכותבת או משנה. מה רואים:
- מסדי הנתונים: מצב, גודל ותחזית „ימים עד מלא”, ניצול היומן (log) ומה מונע ממנו להתפנות;
- **גיבויים**: מתי היה הגיבוי המלא והגיבוי של היומן האחרונים לכל מסד;
- משימות SQL Agent שנכשלו;
- חסימות וטרנזקציות ארוכות;
- מוני ביצועים בסיסיים;
- **Always On**: מצב הרפליקות והסנכרון.

מופע „רגיל”, מופע בשם (named instance), מופע באשכול (FCI) ו-Always On נתמכים. מצב האשכול עצמו (איזה צומת מחזיק
את המופע) נלקח מתבנית האשכול של S4 ולא נקרא שוב. החשבון צריך רק הרשאות צפייה (`VIEW SERVER STATE` ודומיהן), ואת
אלה ה-DBA שלכם נותן לפי מדריך שנכתוב. כמו בשלבים הקודמים: חשבון שיכול לשנות משהו (למשל `sysadmin`, או `db_owner`
במסד כלשהו) נחסם עד אישור „אני מקבל את הסיכון”. גרסאות בתמיכת Microsoft היום: ‏2017 (עד 12.10.2027), ‏2019, ‏2022
ו-2025. גרסה 2016 יצאה מתמיכה ב-14.07.2026, ולכן היא „מאמץ מיטבי”. הכול תחת המתג „יישומים”, שכבוי כברירת מחדל.

## 19. גיבויים — מתי גיבוי נחשב „ישן מדי”?

**השאלה:** זו התרעה חשובה, וכל ארגון מגבה בקצב אחר. מה תהיה ברירת המחדל לכל מסד?

**האפשרויות:**
- א. גיבוי מלא (או דיפרנציאלי): **צהוב** אחרי 7 ימים, **אדום** אחרי 14. גיבוי יומן, במסדים במצב FULL: צהוב אחרי 4
  שעות, אדום אחרי 24. מסדי מערכת: `master` ו-`msdb` נבדקים, `model` ו-`tempdb` לא.
- ב. מחמיר יותר: גיבוי מלא צהוב אחרי יום ואדום אחרי יומיים; גיבוי יומן צהוב אחרי שעה.
- ג. בלי התרעה כברירת מחדל: רק מציגים את הגיל, והמנהל מגדיר ספים.

**ההמלצה:** א. היא לא מעירה סתם ארגון שמגבה פעם בשבוע, ועדיין תופסת גיבוי שנפסק. כל מסד ניתן לכיול בנפרד.

**ברירת המחדל הזמנית:** א. הפיכה: הספים הם פרמטרים של השיוך וספים של החיישן, בלי שינוי קוד.

## 20. מסדי נתונים — לכולם חיישן? ומה כשמסד נמחק?

**השאלה:** במופע אחד יכולים להיות מאות מסדים. ואם מסד נמחק (DROP), מה יקרה לחיישן שלו?

**האפשרויות לחיישנים:**
- א. חיישן לכל מסד משתמש, ובנוסף ל-`master` ול-`msdb`, עד מגבלה (הגדרה שאפשר להגדיל). מעבר למגבלה המסדים
  מופיעים בטבלה, וחיישנים מסכמים מכסים גם אותם.
- ב. רק מסדים שהמנהל בוחר.

**האפשרויות למסד שנמחק:**
- א. צהוב, עד שמישהו מחליט (כמו ב-NetApp, פריט 2).
- ב. אדום.

**ההמלצה:** א בשתיהן. אותו היגיון כמו ב-NetApp: מחיקה היא בדרך כלל פעולה מכוונת.

**ברירת המחדל הזמנית:** א ו-א. הפיכה: כללי ההוספה, המגבלה ומדיניות ההיעלמות ניתנים לשינוי לכל שיוך.

## 21. משימות SQL Agent שנכשלו — צהוב או אדום?

**השאלה:** משימה שנכשלה יכולה להיות גיבוי לילי (חשוב מאוד) או ניקוי שולי.

**האפשרויות:**
- א. חיישן מסכם אחד לכל מופע, „משימות שהריצה האחרונה שלהן נכשלה”, **בצהוב**. משימות שהמנהל מסמן כ„קריטיות”
  (רשימה בשיוך) מאדימות את החיישן.
- ב. כל כישלון באדום.
- ג. חיישן נפרד לכל משימה.

**ההמלצה:** א. התראה על כל כישלון, וצבע אדום רק למה שחשוב לכם. גיבוי שנכשל נתפס בכל מקרה בפריט 19, לפי גיל הגיבוי.

**ברירת המחדל הזמנית:** א, עם רשימת „קריטיות” ריקה. הפיכה: פרמטר של השיוך.

## 22. ‏Always On — ליצור „התקן” לכל קבוצת זמינות (AG)?

**השאלה:** כל רפליקה מנוטרת בנפרד. אפשר להוסיף התקן אחד לכל AG (עם כתובת ה-listener), שמראה את התמונה המלאה: כל
הרפליקות והמסדים, מורכבת מהנתונים שכבר נאספו, בלי חיבור נוסף.

**האפשרויות:**
- א. המערכת **מציעה** ליצור התקן AG כשהיא מוצאת AG, והמנהל מאשר.
- ב. ליצור אוטומטית.
- ג. לא ליצור, ולהסתפק בתצוגה בכל רפליקה.

**ההמלצה:** א. זה עקבי עם הצמתים באשכול (פריט 14) ועם מארחי ESXi: שום דבר לא נוצר בלי אישור.

**ברירת המחדל הזמנית:** א. הפיכה: מעבר ל-ב הוא שינוי קטן בקוד, בלי שינוי נתונים.

## 23. איזו גרסת SQL Server יש אצלך? (לידיעה ולסבב הבדיקה)

**לידיעתך:** בתכנון רשום שגרסת ה-SQL Server אצלך עדיין לא אושרה („2025 אם קיים”). זה לא משנה את התכנון, רק את מה
שנסמן „נבדק על מערכת אמיתית”. נשמח לדעת לפני סבב הבדיקה: איזו גרסה ומהדורה (Standard / Enterprise / Express), האם
יש מופע בשם, אשכול (FCI) או Always On, והאם השרת על Windows או Linux.

עוד דבר: גרסה 2016 יצאה מתמיכת Microsoft ב-14.07.2026. ‏ESU בתשלום לא נחשב, לפי החלטה 7 שלך. מופעי 2016 ימשיכו
להיות מנוטרים ויסומנו „מחוץ לתמיכת היצרן”.

---

# S6 — ‏Exchange Server

## מה הבנתי (S6)

S6 פירושו לנטר את Exchange המקומי בשני חלקים, ושניהם **רק קוראים**.

**החלק הבסיסי** (נבנה ראשון, בלי פקודות ניהול), תחת המתג „יישומים”:
- כל שרת Exchange נקרא כמו שרת Windows (S3): שירותי Exchange, אורכי התורים בשליחת דואר, מוני השכפול, איזה מסד
  מחובר (mounted) עליו, ושגיאות ביומן;
- בדיקות רשת מבחוץ: ש-SMTP עונה (בלי לשלוח שום מייל), תעודות האבטחה על 443 / 25 / 587, ו-OWA / EWS / autodiscover;
- מ-Active Directory נקראים ה-DAGs, מסדי הנתונים והעותקים המוגדרים שלהם, ובאיזה שרת כל מסד אמור לרוץ;
- הכול מצטרף ל„התקן ארגון Exchange” אחד עם לוח מחוונים. האשכול שמתחת ל-DAG נלקח מתבנית האשכול של S4 ולא נקרא שוב.

**החלק השני**: את מצב הבריאות של עותקי המסדים (Healthy / Failed וכו') אפשר לקבל רק מפקודות הניהול של Exchange.
אישרת את זה ב-D9: רשימה קבועה של שבע פקודות `Get-*`, כבויה כברירת מחדל, ומופעלת במפורש לכל ארגון. המערכת שולחת רק
את הפקודות האלה, אף פעם לא טקסט של סקריפט, עם חשבון שיש לו תפקיד מצומצם רק להן. חשבון שיכול להריץ יותר נחסם עד אישור
„אני מקבל את הסיכון”.

**גרסאות:** בתמיכת Microsoft היום רק Exchange Subscription Edition (SE). ‏2019 ו-2016 יצאו מתמיכה ב-14.10.2025; הן
ימשיכו לעבוד „במאמץ מיטבי”, כי הן עדיין נפוצות.

## 24. תורי שליחת דואר — מתי תור „ארוך מדי”?

**השאלה:** תור שמתארך מעיד בדרך כלל על בעיית שליחה. מאיזה אורך להתריע?

**האפשרויות:**
- א. **צהוב מעל 100 הודעות, אדום מעל 500**, לכל תור. תור ההודעות הפגומות (poison): צהוב מהודעה אחת.
- ב. ספים נמוכים יותר (למשל צהוב מעל 25).
- ג. בלי התרעה כברירת מחדל; רק הצגה.

**ההמלצה:** א. ארגון רגיל לא מגיע ל-100 הודעות בתור, וזה עדיין תופס תקלה אמיתית מהר.

**ברירת המחדל הזמנית:** א, כהגדרות. הפיכה: שינוי בהגדרות או בשיוך.

## 25. תעודות אבטחה — כמה זמן לפני שפג תוקפן להתריע?

**האפשרויות:**
- א. **צהוב 30 יום** לפני שפג התוקף, **אדום 7 ימים** לפני.
- ב. צהוב 60 יום, אדום 14 יום.

**ההמלצה:** ב. החלפת תעודה ב-Exchange דורשת תיאום (גם מול ה-Load Balancer ושירותים חיצוניים), ולכן כדאי זמן הכנה.

**ברירת המחדל הזמנית:** ב, כהגדרות. הפיכה: שינוי בהגדרות.

## 26. מסד שרץ לא על השרת המועדף שלו

**השאלה:** ב-DAG לכל מסד יש שרת מועדף (activation preference 1). אחרי תקלה או עדכון, מסד יכול להישאר על שרת אחר.
זה עובד, אבל לא מאוזן. להתריע?

**האפשרויות:**
- א. **צהוב**, עם שם המסד והשרת שעליו הוא רץ עכשיו.
- ב. רק להציג בטבלה, בלי התרעה.
- ג. אדום.

**ההמלצה:** א. זה דורש פעולה (להחזיר את המסדים), אבל לא באמצע הלילה.

**ברירת המחדל הזמנית:** א, כהגדרה. הפיכה: שינוי בהגדרה.

## 27. שרת Exchange במצב תחזוקה

**השאלה:** לפני עדכון, מכניסים שרת Exchange למצב תחזוקה (מכבים רכיבים ומשהים את הצומת ב-DAG). להשתיק התרעות עליו
כמו במצב תחזוקה של VMware?

**האפשרויות:**
- א. **צהוב בלבד**, בלי חלון תחזוקה. זו אותה ברירת מחדל כמו בצומת אשכול (פריט 17).
- ב. לפתוח חלון תחזוקה לשרת הזה, עם מתג כיבוי.

**ההמלצה:** ב, עם מתג. זה עקבי עם VMware, ונבנה יחד עם ההחלטה בפריט 17, כי זה אותו מנגנון. הערה: את מצב הרכיבים אפשר
לראות רק מפקודות הניהול. בלעדיהן רואים רק את ההשהיה באשכול (S4).

**ברירת המחדל הזמנית:** א, עד שתחליט (יחד עם פריט 17). הפיכה: תוספת נפרדת.

## 28. פקודות הניהול: HTTPS בלבד, או גם HTTP מוצפן ב-Kerberos?

**השאלה:** ה-PowerShell המרוחק של Exchange מוגדר כברירת מחדל ב-HTTP, כשהתוכן מוצפן על ידי Kerberos. ההגנה שלנו
דורשת HTTPS (כמו ב-WinRM).

**האפשרויות:**
- א. **HTTPS בלבד** (ההגנה פעילה). איש ה-IT צריך לוודא שהכתובת `https://<server>/PowerShell` עובדת.
- ב. לאפשר HTTP **רק** עם הצפנת Kerberos, ורק לנקודה הזו, עם מתג שכבוי כברירת מחדל.

**ההמלצה:** א, עם האפשרות של ב כמתג למי שצריך. ‏HTTPS בודק גם את זהות השרת לפי התעודה.

**ברירת המחדל הזמנית:** א. הפיכה: המתג של ב הוא הגדרה.

## 29. התפקיד המצומצם ב-Exchange — סקריפט שיוצר אותו, או רק הוראות?

**השאלה:** כדי שהחשבון יוכל להריץ רק את שבע הפקודות, צריך תפקיד מותאם ב-Exchange (נגזר מ-View-Only Configuration
ומצומצם). בתכנון (D9) כתוב שנספק סקריפט שאיש ה-IT שלך מריץ. בשרתי Windows (פריט 10) הצענו רק סקריפט בדיקה, בלי
סקריפט שמשנה.

**האפשרויות:**
- א. **הוראות צעד-אחר-צעד** + סקריפט **בדיקה** (קריאה בלבד) שמראה מה החשבון יכול להריץ. בלי סקריפט שיוצר.
- ב. גם סקריפט שיוצר את התפקיד וקבוצת התפקידים. איש ה-IT מריץ אותו, לא NetworkMonitor.

**ההמלצה:** ב. יצירת תפקיד מצומצם ב-Exchange היא שרשרת פקודות ארוכה, וקל לטעות בה ידנית. טעות שם פירושה חשבון עם
יותר מדי הרשאות. הסקריפט רק יוצר את התפקיד המצומצם, וגם הוא ייבדק בסקריפט הבדיקה. זה שונה מפריט 10, שם ה-GPO הוא דרך
העבודה הרגילה.

**ברירת המחדל הזמנית:** א (הוראות + בדיקה), עד שתחליט. הפיכה: הוספת סקריפט היא קובץ נפרד, בלי שינוי במוצר.

## What I understood (S7) — English draft; the lead translates for the owner

S7 monitors an on-premises SharePoint farm, **read-only**, with no new account and no new password, under the
existing "Applications" switch (OFF by default):
- each SharePoint server is read like a Windows server (S3): SharePoint and IIS services, IIS application pools and
  sites, request counters, and SharePoint errors in the event log;
- the farm becomes one "SharePoint farm" device with a dashboard. Its web sites (web applications) are checked from
  outside, without signing in: through the load balancer, and also on each server separately, so one broken server
  behind the load balancer is found; their certificates too;
- content database sizes and states come from the SQL Server monitoring of S5. **SharePoint's own databases are never
  read** — Microsoft does not support that;
- which servers belong to the farm is read from each server's own settings and confirmed by an admin;
- no SharePoint management commands (your decision of 2026-12-02).

Versions: Microsoft supports only SharePoint Subscription Edition (SE) today; 2016 and 2019 left support on
2026-07-14 and keep working as "best effort".

## 30. Web sites — when is a site "too slow"?

**Question:** each web site gets a response time and, when SharePoint sends it, SharePoint's own load score (0 = idle,
10 = the server is refusing work because it is overloaded). When should it turn yellow / red?

**Options:**
- a. **Yellow above 2 seconds, red above 10 seconds**; load score yellow from 7, red at 10.
- b. Stricter: yellow above 1 second, red above 5 seconds.
- c. Response time shown only; red only when the site does not answer.

**Recommendation:** a. A SharePoint page that takes more than 2 seconds is noticed by users; 10 seconds is a real
outage. Each site can have its own values.

**Provisional default:** a, as settings (per-site override in the site list). A setting is crossed when a value is
**above** it, so the load-score settings are 6 (7–10 yellow) and 9 (10 red); the response-time settings are 2000 / 10 000
ms. Reversible: a settings change.

## 31. Check each site on every SharePoint server too (not only through the load balancer)?

**Question:** through the load balancer a site can look fine while one of the servers behind it is broken (users then
fail some of the time). Checking every site on every server finds that, at the cost of more requests (sites ×
servers, every 2 minutes, capped by a setting).

**Options:**
- a. **Yes, for every site by default** (can be switched off per site).
- b. Only through the load balancer by default; per server only when switched on.

**Recommendation:** a. This is the most common "half-broken farm" problem, and the requests are small and anonymous.

**Provisional default:** a. Reversible: one switch per site; the cap is a setting.

## 32. Site certificates — how early to warn?

**Options:**
- a. **Yellow 60 days, red 14 days** before expiry (as decided for Exchange, item 25).
- b. Yellow 30 days, red 7 days.

**Recommendation:** a, the same as Exchange, so one rule applies to all certificates.

**Provisional default:** a, as settings. Reversible: a settings change.

## 33. Which databases are "content databases"?

**Question:** the farm's SQL Server holds content databases (the sites' data) next to SharePoint's other databases
and possibly other systems' databases. Without reading SharePoint's databases we recognise content databases by name.

**Options:**
- a. **By a name rule, default "name contains `content`"**, editable per farm (SharePoint's default names are
  `WSS_Content_…`; many companies use their own names).
- b. The admin ticks the content databases by hand; new ones are not picked up automatically.

**Recommendation:** a, and the bind screen shows which databases the rule picked before saving.

**Note (QA, 2026-12-04):** on a SQL Server shared with other systems, "contains `content`" can also pick an unrelated
database (e.g. `ContentArchive` of another application). The bind screen's live count shows this; an admin can then
anchor the rule (e.g. names starting with `WSS_Content` or `SP_Content`).

**Provisional default:** a. Reversible: a per-farm field.

## 34. Content databases that grow large

**Question:** Microsoft's general guidance (to be confirmed) is to keep a content database under about 200 GB for
normal use. The SQL Server monitoring already alerts on databases that are not online, on backups and on running out
of disk. Should the farm also mark *large* content databases?

**Options:**
- a. **Marked yellow above 200 GB in the farm's table only**, no alert.
- b. An alert (yellow) above 200 GB.
- c. Nothing.

**Recommendation:** a. Size alone is a planning matter, not an incident.

**Provisional default:** a; the size is a setting (red marking off by default). Reversible: settings; an alert is a
later addition.

## 35. A new server joins the farm

**Question:** when a server that NetworkMonitor already monitors reports that it belongs to this farm, should it be
added to the farm automatically?

**Options:**
- a. **Offered** on the farm card ("add / link"), with one event — as decided for cluster nodes (item 14).
- b. Added automatically, with one event.

**Recommendation:** a, consistent with items 14 and the Exchange organisation.

**Provisional default:** a, as a setting. Reversible: a settings change.

## 36. IIS application pools that are stopped

**Question:** a stopped application pool means its sites are down on that server. Some pools are stopped on purpose
(SharePoint itself leaves one, "SharePoint Web Services Root", stopped — to be confirmed at your test).

**Options:**
- a. **Red** for a stopped pool, except pools on an "ignore" list (default: "SharePoint Web Services Root").
- b. Yellow.

**Recommendation:** a. A stopped pool is an outage on that server; the ignore list prevents false alarms.

**Provisional default:** a; the status and the ignore list are settings. Reversible: a settings change.

## 37. Subscription Edition updates — each update is supported for one year

**Question:** Microsoft supports each SE update for one year from its release; a farm on an older update may be asked
to update before Microsoft support helps (verified on Microsoft's servicing-policy page). Should NetworkMonitor warn?

**Options:**
- a. **Shown only**: "update of <month>; older than 12 months" on the farm card.
- b. A yellow warning when the farm's update is older than 12 months.
- c. Treat such a farm as "best effort" (as an unsupported version).

**Recommendation:** a now, b later if you want it. Many organisations update quarterly; a constant yellow would be
noise.

**Provisional default:** a. Reversible: a warning is a later addition, no data change.

## 38. Servers of one farm on different update levels

**Question:** all servers of a farm should run the same update; a mix usually means an update was not finished on one
server.

**Options:**
- a. **Shown on the farm card** ("2 servers on a different update").
- b. A yellow warning.

**Recommendation:** a now; during an update a mix is normal for a few hours.

**Provisional default:** a. Reversible: a warning is a later addition.

## 39. SharePoint 2016 and 2019 left support on 2026-07-14 (for your information)

Microsoft's lifecycle pages: SharePoint Server 2016 and 2019 extended support ended on 2026-07-14. They keep working
in NetworkMonitor as "best effort", with their own query variants (not tested on real equipment). Microsoft's update
list still shows 2016 / 2019 updates in July and August 2026; the reason is not stated there, and per your decision 7
(S1) paid extended updates do not count as support.

**Recommendation:** nothing to decide unless you want 2016 / 2019 dropped.

**Provisional default:** best effort, full variants. Reversible: template content.

## 40. SQL Server's rights check also enters SharePoint's databases

**Question:** the SQL Server rights check (S5, your decision on excess rights) asks, in every online database of the
instance, which rights the monitoring account has there. It reads no table and no data; it asks SQL Server about the
account's own permissions. On an instance that holds SharePoint, this means a short `USE` of SharePoint's databases
(configuration, content, service applications). Microsoft does not support reading or changing SharePoint's databases
directly; asking about one's own permissions inside them is not a read of SharePoint's data, but it does enter them.

**Options:**
- a. **Keep checking every database** (today's behaviour); excess rights in any database are found.
- b. **Skip databases by a name rule** (a setting, empty by default): the rights check does not enter the databases the
  rule names (for example SharePoint's). Excess rights inside those databases are then not found.
- c. Skip SharePoint's databases automatically when a SharePoint farm uses this instance.

**Recommendation:** a, plus option b's setting so an admin who wants SharePoint's databases left untouched can do so.
Both keep the system read-only.

**Provisional default:** a (unchanged), and the b setting is added with an empty rule. Reversible: a setting.

## What I understood (S8) — English draft; the lead translates for the owner

S8 is the custom script sensor in the form you approved (D11): script files that an OS administrator places in a
directory the application cannot write, run locally under a separate runner identity, OFF by default, admin only,
audited, with the Nagios-plugin contract; a changed file stops until re-approved; a "custom script" badge everywhere.
Not in S8: scripts pasted in the web UI, scripts run on targets. A script is code, so this is the one place where
"the system never changes monitored systems" cannot be guaranteed by the product; it is said so on screen and in the
guide. Plan: `docs/dev/infra-s8-plan.md`; test round draft: `docs/dev/infra-s8-stop.md`.

## 41. How the script runner ships

**Options:** a. installed but off (Docker compose profile / disabled Linux unit / disabled Windows service); b. always
running and idle; c. not shipped (a separate download).

**Recommendation:** a, and the runner card in the UI shows the exact start command for the platform.

**Provisional default:** a. Reversible: deployment defaults.

## 42. Turning on scripts requires the audit feature ON

Every approval, edit and run of a script is audited; with `audit` OFF nothing would be recorded.

**Recommendation:** yes, scripts can only be turned on while `audit` is ON.

**Provisional default:** yes. Reversible: a code constant.

## 43. Off switches for the two script protections

Your rule says protections can be turned off; your decision D11 says a changed script file stops until re-approved, and
the runner must not be able to read the application's data. The two collide here.

**Options:** a. no off switch for these two; b. off switches (default ON) like other protections.

**Recommendation:** a — they are what makes D11 safe.

**Provisional default:** a (no switch). Reversible: a switch can be added later as a setting.

## 44. Where a script's passwords and keys come from

**Options:** a. typed on the sensor (stored encrypted); b. existing connection profiles that an admin grants to
scripts on the Custom scripts page; c. a new profile kind just for scripts. In every case they reach the script through
its environment or standard input, never the command line, and are masked in its output.

**Recommendation:** a and b.

**Provisional default:** a and b, with no profile granted until an admin grants one. Reversible.

## 45. PowerShell scripts (.ps1) on a Windows installation

D11 says scripts do not run Windows cmdlets. A `.ps1` file the OS administrator places there is a script like any other.

**Options:** a. not run; b. run under the low-privilege runner account. (`.bat` / `.cmd` are never run, for technical
reasons — not a choice.)

**Recommendation:** your call; b is technically safe within the runner's rights.

**Provisional default:** a (a setting, OFF). Reversible: the setting.

## 46. What the Docker runner can run

**Options:** a. what the application image has (sh, bash, python3); b. also install the standard Nagios plugins
package; c. the admin builds their own image from ours (documented).

**Recommendation:** a plus the documented c.

**Provisional default:** a. Reversible: image content.

## 47. The Docker runner's network

**Options:** a. the application's network; b. no network; c. a network the operator names. Raw ICMP is not granted
in any case.

**Recommendation:** a, with c documented.

**Provisional default:** a. Reversible: compose file.

## 48. A script that times out, crashes, exits with an unknown code or prints nothing usable

**Options:** a. the sensor shows `unknown`; b. it shows `down`.

**Recommendation:** a, with a per-sensor option to treat it as `down`.

**Provisional default:** that. Reversible: a setting.

## 49. Who sees a script's output

**Recommendation:** everyone who can see the sensor sees its one-line message; the full (masked) output of the last run
is for admins only; error output goes only to the debug log.

**Provisional default:** that. Reversible.

## 50. "[custom script]" in alert texts

The badge in the UI, reports and exports is required by D11. The question is whether alert messages (email, etc.) also
carry a "[custom script]" marker.

**Recommendation:** yes.

**Provisional default:** yes, as a setting. Reversible.

## 51. Showing a script's content in the approve dialog

**Recommendation:** no — only its hash, size and first line (the interpreter), so a password written inside a script
is not shown on screen.

**Provisional default:** not shown, with a setting to allow it. Reversible.

## 52. Approval by one admin or two

**Recommendation:** one admin, audited.

**Provisional default:** one; a "two admins" setting, OFF. Reversible.

## 53. Subfolders and links in the scripts directory

**Recommendation:** subfolders up to 4 levels deep; symbolic links refused by default (a protection you can turn off;
when on, the link's target is what is hashed and approved).

**Provisional default:** that. Reversible: settings.

## 54. Example scripts

**Recommendation:** two vendor-neutral examples in the guide only, never placed in the scripts directory by the
installer.

**Provisional default:** that. Reversible.

## 55. Your production stack (`deploy/production`)

**Recommendation:** add the runner there only after you have run the S8 test round.

**Provisional default:** not added. Reversible.

## 56. A script can reach any host the runner's network allows (for your information, with one choice)

NetworkMonitor's outbound-address protection checks the addresses the product itself contacts. A script is code the
OS administrator wrote: it can contact any host the runner's network allows, and the product cannot check that. The UI
and the guide say so; nowhere is egress protection claimed for scripts.

**Options (Docker):** a. the runner sidecar gets its own network, by default the same reach as the application, and
the guide shows how to narrow it; b. the runner gets no network by default (scripts that check other hosts then fail
until the admin opens it).

**Recommendation:** a.

**Provisional default:** a. Reversible: the compose file.

## 57. Windows checks that cannot run in the automatic tests

**Question:** your rule is that every supported platform is fully tested. The script runner's Windows parts are tested
automatically on GitHub's hosted Windows machine (`windows-latest`):
- stopping a script and everything it started;
- the memory / CPU / process limits;
- the low-privilege service account;
- the protected connection between NetworkMonitor and the runner.

A hosted machine cannot show:
- older Windows Server versions that Microsoft still supports (2016, 2019);
- the full installer with PostgreSQL on a real server;
- your domain's policies, for example "Log on as a service" rights or antivirus that blocks scripts.

**Options:**
- a. Your test round on your Windows server covers these (S8 stop steps 1–3 and 7–10), and the guide says which
  Windows versions were tested automatically.
- b. A permanent Windows test server of your own, connected to the automatic tests (a self-hosted runner). This needs
  a machine and its upkeep.
- c. The script runner is supported only on the Windows versions the automatic tests cover; older versions are
  refused. This would go against your rule of supporting every version the vendor supports, so it is listed only for
  completeness.

**Recommendation:** a, and a visible warning (not a refusal) on Windows versions the automatic tests do not cover.

**Provisional default:** a, with the warning. Reversible: test setup and a display rule; no data changes.

## 58. The SQL Server login's Agent role can also create jobs

**Question:** to read SQL Agent job history, the read-only login gets the standard msdb role `SQLAgentReaderRole`
(architecture § IT.10, the S5 contract). Microsoft's `SQLAgentReaderRole` includes `SQLAgentUserRole`, so this login can
also **create and run its own Agent jobs**. Such jobs run only with the login's own (read-only) rights; they cannot gain
more. NetworkMonitor never creates jobs. Today the product's "login privileges" report does not mention this.

**Options:**
- a. Keep the role, and say so only in the setup guide (done: `docs/setup/sqlserver-read-access.*`).
- b. Keep the role, and also show it in the "login privileges" report as an information line (not a warning, not a
  block): "this role also lets the login create its own Agent jobs; they run with its own rights".
- c. Replace the role with object grants on `msdb.dbo.sysjobs` / `dbo.sysjobhistory` only. Whether the jobs query works
  with only those grants on every supported SQL Server version is **not verified**; if a version needs more, the jobs
  view would show "no access" there.

**Recommendation:** b. It keeps the supported, documented way of reading job history, and makes the extra ability
visible where you check the login, without blocking anything.

**Provisional default:** b. Reversible: one information line in the report; no data and no grants change.

**Decided by the owner: ב** (b), 2026-12-06. The role stays in the read-access setup; the information line
(`agent_own_jobs`) is shown in the login's privilege report and in the SQL Server connection test, and the setup guide
(`docs/setup/sqlserver-read-access.*`) says the same.

**Reopened, 2026-12-08 (new fact from the owner's server):** the role does **not** let the jobs query run — it reads
`msdb.dbo.sysjobs` / `dbo.sysjobhistory`, and the role grants no SELECT on those base tables (error 229). The read set
therefore now holds `GRANT SELECT` on both tables (commit "SQL Server read access grants SELECT on msdb sysjobs /
sysjobhistory"). With those grants, **no shipped statement needs `SQLAgentReaderRole`** (every msdb reference is in
`mssql_instance.yaml`: `databases` → `backupset`, `jobs` → `sysjobs` + `sysjobhistory`; the rights check's
`IS_ROLEMEMBER` only needs the msdb user). The role's only effect left is the ability §58 is about: creating its own jobs.

**New question:** drop the role from the read set?
- a. Keep it (today): works, and the login can still create its own jobs (shown by `agent_own_jobs`).
- b. Drop it: the hint, both setup guides and the check script stop asking for it; a login that has it keeps working
  and keeps the information line (never "excess"). Needs one check on a real server that the two GRANTs alone run the
  jobs query on 2016–2025 (the stub cannot prove it).

**Recommendation:** b — least privilege; the role adds nothing the product uses.
**Provisional default:** a (unchanged) until you decide. Reversible either way: text and the check script only; no
data, no migration, nothing on the monitored server changes by itself.

## 59. Channels a template drops stay on upgraded bindings (decided; mechanism planned for 1.9.1)

**Question:** when a template version drops a channel, `POST /api/bindings/{id}/upgrade` only adds channels and updates
the bounds of kept ones; it never deletes. After `windows_failover_cluster` v1 → v2 (owner's DAG preview, § 7) the
channels `dynamic_quorum`, `witness_weight` and `functional_level` stay on an upgraded v1 binding with no value
(status unknown; the sensor's status ignores them).

**Options:** a. document it (delete and re-bind to drop them); b. channel removal in the upgrade (`channels_removed` in
`UpgradePreview`, deletion in `apply_upgrade`, listed in the upgrade dialog; about half a day; first check history keyed
by channel and alert rules naming a channel); c. a "retired" channel flag (a migration); d. delete and re-bind.

**Decided (network lead for the owner, 2026-12-07): a for 1.9, b in 1.9.1** as the general mechanism, since other
templates will drop channels too. No production installation has a v1 cluster binding (infra arrives in 1.9). Backlog:
**1.9.1 — channel removal on template upgrade (option b)**. 1.9 upgrade notes: `docs/upgrade-notes-1.9-infra.md`.

## 60. Backlog 1.9.1 — "Logged-on users" on windows_server and linux_server (owner request, 2026-12-08)

Not for 1.9. Recorded so it is planned, not started.

- **Optional**, a bind-form parameter (checkbox), **off by default** (a new feature behind an off toggle).
- One sensor **"Logged-on users"** with channels `active_sessions` and `disconnected_sessions`; thresholds are the
  user's (none by default).
- A **"Sessions"** view: user, type (console / RDP / SSH / TTY), source, logon time, idle, state. Usernames are
  **never shown on kiosks** (wall screens).
- **Read-only.** Windows: verify what a non-admin read-only account can see (`Win32_LogonSession` /
  `Win32_LoggedOnUser` versus the session enumeration) and document any extra right in `docs/setup/windows-read-access.*`.
  Linux: `who` / `loginctl` over SSH (read-only commands).
- **Out of scope for now:** alerting on a specific user logging on (security / audit).

## 61. Backlog 1.9.1 — right-click context menus on dashboards (owner decision, 2026-12-08)

Not for 1.9 (a known issue in the 1.9.0 notes). The project rule is "right-click everywhere"; dashboards (D1) missed it.

- **(a) The dashboards list:** open, open in a new tab, edit, duplicate, rename, add to a kiosk rotation, delete.
- **(b) Items inside a dashboard** (device / sensor / problem widgets): the same menu that item has elsewhere (reuse
  `treemenu` / `ContextMenu`).
- **Never on kiosk pages** (wall screens).

## 62. Backlog 1.9.1 — a "Sync now" button (network lead, 2026-12-08)

Not for 1.9. `POST /api/bindings/{id}/sync` (fresh collection, never spread; api.md, IT-X27) has no caller in the
UI. Add a "Sync now" action in the binding's menu and on its sets card (admin), with the usual success / error toast.
An applied template upgrade already syncs the binding's sets at the next collection (`after_upgrade`, 1.9).

## 63. Backlog 1.9.1 — a "Shared account" credential (owner request, 2026-12-08; design recorded)

Not for 1.9. The owner uses the same domain read-only user for WinRM, the Exchange directory (LDAP) credential and
the Exchange PowerShell (cmdlets) credential, and types the same username and password in three places.

**Design (proposed):**
- **A new credential object, "Shared account":** a name, a username and a secret, stored once and encrypted like the
  other secrets; the secret is **never returned by the API** (write-only, as every credential today).
- **Referenced, not copied:** WinRM, SQL Server (Kerberos), directory (LDAP, Exchange) and Exchange PowerShell
  connection profiles — and the per-device / per-group credential overrides — may point at a shared account instead
  of holding their own username / secret. Everything protocol-specific stays on the profile (port, TLS, certificate
  pinning, authentication method, SPN / realm).
- **Rotation in one place:** changing the shared account's password applies to every referrer at the next connection;
  one audit entry (`shared_account.update`, never the secret) plus the list of affected profiles.
- **Delete refused while referenced:** `409` listing every referrer (profile / override and where it is used).
- **Additive:** existing profiles keep their own credentials; nothing is migrated or rewritten. A new table and a
  nullable reference column on the profile / override rows (a schema migration in 1.9.1 is acceptable).
- **Rights:** the S6 design intends a **dedicated RBAC View-Only** user for the Exchange cmdlets. Sharing must be
  allowed but **not the default**; when one account is shared, the UI shows which rights it then needs — the union of
  each use (WinRM read-only groups and WMI / SCM rights, LDAP read, Exchange View-Only Organization Management, SQL
  read-only login) — and the privilege checks of each source keep running against it, so excess rights still show.
- **Tests (when built):** reference / dereference per protocol, rotation reaching every referrer, delete refused with
  the referrer list, no secret in any API response / log / event / export, and existing profiles unchanged.

## 64. Backlog 1.9.1 — a fixed SPN shown in the login failure, and warned about on a shared profile (owner finding, 2026-12-08)

Not for 1.9; no RC change. **What happened:** WinRM to `sql22-spsen1` failed at the login step with "HTTP 401:
authentication failed" (141 ms). The connection profile carried a fixed SPN override, the Exchange server's; the
Kerberos ticket was requested for that other host, so the server refused it. Removing the override fixed it.

**Planned (diagnostics and validation, no toggle: neither is a new feature or a secret):**
- **(1) The SPN in the login step.** When an SPN override is in effect, the WinRM and SQL Server login step — its
  result in the check / test and the failure text of the collection state — names the SPN the ticket was requested
  for, e.g. "401 — ticket requested for HTTP/&lt;other-host&gt; (SPN override)". Same for a derived SPN when Kerberos
  fails, so the cause is visible without a packet capture. Hebrew and English texts.
- **(2) A warning in the profile editor.** A fixed SPN names exactly one host: when it is set on a connection profile
  that more than one device inherits (directly or through a group), the editor warns and lists those devices; the
  save is allowed (a warning, not a block). The same warning on the device's connection view when it inherits such a
  profile and its host differs from the SPN's host.
- **Tests (when built):** the SPN in the step result and the failure text (override and derived), the warning with
  one / several inheriting devices, and no secret in any of them.

## 65. Backlog 1.9.1 — an explanation next to every setting (owner request, 2026-12-08; infra screens)

Not for 1.9.0 unless the owner names specific screens. The owner asked that every setting a user has to configure
carry a short explanation of what it is. Infra screens are this line's; the network / ops screens are the ops
lead's (the same request, `docs/backlog-1.9.1.md` on `ops`).

**Spec (proposed):**
- **One component, product-wide (owner decision, 2026-12-08):** every setting gets an (i) button next to its label
  that shows the explanation in a popover; **no hint line under the field**. The popover opens on click / tap and on
  Enter / Space, closes on Esc and on an outside click; the field is linked to it by `aria-describedby`; its placement
  is RTL-aware; it works at 390 px. The same component on the ops screens (shared with the ops lead).
  Contract (agreed with the release coordinator): `frontend/src/components/HelpTip.tsx`,
  `<HelpTip helpKey="help.<area>.<field>" fieldId="<input id>" />`; keys in the he / en catalogs; a vitest helper
  `expectEveryFieldHasHelp(container)` for the coverage; built first on infra in 1.9.1, its SHA then given to the ops
  lead, who consumes it without a fork.
  The ops lead's additions (agreed, release coordinator):
  1. The (i) button: `aria-label` "Help: <field label>" (he / en), `aria-expanded`, `aria-controls` → the popover;
     focus stays on the button, and Esc returns it there.
  2. `role="tooltip"` for text, `role="dialog"` when the text holds links; screen readers reach it through
     `aria-describedby`, never only on hover.
  3. Texts take `{{default}}` / `{{min}}` / `{{max}}` from the source the form itself uses (ops `SETTINGS_RANGES`,
     the infra settings registry, a template parameter's definition) — no number written in a catalog; a test
     resolves every placeholder.
  4. The coverage helper has an explicit, named opt-out list (search boxes, table filters), a reason per entry;
     any other field without help fails.
  5. A test: no help text ever interpolates a field's value — catalog and metadata only, never a secret.
- **Content (he + en, 1–2 sentences):** what it is; the default; its effect and when to change it; where relevant the
  unit and the allowed range (taken from the setting's own definition, never a second copy that can drift); whether
  it is read-only, or write-only (a secret: "stored encrypted, never shown again").
- **Never a secret:** no secret value and no example that contains one (no sample passwords, tokens or community
  strings).
- **Coverage test (CI):** every field of the covered forms has a help key; he / en both present (the i18n parity test
  extended); a missing key fails CI. Settings from the backend registry: every key has its help text, checked by a
  backend test as well.
- **Infra order (today's friction first):**
  1. Connection profiles / credentials: Kerberos realm, KDC, SPN override — saying that an SPN names **one** host
     (with §64's warning on a shared profile), authentication method, TLS / certificate pinning, ports.
  2. The WinRM / SQL Server / ONTAP / vSphere / Exchange test settings (timeouts, the read-only check).
  3. Template bind dialogs: every set parameter (e.g. `include_internal_roles`, `include_volumes_without_letter`,
     `infra_winrm_perf_timeout_s`) — the help text from the template's parameter description, so a template
     carries its own help.
  4. The instance-set sync interval; the privilege protection and re-check settings; the infra feature toggles.
  5. The kiosk's allowed addresses (if on an infra screen; otherwise ops).
  6. Everything else on infra screens.
- **Tests (when built):** the coverage test above; a template parameter without a description fails the template
  lint; the popover in he (390 px) and en (1280 px): opened by click and by
  Enter / Space, closed by Esc and an outside click, `aria-describedby` present, placed inside the viewport.

## 66. Exchange HTTPS probes against the service name (owner finding in production, 2026-12-09) — in the 1.9.1 hotfix

**Decided (owner, 2026-12-09): in the 1.9.1 hotfix.** Implemented as `exchange_endpoints` v3 with points 1–3 and 5–7
below. Point 4 was done without touching other templates: "Answered" is `count_where alive ne 0` (a missing field
matches `ne`), so a plain row counts exactly as v2's `count` and no other `http_get` row changes.

**Finding.** `generic/exchange_endpoints` probes OWA, EWS, Autodiscover (`http_get`) and the 443 certificate
(`tls_cert`) by the **device's own name** (the server FQDN, e.g. `mni-exse01.mnidom.net`). On the owner's Exchange,
as usual behind a load balancer, the 443 certificate is issued to the **service namespace** (`CN = mail`, SAN
`mail.*` / `autodiscover.*`), not to each server's name. With the chain trusted, every HTTPS query fails with
"Hostname mismatch, certificate is not valid for 'mni-exse01.mnidom.net'". So on a normal deployment the HTTPS part of
the template cannot go green unless verification is turned off — and turning verification off is never the advice.
`tls_443` itself is not failed (a name failure is shown as `name_ok = 0`), but OWA / EWS / Autodiscover are.

**What exists.** `http_get` and `tls_cert` already take `vhost` (IT.12.2, S7: SNI, the certificate name check and the
Host header; the connection still goes only to the device's own checked address; never a credential). The SharePoint
farm template uses it per web application (`vhost: {item: host}`), so **SharePoint does not have this problem**:
every web application is probed and checked under its own published name.

**Proposal (recommendation; template v3 + a small engine rule):**
1. A new optional template parameter `service_name` (a host name; **empty by default**: exactly today's behaviour).
   Help text: "The name the HTTPS certificate is issued to (the Exchange namespace, e.g. mail.example.com). Empty =
   the server's own name."
2. `owa`, `ews`, `autodiscover` and `tls_443` get `vhost: {param: service_name}`.
3. Engine rule (http_get and probe `tls_cert`): a `vhost` that comes from a parameter **bound empty** is dropped at
   substitution, so the request is byte-for-byte today's. A non-empty value is checked as today (`check_vhost`: a host
   name, never an IP, a port or a path).
4. The OWA / EWS / Autodiscover channel `ok` must work for both request shapes. With a `vhost` every answer is a row
   (`alive`, `status_code`, `tls_ok`, `tls_error`) — a certificate failure included — so today's `compute: count`
   would read "answered" even on a failure. The channel becomes `alive` (1 = the answer was in `expect_status`
   over a verified connection), and a plain (no-vhost) `http_get` row gains the same `alive = 1` field, additive for
   every other template. The certificate failure is then shown on the sensor (`tls_error`) instead of failing the
   query.
5. Upgrade: template v2 → v3 keeps every binding's values; `service_name` starts empty, so nothing changes until the
   admin fills it in (protections stay as they are: verification always on).
6. Tests: the HTTP target simulator with a certificate for `mail.example.test` only — empty `service_name` → today's
   rows (mismatch error), set → green over a verified connection, SNI / Host equal to the name, still connecting to
   the device's address, no credential sent; the engine rule (empty param → no `vhost` key); upgrade v2 → v3.
7. Docs: `docs/setup/exchange-read-access` en / he — "If the HTTPS certificate is issued to the namespace (mail.…),
   not to each server, set **Service name** on the Exchange endpoints binding."

**Workaround that works today (verification stays on; not yet tried on a real Exchange):** add a second device whose
host is the namespace name (e.g. `mail.mnidom.net`, infra kind *server*) and bind *Exchange endpoints* to it instead of
(or as well as) the server device. The probes then connect to that name and the certificate matches. Trade-off: they
go through whatever the name resolves to (the load balancer), so they test the published service rather than each
server, and SMTP 25 / 587 are probed on that name too. The `exchange_server` binding (WinRM, Kerberos by the server
FQDN) stays on the server device.

**Owner decision needed:** none for the direction (it is an improvement of existing behaviour, default unchanged);
the coordinator schedules it in 1.9.2.
