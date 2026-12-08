# [infra-S1] Real-environment stop — VMware vCenter 7.0.3 (task S1-Q3)

Draft by QA, 2026-12-03; updated the same day to the S1 build as tested on vcsim (fixes D1 / D2, see Part B "Timing"). Basis: infra-monitoring.md § 11 (the S1 row: read-only role at the chosen scope, inventory,
perf, snapshots, HA/DRS, maintenance follow) and the open questions of architecture § IT.6.12 (privilege method,
`Host` header, power-off sources, alarm system names, perf units). The results go into infra-monitoring.md § 12 (the
verification register) and into the template / contract marks (`verified: true` only for 7.0.3, only for what passed).

Part A is the owner's script and result form (Hebrew). Part B is the same steps in English for the team, with what
each step proves and where QA records it. The step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere**: not into this form, a chat, an e-mail, a ticket or a screenshot. The
  vCenter account's password is typed **only** into NetworkMonitor's credential form (it is stored sealed and never
  shown again). If a step seems to need a password elsewhere, stop and ask QA.
- NetworkMonitor never changes anything on vCenter (owner rule 3). The steps that change something on vCenter
  (creating the read-only account, a test snapshot, powering a test VM off, a test host in maintenance mode) are done
  **by the owner, by hand, in the vSphere Client**, only on objects the owner chooses as safe, and are undone at the end
  (step 14).
- A step that is not safe in the owner's environment is skipped and marked "not done" with the reason — that is a
  valid result; it stays an open item, it is not a failure.
- Screenshots: only of NetworkMonitor and of the vSphere Client's lists; crop out anything confidential. Names of VMs
  and hosts may be replaced by "VM-1", "host-1" in the form.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor שקיבלת מהצוות לבדיקה, על **בסיס נתונים לבדיקה בלבד** (לא על המערכת הפעילה; ראו
  docs/dev/infra-team.md, „Migrations”).
- גישה ל-vSphere Client של ה-vCenter (גרסה 7.0.3) עם חשבון מנהל — רק לצעדים שמסומנים „ב-vSphere”.
- לבחור מראש: (1) **היקף** לחשבון הקריאה (כל ה-vCenter, או אשכול / תיקייה מסוימים); (2) **מכונה וירטואלית
  לבדיקה** שמותר לכבות ולהדליק (לא שרת ייצור); (3) אם אפשר — **שרת מארח לבדיקה** שמותר להכניס למצב תחזוקה
  (ה-VMs עליו יועברו או כבויים). אם אין כזה, מדלגים על צעד 11.
- בערך שעה וחצי.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראית) · — לא בוצע (למה).

### 1. חשבון לקריאה בלבד (ב-vSphere)
1. Menu ‹ Administration ‹ Single Sign On ‹ Users and Groups ‹ Users: לבחור דומיין (למשל `vsphere.local`) ‹ ADD.
   שם משתמש לבדיקה, למשל `netmon-ro`. הסיסמה נשמרת אצלך בלבד; היא תוקלד אחר כך **רק** בטופס של NetworkMonitor.
   (אפשר גם חשבון קיים מ-Active Directory.)
2. בעץ Hosts and Clusters לבחור את האובייקט של ההיקף שבחרת (ה-vCenter עצמו, אשכול או תיקייה) ‹ לשונית
   Permissions ‹ ‎+‎ ‹ המשתמש ‹ Role: **Read-only** ‹ לסמן **Propagate to children** ‹ OK.
3. לבדיקת תגיות (צעד 7): Menu ‹ Administration ‹ Access Control ‹ Global Permissions ‹ ‎+‎ ‹ אותו משתמש ‹
   Role: **Read-only** ‹ Propagate to children. (אם לא רוצים — לדלג; הצעד בודק רק אם תגיות נראות.)

### 2. הפעלת התכונה ב-NetworkMonitor
הגדרות ‹ תכונות ‹ „תשתיות ולוחות מחוונים” ‹ **וירטואליזציה** ‹ להפעיל. מופיעה בתפריט ☰ הכניסה „מכונות וירטואליות”.

### 3. פרטי התחברות ובדיקת חיבור
1. הגדרות ‹ פרופילי חיבור ‹ הוספת פרופיל ‹ סוג **vSphere**: שם משתמש (למשל
   `netmon-ro@vsphere.local`) והסיסמה — **מקלידים רק כאן**.
2. אם אישור השרת של ה-vCenter חתום על ידי רשות פנימית: להדביק את אישור ה-CA (קובץ PEM ציבורי, לא סיסמה) בשדה
   המתאים. אם הוא בחתימה עצמית: „בדיקת חיבור” תציע לנעוץ את האישור — לבדוק שטביעת האצבע זהה למה שמוצג ב-vSphere
   (Administration ‹ Certificates ‹ Certificate Management ‹ Machine SSL), ורק אז לנעוץ.
3. **בדיקת חיבור** עם כתובת ה-vCenter **בשם המלא (FQDN)**. לרשום: אילו שלבים עברו (connect / tls / auth / about /
   privileges), הגרסה שמוצגת, ומה מוצג ב„הרשאות החשבון” (קריאה בלבד / יותר מהרשאות קריאה / לא ניתן היה לקרוא).

**פתרון תקלות — „auth” נכשל: לחשבון אין הרשאה ב-vCenter.** אם השלבים connect ו-tls עברו ו-auth נכשל עם ההודעה
„החשבון התחבר אבל אין לו הרשאה ב-vCenter”: הסיסמה נכונה, אבל ל-vCenter אין לחשבון אף הרשאה על האובייקט העליון
(למשל משתמש או קבוצת SSO שנוספו בלי Permission, או שהתפקיד ניתן רק על אובייקט נמוך יותר בעץ), ולכן vCenter מסרב
לכניסה. התיקון ב-vSphere: לתת לחשבון (או לקבוצה שלו) את התפקיד **Read-only** על אובייקט ה-vCenter בראש העץ Hosts and
Clusters, או ב-Administration ‹ Access Control ‹ Global Permissions, עם **Propagate to children** — ואז „בדיקת חיבור”
שוב. כשל כזה אינו נחשב לסיסמה שגויה ואינו משהה את האיסוף.

### 4. הוספת ה-vCenter ושיוך התבנית
1. הוספת התקן מסוג שירות בשם ה-vCenter (הכתובת: ה-FQDN), עם פרופיל החיבור מצעד 3.
2. בדף ההתקן ‹ תבניות ‹ שיוך **VMware vCenter Server** ‹ תצוגה מקדימה. לרשום: הגרסה ומצב התמיכה, ההרשאות, מספרי
   המכונות / השרתים / האשכולות / מאגרי הנתונים, רשימת השרתים המארחים, וכמה מכונות כל מצב חריג היה מסמן.
3. אפשר לכבות כאן מצב חריג שלא רוצים התרעה עליו. לכל שרת מארח אפשר לבחור: לקשר להתקן קיים, ליצור התקן חדש,
   או לדלג. לבחור קבוצה לשרתים המארחים ולאשר. (אם ההרשאות „יותר מהרשאות קריאה” — **לא** לסמן „אני מאשר את
   הסיכון: לאסוף עם החשבון הזה בכל זאת”; לחזור לצעד 1 ולתקן את התפקיד.)
4. מיד אחרי האישור מופיעה ההודעה „התבנית שויכה; האיסוף הראשון מתחיל עכשיו.”. עד שהאיסוף הראשון מסתיים, ברשימת
   המכונות כתוב „ייתכן שהמלאי אינו עדכני”. זה תקין. תוך דקה בערך מופיעים הנתונים, והתקני השרתים המארחים נוצרים
   בקבוצה שבחרת.

### 5. מלאי
(להתחיל אחרי שהנתונים הופיעו, ראו צעד 4.4.)
1. תפריט ☰ ‹ מכונות וירטואליות. להשוות ל-vSphere (בהיקף שבחרת): מספר המכונות, השרתים, האשכולות, מאגרי הנתונים.
2. לבחור 3 מכונות ולהשוות: מצב הפעלה, שרת מארח, אשכול, מערכת הפעלה, כתובת IP, מצב VMware Tools.
3. אם ההיקף אינו כל ה-vCenter: לוודא ש**אין** ברשימה מכונות מחוץ להיקף.

### 6. ביצועים
בדף התקן של שרת מארח אחד: CPU וזיכרון. באותו רגע ב-vSphere: השרת ‹ Summary (CPU / Memory) או Monitor ‹
Performance ‹ Overview. לרשום את שני הערכים. הפרש של עד כמה אחוזים בגלל זמן הדגימה — תקין; פי 10 או פי 100 — לא.
אותו דבר לאחוז הניצול של מאגר נתונים אחד (vSphere: Datastore ‹ Summary ‹ Capacity).

### 7. תגיות
אם יש תגיות vSphere על מכונות: ברשימת המכונות להפעיל את העמודה „תגיות” ולבדוק מכונה אחת. אם מופיעה הודעה שלא
ניתן לקרוא תגיות — לרשום (זה מידע, לא כישלון).

### 8. תמונות מצב (Snapshots)
1. ב-vSphere: על מכונת הבדיקה ‹ Snapshots ‹ Take Snapshot (בלי זיכרון).
2. תוך דקה-שתיים ברשימת המכונות: עמודת „תמונות מצב” מראה 1 ואת הגיל. אם יש במערכת מכונה עם תמונת מצב ישנה
   (מעל 3 ימים), לבדוק שהיא מסומנת „תמונת מצב ישנה”.

### 9. HA / DRS
בדף ההתקן של ה-vCenter ‹ האשכולות: HA ו-DRS מופעלים / כבויים כמו ב-vSphere (Cluster ‹ Configure ‹ vSphere
Availability / vSphere DRS), ומספר השרתים.

### 10. כיבוי לא צפוי — מקור הכיבוי (מכונת הבדיקה בלבד)
בכל מקרה לחכות עד 2 דקות, לרשום מה מוצג אצל המכונה ובחיישן „כיבוי לא צפוי” של ה-vCenter, ולהדליק את המכונה שוב:
1. ב-vSphere: Power ‹ **Power Off** (כיבוי קשה). צפוי: לא מתריע, `powered off by <המשתמש שלך>` (הטקסט מוצג באנגלית).
2. ב-vSphere: Power ‹ **Shut Down Guest OS**. צפוי: לא מתריע (`powered off by <משתמש>` או `shut down from the guest`).
3. **מתוך מערכת ההפעלה** של המכונה (כיבוי רגיל של Windows / ‏`shutdown -h now` ב-Linux). צפוי: `shut down from the guest`.
4. ב-vSphere: לשונית Monitor ‹ Tasks and Events של המכונה: לרשום את **שמות האירועים** שנכתבו לכל אחד משלושת
   המקרים (בלי צילום של פרטים רגישים).
(כיבוי על ידי HA לא נבדק כאן — דורש כשל של שרת.)

### 11. מעקב אחרי מצב תחזוקה (רק אם יש שרת מארח לבדיקה)
1. ב-vSphere: השרת ‹ Maintenance Mode ‹ Enter.
2. ב-NetworkMonitor: דף התחזוקה מציג חלון „נפתח על ידי מעקב התחזוקה של VMware” שמכסה את השרת ואת המכונות עליו;
   אין התרעות על השרת ועל המכונות שלו.
3. ב-vSphere: Exit Maintenance Mode. תוך כמה דקות החלון מסתיים.

### 12. דוח הרשאות — חשבון עם יותר מקריאה (אופציונלי)
1. ב-vSphere: להוסיף לחשבון הבדיקה, **על מכונת הבדיקה בלבד**, תפקיד נוסף (למשל „Virtual machine power user”).
2. בכרטיס VMware של ה-vCenter ‹ „בדיקת הרשאות עכשיו”: צפוי „יותר מהרשאות קריאה”, רשימת ההרשאות, והאיסוף נחסם.
3. „אישור הסיכון…” ואז „ביטול האישור…”: האיסוף ממשיך ואז נחסם שוב; שתי הפעולות ביומן הביקורת.
4. ב-vSphere: להסיר את התפקיד הנוסף ‹ שוב „בדיקת הרשאות עכשיו”: צפוי „קריאה בלבד”, האיסוף ממשיך.

### 13. התרעות vCenter (Alarms)
1. בדף ההתקן של ה-vCenter ‹ „תצוגות” ‹ „התראות שהופעלו”: לרשום את ההתרעות המופעלות כרגע, ולכל אחת אם היא
   מסומנת „לא נספרת”. **שם המערכת** (`alarm.…`) אינו עמודה בתצוגה הזו בבנייה הנוכחית; הצוות קורא אותו מה-API
   באותו זמן (Part B, צעד 13).
2. ב-vSphere: ה-vCenter ‹ Configure ‹ Alarm Definitions: לבדוק שההתרעות שברשימת ההחרגה (Part B, צעד 13) קיימות
   בשמותיהן המוצגים; לרשום כל אחת שלא נמצאה.

### 14. החזרת המצב
למחוק את תמונת המצב של מכונת הבדיקה; לוודא שמכונת הבדיקה דולקת ושהשרת יצא ממצב תחזוקה; להסיר תפקיד נוסף אם
נשאר; את חשבון הקריאה אפשר להשאיר או למחוק. ב-NetworkMonitor: לבטל את השיוך או להשאיר — לבחירתך. אם מבטלים את
השיוך ובוחרים למחוק גם את התקני השרתים המארחים: צפוי שזה יעבור בלי הודעת שגיאה. אם מופיעה שגיאה — לרשום.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראית / למה לא בוצע |
|---|---|---|---|---|
| 1 | חשבון Read-only בהיקף שנבחר | נוצר, Propagate מסומן | | היקף: |
| 3 | בדיקת חיבור ב-FQDN | כל השלבים עברו; גרסה 7.0.3 | | שלבים: |
| 3 | הרשאות בבדיקת החיבור | „קריאה בלבד” (או „לא ניתן היה לקרוא”) | | המצב שהוצג: |
| 4 | תצוגה מקדימה של השיוך | גרסה, מצב תמיכה, מספרים, שרתים | | מצב תמיכה: |
| 4.4 | אחרי האישור | תוך דקה בערך: נתונים והתקני שרתים | | כמה זמן לקח: |
| 5 | מספרי המלאי מול vSphere | זהים | | VM __ / __, hosts __ / __, clusters __ / __, datastores __ / __ |
| 5 | 3 מכונות: הפעלה, שרת, אשכול, OS, IP, Tools | זהים | | |
| 5 | מכונות מחוץ להיקף | לא מופיעות | | |
| 6 | CPU / זיכרון של שרת, ניצול מאגר | קרובים לערכי vSphere | | שרת: NM __ / vS __; מאגר: NM __ / vS __ |
| 7 | תגיות | מוצגות (או הודעה שאין גישה) | | |
| 8 | תמונת מצב | 1, גיל נכון; ישנה מסומנת | | |
| 9 | HA / DRS / מספר שרתים | כמו ב-vSphere | | |
| 10.1 | Power Off מ-vSphere | `powered off by <משתמש>`, בלי התרעה | | |
| 10.2 | Shut Down Guest OS | בלי התרעה | | |
| 10.3 | כיבוי מתוך האורח | `shut down from the guest`, בלי התרעה | | |
| 10.4 | שמות האירועים ב-vSphere | — | | |
| 11 | מצב תחזוקה: חלון נפתח ונסגר | כן, עם התווית | | |
| 12 | חשבון עם יותר מקריאה: חסימה, אישור, ביטול | כמתואר | | |
| 13 | התרעות: שמות מערכת, החרגות | — | | |
| 14 | החזרת המצב (וביטול השיוך, אם בוצע) | הכול הוחזר, בלי שגיאה | | |

---

## Part B — the same steps in English (team), what each proves, where it is recorded

| Step | Owner action (summary of Part A) | Proves / answers | Recorded in |
|---|---|---|---|
| 1 | vSphere: SSO user (or AD account); **Read-only** role on the chosen scope object with *Propagate to children*; optionally a global Read-only permission (tags) | the grant text of the `vsphere` kind (IT.6.2 `grant_text`) is enough | § 12 "vCenter Read-only role privilege list" |
| 2 | Settings › Features › Infrastructure and dashboards › Virtualization ON | feature toggle and menu entry on a real install | — |
| 3 | Connection profile kind vSphere (username, password typed **only** in the form), CA PEM or pin (thumbprint compared with vSphere *Certificate Management*); **Test connection** to the **FQDN** | TLS (verify / CA / pin), login, `about`; **IT.6.12-2 `Host` header** (the product connects to the checked IP with the name as SNI: if this step passes, a 7.0.3 reverse proxy does not need the name in `Host`); **IT.6.12-1** privilege method on a Read-only session (state shown: `read_only` = a method works, which one is in the API answer `privileges.method`; `unknown` = neither is callable on 7.0.3) | § 12 new rows; architecture IT.6.12-1 / -2 answered for 7.0.3 |
| 4 | Service device for the vCenter (FQDN), bind `vmware_vcenter`: dry-run preview (version / support status, privileges, counts, host preview, condition counts), optionally a condition switched off and a per-host choice (link / create / skip), then confirm with a hosts group (no risk acceptance with a Read-only role). 4.4: right after Apply "The template was bound; the first collection starts now." and, until it ends, the list's "The inventory may be out of date" note; then data and host devices within about a minute | bind preview and the S1-14 apply body against a real 7.0.3; `version_status` for 7.0.3 (supported until 2027-04-02 per S1 decision 6); host devices created after the first inventory write (`pending_hosts`); time to first data | template `verified` marks (S1-06); § 12 (first-collection time) |
| 5 | VM list vs vSphere: counts of VMs / hosts / clusters / datastores in scope; 3 VMs field by field (power, host, cluster, guest OS, IP, Tools); nothing outside the scope | inventory mirror (`WaitForUpdatesEx`) and the attribute paths of data-model "Attributes per type" on 7.0.3; scope respected | § 12 attribute paths per version (7.0.3 only) |
| 6 | Host CPU / memory and one datastore's used % in NetworkMonitor vs vSphere *Summary* / *Monitor › Performance* at the same time | **IT.6.12-6** perf units on 7.0.3 (hundredths of a percent, KB vs MB): a factor of 10 / 100 / 1024 off is a unit error | `perf.py` unit table (7.0.3 verified) |
| 7 | Tags column on a tagged VM | tagging endpoint variant that answers on 7.0.3 (`/api/cis/tagging/…` vs `/rest/com/vmware/cis/tagging/…`, IT.6.4) and whether a Read-only global permission is needed; `tags_available` | IT.6.4 tags note |
| 8 | Take a snapshot (no memory) of the test VM; snapshot count / age in the list; an existing old snapshot flagged | `snapshot.rootSnapshotList` walk, `snapshot_age` condition | § 12 |
| 9 | Cluster HA / DRS / host counts vs vSphere *Configure* | `configurationEx` paths on 7.0.3 | § 12 |
| 10 | Test VM: (1) vSphere *Power Off*, (2) *Shut Down Guest OS*, (3) shutdown inside the guest; each: power on again; record NetworkMonitor's detail and the event names in vSphere *Tasks and Events* | **IT.6.12-3** power-off sources on 7.0.3: which task / event and user name each source writes, and that (1) and (2) read "powered off by <user>" / guest, (3) "shut down from the guest", none alerting. HA-initiated power-off: not tested (needs a host failure) — stays open | data-model "Unexpected power-off" (mark the verified sources), § 12 |
| 11 | Optional, a test host only: enter maintenance mode → a follow window labelled "Opened by VMware maintenance follow" covering the host and its VMs, no alerts; exit → window ends | `runtime.inMaintenanceMode` path and the follow-window flow (S1-12) on 7.0.3 | § 12 |
| 12 | Optional: add a role to the test account on the test VM only → *Check privileges now* → `excess`, list, blocked; accept → collects, withdraw → blocked (both audited); remove the role → `read_only` | **IT.6.12-1** for an over-privileged 7.0.3 session (that the method sees the extra privilege on the entity), block / accept / withdraw on real data | architecture IT.6.12-1, data-model privilege check |
| 13 | Alarms view: triggered alarms with `system_name` and `excluded`; vSphere *Alarm Definitions*: are the default exclude list's alarms present (by display name) | **IT.6.12-4** alarm system names on 7.0.3 — verified only for alarms that are triggered during the stop (the product sees system names of triggered alarms only); the rest stay **unverified**. Default list: `alarm.DatastoreDiskUsageAlarm`, `alarm.HostConnectionStateAlarm`, `alarm.HostConnectivityAlarm`, `alarm.HostPowerStateAlarm`, `alarm.HostCPUUsageAlarm`, `alarm.HostMemoryUsageAlarm`, `alarm.VmCPUUsageAlarm`, `alarm.VmMemoryUsageAlarm`, `alarm.HostHardwareFanAlarm`, `alarm.HostHardwarePowerAlarm`, `alarm.HostHardwareTemperatureAlarm`, `alarm.HostHardwareVoltageAlarm`, `alarm.HostHardwareSystemBoardAlarm`, `alarm.HostHardwareStorageAlarm`, `alarm.HostHardwareMemoryAlarm`, `alarm.HostHardwareProcessorAlarm` | data-model "vCenter alarms rollup" |
| 14 | Undo: delete the test snapshot, test VM on, host out of maintenance, extra role removed; keep or remove the account and the binding (if removed with its host devices: no error) | environment back as before; unbind with `devices=delete` on real data (D1: delete vs inventory write, fixed in 32e4faf, follow-up 875ad2d) | — |

**Troubleshooting — test connection fails at `auth` with "The account logged in but has no permission on the
vCenter".** Seen in the owner's test round (bef8545, a new account added to "read-only"). Symptom: steps connect ✓ and
tls ✓, auth ✗; before the fix the same case read "vSphere test failed at connect: vim.fault.NoPermission: Permission to
perform this operation was denied." Cause: vCenter authenticated the account, then `SessionManager.Login` refused it
with `vim.fault.NoPermission` because the account has no permission on the root folder (an SSO user / group added with
no Permission, or the Read-only role granted only below the root). The product reports `auth` / `access_denied` (no
authentication back-off: the password is right) with the text above, also in the collection state (`error_l10n`) and
the collection-status sensor. Fix in vCenter: assign the **Read-only** role on the vCenter object (top of Hosts and
Clusters) or under Administration › Access Control › Global Permissions, with **Propagate to children**; then test
again.

**Timing (as built and tested on vcsim, for reading the owner's notes).**
- Right after a bind, `GET /api/infra/vsphere/{id}` answers `collection: null` and the source is `stale` until the
  first collection (api.md, 61a2041); the list's "The inventory may be out of date" note at step 4.4 is that state,
  not a failure. The first collection runs at once for a single bind (IT-X27).
- A vCenter that stops answering is noticed when the inventory update is next due
  (`infra_vsphere_update_interval_s`, 15 s by default) and turns the source failed / refused and `stale` after one
  collection cycle (D2, fixed in 829339e). This stop does **not** ask the owner to make the vCenter unreachable; if it
  happens by accident (network, restart), the stale note and the collection-status alert appearing within about a
  minute, and clearing once it answers again, is the expected behaviour — QA records it under § 12 if seen.
- Unbinding with host devices while a collection is running was a deadlock (D1); fixed, re-checked at step 14.

**What QA does with the form.** For each step: ✓ → the matching claim becomes "verified on vCenter 7.0.3
(owner's stop, <date>)" in infra-monitoring.md § 12 and, where a template or contract carries a mark, that mark (7.0.3
only — 8.x / 9.x stay vcsim-only); ✗ → a defect with the step number and what was seen, and the claim stays
unverified; "—" → the item stays open in IT.6.12 with the reason. Open questions of IT.6.12 that this stop cannot
answer by design: HA-initiated power-off (10), system names of alarms not triggered during the stop (13), `days_to_full`
(IT.6.12-5, not in the S1 core), 8.x / 9.x behaviour.

**Not asked of the owner, on purpose:** any password outside the credential form; running scripts or command-line tools
against vCenter; enabling the vCenter Managed Object Browser; changes on production VMs or hosts.
