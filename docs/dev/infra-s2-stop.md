# [infra-S2] Real-environment stop — NetApp ONTAP (task S2-Q3), with S2-15 `backed_by`

Draft by the architect, 2026-12-04, in the structure of `infra-s3-stop.md`. It is written against the S2 build as
tested on the ONTAP REST mock (`tests/sim/ontap`, synthetic fixtures 9.8 / 9.12.1 / 9.19.1) and, for S2-15, on vcsim
(whose only datastore is a local one: real NFS / VMFS values were **never** seen).

Basis:
- infra-monitoring.md § 11, the NetApp row: ONTAP 9.12, the `readonly` role over REST, aggregates / volumes /
  SnapMirror / EMS;
- architecture § IT.7, including the open technical questions IT.7.13-1…7 and § IT.7.12a (`backed_by`);
- the plan `docs/dev/infra-s2-plan.md` (S2-Q3);
- the S2-15 open items of f8c9dd7;
- owner items 1–8 of `docs/dev/infra-pending-owner.md`, whose **provisional defaults** this round shows in action.
  Each step names the item it shows.

The results go into infra-monitoring.md § 12 (the verification register) and into the template / contract marks:
`verified: true` only for ONTAP 9.12, and only for what passed.

Part A is the owner's script and result form, in Hebrew. Part B is the same steps in English for the team, with what
each step proves and where QA records it. The step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere**: not into this form, a chat, an e-mail, a ticket, a screenshot or a command
  line.
  - The ONTAP account's password is typed **only** into ONTAP's own prompt when the owner's administrator creates the
    account, and into NetworkMonitor's credential form (stored sealed, never shown again).
  - If a step seems to need a password anywhere else, stop and ask the team.
- NetworkMonitor never changes anything on the cluster (owner rule 3). It sends **only HTTP GET** requests to
  ONTAP's REST API (`/api/...`).
- Everything that changes something is done **by the owner's administrator, by hand**, and undone at the end
  (step 19). That covers creating the account and its role, the optional test volume, and the optional admin account
  of step 14.
- A step that is not safe in the owner's environment is skipped and marked "not done" with the reason. That is a
  valid result: it stays an open item, not a failure.
- Screenshots: only of NetworkMonitor, System Manager and the vSphere Client; crop out anything confidential.
  Names may be replaced by "cluster-1", "vol-1" and so on in the form.
- The capture file of step 17 is made safe by default (names, addresses and serials are replaced). It is handed to
  the team only after the owner has looked at it.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor שקיבלתם מהצוות לבדיקה, על **בסיס נתונים לבדיקה בלבד** (לא על המערכת הפעילה; ראו
  docs/dev/infra-team.md, „Migrations”).
- מנהל של אשכול ה-NetApp (אתם או מי שתמנו) לצעדים שמסומנים „אצל המנהל”: יצירת משתמש, ובצעדים האופציונליים גם
  volume לבדיקה וחשבון עם הרשאות מנהל.
- השם המלא (FQDN) של **כתובת ניהול האשכול** (cluster management LIF), למשל `cluster1.corp.example`.
- לצעד 16 (קישור ל-VMware, אופציונלי): ה-vCenter מסבב הבדיקה של S1 כבר מחובר ל-NetworkMonitor הזה, וקיים בו
  לפחות datastore אחד מסוג NFS או VMFS שיושב על האשכול הזה.
- לבחור מראש:
  - (אופציונלי) **SVM לבדיקה**, שמותר ליצור בו volume קטן ולמחוק אותו (צעד 13);
  - (אופציונלי) אם מותר ליצור לכמה דקות חשבון עם תפקיד `admin` (צעד 14).
- בערך שעתיים, בלי הצעדים האופציונליים. בלי צעד 12, שמחכה כמה ימים.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. חשבון קריאה בלבד באשכול (אצל המנהל)
1. ב-ONTAP, בשורת הפקודה של האשכול:
   `security login create -user-or-group-name netmon-ro -application http -authentication-method password -role readonly`
   ONTAP מבקש את הסיסמה בעצמו. מקלידים אותה שם, ואחר כך **רק** בטופס של NetworkMonitor.
   אפשר גם ב-System Manager: Cluster ‹ Settings ‹ Users and Roles ‹ Add, עם התפקיד `readonly` והיישום HTTP.
2. **לא** לתת לחשבון את התפקיד `admin` או תפקיד מותאם עם הרשאות כתיבה.
3. לידיעה (פריט 5 ברשימת ההחלטות): התפקיד המובנה `readonly` קורא גם את הגדרות האבטחה של האשכול, אבל לא יכול
   לשנות דבר. ברירת המחדל שלנו: לא חוסמים אותו, ומציגים שורת מידע.

### 2. הפעלת התכונה ב-NetworkMonitor
הגדרות ‹ תכונות ‹ „תשתיות ולוחות מחוונים” ‹ **אחסון** ‹ להפעיל. סוג פרופיל החיבור „API אחסון” מופיע.

### 3. פרטי התחברות ובדיקת חיבור
1. הגדרות ‹ פרופילי חיבור ‹ הוספת פרופיל ‹ סוג **API אחסון**: שם המשתמש `netmon-ro`, והסיסמה (מקלידים **רק
   כאן**). פורט: ריק (443).
2. אם האישור של האשכול חתום על ידי רשות אישורים פנימית (CA): להדביק את אישור ה-CA (קובץ PEM ציבורי, לא סיסמה).
   אם האישור בחתימה עצמית, „בדיקת חיבור” תציע לנעוץ אותו. **לפני נעיצה — לפנות לצוות**: צריך להשוות את טביעת
   האצבע (SHA-256) למה שהאשכול מציג, והצוות יגיד איך.
3. **בדיקת חיבור** לכתובת הניהול **בשם המלא**. לרשום:
   - אילו שלבים עברו (connect / tls / auth / about / privileges);
   - הגרסה שמוצגת, למשל `ONTAP 9.12.1 · אשכול cluster1`;
   - סוג החשבון („חשבון אשכול”);
   - מה מוצג ב„הרשאות החשבון”. צפוי: „קריאה בלבד”, עם שורת המידע „התפקיד המובנה readonly קורא יותר מהנדרש”
     (פריט 5).
4. אם שלב נכשל: לרשום את הודעת השגיאה כפי שהיא (הסיסמה לא מופיעה בה).

### 4. התקן האשכול ושיוך התבנית „אשכול NetApp ONTAP”
1. הוספת התקן: שם האשכול, הכתובת היא ה-FQDN מצעד 3, סוג תשתית „שירות”, עם פרופיל החיבור מצעד 3.
2. בדף ההתקן ‹ תבניות ‹ שיוך **אשכול NetApp ONTAP** ‹ תצוגה מקדימה. לרשום:
   - הגרסה שזוהתה;
   - **מצב התמיכה**. צפוי ל-9.12.1: „בתמיכת היצרן — תמיכה מוגבלת עד 28 בפבר׳ 2028” (פריט 7: התאריכים מטבלת NetApp; אם יש
     לכם כניסה לאתר התמיכה, אפשר לבדוק כבר עכשיו, ראו צעד 18);
   - ההרשאות;
   - ב„מה נמצא”: מספר הצמתים, השכבות המקומיות (aggregates), ה-volumes, יחידות ה-LUN, הדיסקים, ה-SVMs,
     הפורטים, ה-LIFs וקשרי SnapMirror.
3. **פריט 1** (אילו volumes מקבלים חיישן): ליד „כרכים” כתוב לכמה מהם חיישן משלהם. ברירת המחדל: כל volume רגיל
   (RW), חוץ מ-volume השורש של כל SVM, עד 500. אם יש יותר, מופיעה שורת „הושגה מגבלת החיישנים” עם שם ההגדרה.
4. **פריט 6**: הצמתים מופיעים כשורות בתוך התקן האשכול, ולא נוצרים כהתקנים נפרדים.
5. לאשר. תוך כמה דקות מתמלאים הטבלאות, החיישנים וכרטיס „ONTAP של NetApp” בדף ההתקן.

### 5. השוואת המלאי מול System Manager
ב-System Manager (או בשורת הפקודה, בפקודות `show` שרק קוראות), להשוות מספרים לכרטיס ולטבלאות:
- צמתים: Cluster ‹ Overview;
- שכבות מקומיות: Storage ‹ Tiers;
- volumes: Storage ‹ Volumes;
- יחידות LUN: Storage ‹ LUNs;
- דיסקים: Cluster ‹ Disks;
- SVMs: Storage ‹ Storage VMs;
- פורטים וממשקי רשת: Network ‹ Ethernet Ports / Network Interfaces.

אם מספר לא תואם: לרשום מה חסר או מה מיותר. אם יש **FlexGroup**, לרשום אם ה-constituents שלו מופיעים כ-volumes
נפרדים. צפוי: לא.

### 6. קיבולת: 2 שכבות ו-3 volumes
לבחור שתי שכבות מקומיות ושלושה volumes. לכל אחד להשוות **גודל, פנוי, אחוז מלא**: System Manager מול NetworkMonitor
(טבלאות „שכבות מקומיות” ו„כרכים”).
- הפרש קטן בגלל הזמן — תקין. פי 1,000 (בתים מול KB) — לא.
- **שאלה פתוחה:** האם „גודל” ה-volume כולל את שמורת ה-snapshots? לרשום את שני המספרים כפי שמוצגים, והצוות
  יסיק.

### 7. היקף החיישנים של volumes (פריט 1)
בטבלת „כרכים”: ל-volumes רגילים יש חיישן; ל-volume השורש של SVM ול-volumes מסוג DP (יעד SnapMirror) אין. לרשום אם
זה נראה לכם נכון, או שהייתם רוצים אחרת.

### 8. צמתים ו-HA
בטבלת „צמתים”: מצב כל צומת ושותף ה-HA.
- אם מוצג **„השתלטות אפשרית”** (takeover possible), להשוות ל-System Manager.
- אם במקום זה מוצג „גרסה לא נתמכת” או „לא קיים” (בבדיקות של השיוך): לרשום. זה בדיוק מה שהבדיקה צריכה לגלות.
- כנ"ל לחומרת הבקרים: מאווררים, ספקי כוח, טמפרטורה.

### 9. ‏SnapMirror (רק אם יש קשרים שהאשכול הזה הוא היעד שלהם)
בטבלת „קשרי SnapMirror”: מקור, יעד, מצב, תקינות ו**פיגור** (lag). להשוות ל-System Manager ‹ Protection ‹
Relationships. אם אין קשרים, או שהאשכול הוא רק מקור: לרשום „לא רלוונטי”.

### 10. אירועי EMS (פריטים 3 ו-8)
1. ברשימת האירועים (מסנן: אירועי ספק): מופיעים אירועי EMS ברמות error / alert / emergency מהדקות האחרונות, אם
   היו.
2. לבחור אירוע אחד ולהשוות ל-System Manager ‹ Events: אותו זמן, אותו שם הודעה, אותו צומת.
3. **פריט 3**: אירועי error מופיעים בצהוב, alert / emergency באדום. אירועים שמופיעים ברשימת ההחרגה (פריט 8) לא
   נספרים בחיישן, אבל כן מופיעים ברשימה.
4. **פריט 8**: לרשום את **שמות ההודעות** שראיתם (למשל `wafl.vol.full`), גם אם הן לא ברשימת ההחרגה. כך נבדקת
   הרשימה.
5. אם אפשר להפעיל מחדש את NetworkMonitor (רק שרת הבדיקה): אחרי ההפעלה מחדש, אירוע שכבר הופיע **לא** מופיע שוב.

### 11. ביצועים (פריט 4)
בחיישן „ביצועי האשכול”: IOPS, השהיה (latency) ותפוקה. להשוות ל-System Manager ‹ Dashboard ‹ Performance באותו
רגע.
- **שאלה פתוחה:** יחידת ההשהיה. אם NetworkMonitor מראה מספר גדול פי 1,000 (או קטן פי 1,000) מ-System Manager,
  לרשום את שני המספרים.
- פריט 4: לחיישני הביצועים **אין ספי התרעה** כברירת מחדל.

### 12. תחזית „ימים עד מילוי” (אחרי 3 ימים לפחות)
ביום הבדיקה, בעמודת „ימים עד מילוי” צפוי: „תחזית: אין עדיין מספיק נתונים (1 מתוך 3 ימים)”. אם המערכת נשארת פעילה
כמה ימים: על volume שגדל, לרשום מה מוצג אחרי 3–5 ימים.

### 13. volume שנמחק (אופציונלי, SVM לבדיקה בלבד; פריט 2)
1. אצל המנהל: ליצור volume קטן ב-SVM של הבדיקה, ולחכות לסנכרון הבא (עד שעה).
2. למחוק אותו (בידי המנהל).
3. ב-NetworkMonitor: ה-volume מסומן „כבר לא קיים”, והחיישן שלו עובר ל**צהוב** (פריט 2, ברירת המחדל), לא לאדום.
   הוא לא נמחק מהרשימה.

### 14. חשבון עם תפקיד admin — חסימה, אישור, ביטול (אופציונלי)
1. אצל המנהל: ליצור חשבון לבדיקה עם התפקיד `admin`, או לשנות לזמן קצר את התפקיד של `netmon-ro`.
2. בפרופיל החיבור: „בדיקת חיבור”. צפוי „יותר מהרשאות קריאה”, עם הפירוט (למשל „role admin (predefined)”).
3. בכרטיס ONTAP: „לבדוק את התפקיד עכשיו” ‹ האיסוף **נחסם** (רק בדיקת התפקיד ממשיכה).
4. „לאשר את הסיכון…” ‹ האיסוף ממשיך. „לבטל את האישור…” ‹ נחסם שוב. שתי הפעולות נרשמות ביומן הביקורת.
5. אצל המנהל: להחזיר את `readonly` (או למחוק את חשבון הבדיקה) ‹ שוב „לבדוק את התפקיד עכשיו”. צפוי „קריאה בלבד”.

### 15. חשבון SVM (אופציונלי)
אם יש חשבון `vsadmin-readonly` של SVM אחד: פרופיל שני, והתקן שני עם כתובת ניהול **של ה-SVM**. בתצוגה המקדימה
צפוי „חשבון SVM”, עם הסבר שצמתים, שכבות, דיסקים ופורטים לא נראים. ה-volumes של ה-SVM כן נראים. לא לאשר; תצוגה
מקדימה מספיקה.

### 16. הקישור בין VMware ל-NetApp (אופציונלי; דורש את ה-vCenter מסבב S1)
1. בדף התקן ה-vCenter ‹ תבניות: מוצע **עדכון** לתבנית „VMware vCenter Server”. בתצוגה המקדימה של העדכון רק
   מתווספים דברים. להחיל. אותו דבר בתבנית „אשכול NetApp ONTAP”, אם מוצע עדכון.
2. **NFS**: בטבלת „אחסונים” (datastores) של ה-vCenter, ל-datastore מסוג NFS:
   - העמודות „שרת NFS” ו„נתיב NFS” מלאות. להשוות ל-vSphere Client ‹ ה-datastore ‹ Summary (Server, Folder).
   - **אם הן ריקות**, לרשום. זה אומר ש-vCenter לא מחזיר את השדות האלה, והצוות צריך לדעת.
   - בעמודות „Volume ב-ONTAP”, „אשכול אחסון” ו„מצב ה-Volume” מופיע ה-volume הנכון. להשוות את הנתיב ל-Junction
     Path של ה-volume ב-System Manager.
   - אם ה-datastore מחובר **בשם שרת** ולא בכתובת IP, העמודות האלה צפויות להיות ריקות. זו מגבלה ידועה; לרשום.
3. **VMFS**: בטבלה „אחסונים על LUNs של ONTAP”, ל-datastore מסוג VMFS על LUN של האשכול:
   - העמודה „LUN ב-ONTAP” מלאה ונכונה.
   - להשוות את מזהה ה-naa (vSphere Client ‹ host ‹ Configure ‹ Storage Devices) למספר הסידורי של ה-LUN
     (System Manager, או `lun show -fields serial` בשורת הפקודה, פקודה שרק קוראת).
   - לרשום אם המזהה מתחיל ב-`naa.600a0980`. זה בודק הנחה שלנו.
4. אם אותה כתובת LIF קיימת בשני אשכולות, השורה מראה את הראשון. הבנייה הנוכחית **לא** מסמנת שורה כזו על המסך;
   אם יש אצלכם מצב כזה, לרשום את שם ה-datastore.

### 17. הרצת כלי הלכידה (בשביל הצוות)
על השרת של NetworkMonitor, בשורת הפקודה (מי שמתחזק את השרת):
`netmon infra-capture --binding <מספר השיוך> --out ontap-capture.json`
- מספר השיוך מופיע בכתובת של דף השיוך.
- הקובץ **כבר מוסתר**: שמות, כתובות ומספרים סידוריים מוחלפים.
- לפתוח את הקובץ ולחפש בו את שם האשכול ושמות SVM שלכם. הם לא אמורים להופיע. רק אחרי זה לשלוח לצוות.
- **לא** להשתמש באפשרות `--keep-free-text`.

### 18. תאריכי התמיכה (פריט 7; דורש כניסה לאתר התמיכה של NetApp)
לפתוח את המאמר „What are the ONTAP Software Version Support dates” באתר התמיכה של NetApp, ולהשוות לטבלה בפריט 7 של
`infra-pending-owner.md`. לרשום כל תאריך שונה.

### 19. החזרת המצב
1. אצל המנהל:
   - למחוק את חשבון הבדיקה מצעד 14, אם נוצר;
   - להחזיר `readonly` ל-`netmon-ro`, אם שונה;
   - את `netmon-ro` אפשר להשאיר (אם ממשיכים לנטר) או למחוק.
2. ב-NetworkMonitor: להשאיר או לבטל את השיוכים, לבחירתכם. אם מופיעה שגיאה — לרשום.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם / למה לא בוצע |
|---|---|---|---|---|
| 1 | משתמש `netmon-ro` עם `readonly` | נוצר | | |
| 2 | הפעלת „אחסון” | „API אחסון” מופיע | | |
| 3 | בדיקת חיבור | כל השלבים עברו; „קריאה בלבד” + שורת מידע | | גרסה: |
| 4 | תצוגה מקדימה ושיוך | גרסה, מצב תמיכה ומספרים | | |
| 5 | מלאי מול System Manager | זהה | | חסר / מיותר: |
| 6 | קיבולת: 2 שכבות, 3 volumes | זהה; snapshot reserve? | | |
| 7 | היקף חיישני volumes (פריט 1) | RW בלי root / DP | | דעתכם: |
| 8 | צמתים, HA, חומרה | מוצג, או „גרסה לא נתמכת” / „לא קיים” | | |
| 9 | SnapMirror ופיגור | זהה ל-System Manager | | |
| 10 | אירועי EMS, שמות הודעות | זהים; צבעים לפי פריט 3 | | שמות: |
| 11 | ביצועים ויחידת השהיה | קרוב ל-System Manager | | NM __ / SM __ |
| 12 | ימים עד מילוי | „אין עדיין מספיק נתונים”, אחר כך מספר | | |
| 13 | volume שנמחק (פריט 2) | „כבר לא קיים”, צהוב | | |
| 14 | admin: חסימה, אישור, ביטול | כמתואר | | |
| 15 | חשבון SVM | „חשבון SVM”, חלקי | | |
| 16.2 | NFS: שרת ונתיב; volume מתאים | מלאים ונכונים | | |
| 16.3 | VMFS: LUN, קידומת `naa.600a0980` | מלא ונכון | | קידומת: |
| 16.4 | אותו LIF בשני אשכולות | אם קיים | | |
| 17 | קובץ לכידה | בלי שמות / כתובות שלכם | | |
| 18 | תאריכי תמיכה (פריט 7) | תואמים | | הבדלים: |
| 19 | החזרת המצב | הכול הוחזר | | |

---

## Part B — the same steps in English (team), what each proves, where it is recorded

| Step | Owner action (summary of Part A) | Proves / answers | Recorded in |
|---|---|---|---|
| 1 | `netmon-ro`, application `http`, role `readonly` (owner's admin; password only at ONTAP's prompt and in the NM form) | the account shape of design § 4.7.2 (verified: predefined `readonly`) | — |
| 2 | Settings › Features › Storage ON | toggle and the `storage_api` kind on a real install | — |
| 3 | `storage_api` credential; CA PEM or pin; **Test** by FQDN; record steps, about, scope, privilege report | **IT.7.13-1** (Basic on every request on 9.12); TLS verify / pin; **IT.7.13-2** whether a `readonly` account reads `/api/security/accounts` and `/roles` for itself (`read_only` + note `broad_read` → readable; `unknown` → not, warning only) | architecture IT.7.13-1 / -2, § 12 |
| 4 | Cluster device, bind `netapp_ontap`: preview (version, support badge, privileges, set counts, volumes cap line), apply | version probe regex on a real `version.full`; the support table of IT.7.7 for 9.12.1 (`limited` until 2028-02-28); every query `ok` / `not_present` on 9.12.1; owner items 1, 5, 6, 7 shown | template `verified` (9.12 only); § 12 |
| 5 | Counts vs System Manager (nodes, tiers, volumes, LUNs, disks, SVMs, ports, LIFs); FlexGroup constituents | the read map of IT.7.4 on real data, paging (`_links.next`); **IT.7.13-4**: FlexGroup constituents and node root volumes in `/api/storage/volumes` | § 12; IT.7.13-4 |
| 6 | Size / free / used % of 2 tiers, 3 volumes | `space.block_storage.*`, `space.size/used/available` units; **IT.7.13-4**: whether `space.size` excludes the snapshot reserve | § 12 |
| 7 | Which volumes have sensors | owner item 1 default (`type = rw`, not `is_svm_root`) on real data; the owner's opinion feeds item 1 | infra-pending-owner item 1 |
| 8 | Nodes, HA partner, takeover possible, controller hardware | **IT.7.13-4**: `ha.takeover_check.takeover_possible`, `controller.*` on 9.12.1 (separate queries: `ok` or `not_present`) | § 12; template variants |
| 9 | SnapMirror list and lag (destination side) | **IT.7.13-4**: the name `list_destinations_only`; `lag_time` ISO duration → `lag_s` | § 12 |
| 10 | EMS errors in the event list vs System Manager; message names noted; no repeat after a restart | the `ems` query (severity filter, `time>` cursor) on a real array; **IT.7.13-3** cursor exactness; vendor events and their fields; owner item 3 colours; **owner item 8**: the real message names versus the default `ems_exclude` list | § 12; IT.7.13-3; item 8 list |
| 11 | Cluster IOPS / latency / throughput vs System Manager | **IT.7.13-5** latency unit (µs assumed, `scale: 0.001`); owner item 4 (no thresholds) | § 12 |
| 12 | `days_to_full` text on day 1; a number after 3–5 days if left running | S1-15 forecast states on real ONTAP capacity (`not_enough_data` first) | § 12 |
| 13 | Optional: a test volume created and deleted by the admin → "no longer exists", **warning** | `missing_policy: warning` (owner item 2 default), `purge_missing` row kept while it has a sensor | § 12 |
| 14 | Optional: an `admin`-role account → `excess` ("role admin (predefined)"), blocked; accept / withdraw (audited); back to `readonly` | IT.7.6 block / accept / withdraw on a real role document; the predefined-role path of the reader | architecture IT.7.6 |
| 15 | Optional: SVM `vsadmin-readonly` account at an SVM LIF: preview only | account scope `svm`, partial text; cluster paths `denied` | § 12 |
| 16.1 | Upgrade previews of `vmware_vcenter` (v3) and `netapp_ontap` (v2) on the owner's bindings: only additions | the S2-15 template bumps (f8c9dd7) on real bindings | — |
| 16.2 | NFS datastore: `nas_host` / `nas_path` filled vs vSphere Summary; ONTAP volume / cluster / status columns vs the volume's junction path | **S2-15 open items:** real `info.nas.remoteHost` / `remotePath` values (vcsim returned them in `missingSet` only); ONTAP `nas.path` → `junction_path` (field name unverified at the vendor); the `nfs` matcher (IP-literal LIF address + longest segment prefix); a host-name mount → null (IT.7.13-7, known limit) | architecture IT.7.12a; § 12 |
| 16.3 | VMFS datastore: `naa` filled; ONTAP LUN column; the naa id vs `lun show -fields serial`; the prefix `naa.600a0980` | **S2-15 open items:** whether a real vCenter returns `info.vmfs.extent.diskName` through the data-object list (`read_path` through an array; refused → the cells read null); the NetApp NAA prefix and the hex-serial decoding | architecture IT.7.12a; § 12 |
| 16.4 | A row marked "several candidates", if the lab has one | `backed_by_ambiguous` on real data | § 12 |
| 17 | `netmon infra-capture --binding <id> --out ontap-capture.json`, checked by the owner, sent | S2-Q4 sanitiser on real names; the file becomes a recorded 9.12.1 fixture replacing the synthetic one (S2-Q0 README) | `tests/sim/ontap` |
| 18 | The owner compares NetApp's support-dates KB (login) with item 7's table | **owner item 7**: dates confirmed at the vendor (F0-14 for ONTAP) | infra-monitoring § 12; template `coverage_note` |
| 19 | Undo | environment back as before | — |

**Open technical questions of IT.7.13 — where this stop answers them.**
1. Basic authentication on 9.12 — step 3.
2. Whether a `readonly` account reads its own account / role — step 3 (and step 14 for the excess case).
3. EMS cursor exactness — step 10.5 (only if a restart of the test server is possible).
4. Field availability on 9.12.1 — steps 5, 6, 8 and 9.
5. Latency unit — step 11.
6. ASA r2 / Cloud Volumes ONTAP — not asked: the owner's system is neither. It stays open.
7. NFS datastores mounted by host name — step 16.2, recorded as a known limit.

**What QA does with the form.**
- ✓: the matching claim becomes "verified on ONTAP 9.12.1 (owner's stop, <date>)" in § 12, and in the template's
  per-variant `verified` mark where one exists.
- ✗: a defect with the step number and what was seen.
- "—": the item stays open, with the reason.

**Not asked of the owner, on purpose:**
- any password outside ONTAP's own prompt and the credential form;
- creating a custom REST role (the predefined `readonly` is the recommendation; item 5);
- any `set`, `modify` or `delete` command on the array, except the optional test volume (step 13) and the optional
  admin account (step 14), which the admin creates and removes;
- the `--keep-free-text` capture option.
