# [infra-S4] Real-environment stop — Windows Server Failover Clustering (task S4-Q3)

Draft by the architect, 2026-12-04, in the structure of `infra-s3-stop.md`.

It is written against the S4 build as tested on the WS-Man simulator, with synthetic `root/MSCluster` fixtures and
multi-node runs. **No real cluster has been read yet.**

**S4-07 (the clusters API: bind preview `cluster` block, cluster card data, node confirm / unlink / order) is still in
progress.** The steps marked **[S4-07]** are written against `docs/api.md` § [infra-S4]. If the owner's build does
not have them yet, they are marked "not done — waiting for S4-07", not failed.

**Basis:**
- infra-monitoring.md § 11 (the cluster row: `root\MSCluster` with `Grant-ClusterAccess -ReadOnly` and the namespace
  read access, as a non-admin account);
- architecture § IT.9 and its open technical questions IT.9.9-1…5;
- the plan `docs/dev/infra-s4-plan.md` (S4-Q3, and its runtime rules);
- owner items 14–17 of `docs/dev/infra-pending-owner.md`, whose **provisional defaults** this round shows in action
  (each step names the item it shows).

**Prerequisite:** the S3 round (`infra-s3-stop.md`) has been done on the cluster's nodes, or at least its steps 1–6
on every node: the account, the GPO rights, the WinRM credential, and a `windows_server` binding on each node.

The results go into infra-monitoring.md § 12. Template `verified` marks are set only for the Windows Server version of
the owner's cluster, and only for what passed.

Part A is the owner's script and result form (Hebrew). Part B is the same steps in English for the team, with what
each step proves. The step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere.** NetworkMonitor uses the WinRM credential of the S3 round; S4 needs no new
  password. If a step seems to need one, stop and ask the team.
- NetworkMonitor never changes anything on the cluster or its nodes. It reads `root\MSCluster`, the nodes' System
  logs and the cluster service state **through the nodes**, never through the cluster name.
- Everything that changes something is done **by the owner's cluster administrator, by hand**, only where the owner
  says it is safe, and is undone at the end (step 15):
  - the cluster read access;
  - moving a role;
  - pausing a node;
  - stopping WinRM on one node;
  - the optional full-access grant.
- A step that is not safe in the owner's environment is skipped and marked "not done" with the reason. That is a
  valid result, not a failure.
- Screenshots: only of NetworkMonitor and Failover Cluster Manager. Names may be replaced by "node-1", "role-1".

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor שקיבלתם מהצוות לבדיקה, על **בסיס נתונים לבדיקה בלבד** (ראו docs/dev/infra-team.md,
  „Migrations”).
- סבב הבדיקה של S3 בוצע על **כל צמתי האשכול**: החשבון `svc-netmon-read`, הרשאות ה-GPO, פרופיל WinRM, והתבנית
  „שרת Windows” משויכת לכל צומת.
- מנהל האשכול (אתם או מי שתמנו), לצעדים שמסומנים „אצל המנהל”.
- לבחור מראש:
  - (אופציונלי) **תפקיד (role) לא חשוב** שמותר להעביר לצומת אחר (צעד 7);
  - (אופציונלי) **חלון תחזוקה** שבו מותר להשהות צומת אחד (צעד 8);
  - (אופציונלי) צומת שמותר לעצור בו את שירות WinRM לכמה דקות (צעד 9).
- בערך שעתיים, בלי הצעדים האופציונליים.

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראיתם) · — לא בוצע (למה).

### 1. גישת קריאה לאשכול (אצל המנהל)
לפי `docs/setup/windows-read-access.he.md`, סעיף 8:
1. ב-PowerShell, כמנהל האשכול, פעם אחת:
   `Grant-ClusterAccess -User <DOMAIN>\svc-netmon-read -ReadOnly`
   (`-ReadOnly` היא רמת הקריאה בלבד. **לא** `-Full`.)
2. בכל צומת: הרשאת קריאה (Enable Account + Remote Enable) ב-WMI על `root\MSCluster`, כמו `root\cimv2` בסבב S3.

### 2. בדיקה מקומית בצומת אחד — רק קריאה (אצל המנהל)
בצומת אחד, ב-PowerShell כמנהל: להריץ את `Test-NetmonReadAccess.ps1` (מ-`deploy/windows-read-access`) עם שם המשתמש.
הסקריפט **לא משנה דבר**. צפוי:
- `WMI root/MSCluster`: PASS;
- `Cluster access`: PASS, „read-only”.

לרשום מה הודפס.

### 3. זיהוי „השרת נמצא באשכול” (בלי להגדיר כלום)
1. לפתוח בדף של אחד הצמתים (שכבר משויכת אליו התבנית „שרת Windows”). צפוי באנר: **„השרת הזה נמצא באשכול כשל”**,
   עם הכפתור „הגדרת ניטור אשכול…”.
2. אם הבאנר לא מופיע מיד: הבדיקה הזו רצה פעם בשעה. לרשום **כמה זמן** עבר עד שהופיע.
3. בדף של שרת שאינו באשכול (אם יש): **אין** באנר.

### 4. התקן האשכול ושיוך התבנית „אשכול Failover” [S4-07]
1. ללחוץ על „הגדרת ניטור אשכול…” בבאנר. אפשר גם להוסיף התקן בשם האשכול, עם סוג תשתית „שירות”, ובו לשייך את
   התבנית **אשכול Failover** (כותרת החלון: „אשכול כשל (Failover Cluster)”).
2. **קריאת האשכול דרך הצומת הזה**: לבחור צומת. ברשימה, הצמתים מסומנים ראשונים („באשכול, עדיין לא הוגדר”).
3. בתצוגה המקדימה לרשום:
   - שם האשכול;
   - רמת התפקוד (functional level);
   - סוג הקוורום;
   - רשימת הצמתים: לכל צומת, האם הוא קושר להתקן קיים („קישור”) או יוצע ליצירה. הקישור **לפי שם בלבד**.
4. **פריט 14**: צמתים שכבר מנוטרים מוצעים לקישור, ולא נוצרים כפולים. אם אחד מוצע ליצירה, לבדוק שהשם נכון.
5. להחיל.

### 5. השוואה מול Failover Cluster Manager
אחרי האיסוף הראשון, בטבלאות של התקן האשכול:
1. **צמתים**: מצב כל צומת (Up / Down / Paused), מול Nodes.
2. **תפקידים (roles)**: לכל תפקיד, מצב וצומת בעלים (Owner Node), מול Roles.
3. **משאבים**: מצב, כולל ה-**Witness** (דיסק, שיתוף קבצים או ענן), מול Roles ‹ Resources ו-Cluster Core Resources.
4. **רשתות וממשקים**: Up / Down, מול Networks.
5. **דיסקים / CSV**: גודל ומקום פנוי, מול Storage ‹ Disks ו-Cluster Shared Volumes. אם יש CSV: האם מוצג מצב
   „redirected”, או „גרסה לא נתמכת” / „לא קיים” בבדיקות של השיוך.

לרשום כל הבדל, וכל טבלה ריקה או שאילתה שמראה „גרסה לא נתמכת” או „לא קיים”. זה בדיוק מה שהבדיקה צריכה לגלות.

### 6. חיישנים לתפקידים (פריט 16)
לכל תפקיד שאינו מכונה וירטואלית יש חיישן משלו. אם זה אשכול Hyper-V: תפקידי VM מופיעים בטבלה, ויש חיישן מסכם
„תפקידי מכונות וירטואליות שנכשלו”. VM כבויה **לא** נחשבת תקלה. לרשום אם זה מתאים לכם.

### 7. העברת תפקיד (אופציונלי, התפקיד הלא חשוב בלבד)
1. ב-Failover Cluster Manager: Move ‹ Select Node (בידי המנהל).
2. ב-NetworkMonitor: ברשימת האירועים מופיע אירוע שינוי של `OwnerNode` בתפקיד X (מ-A ל-B; הטקסט באנגלית), ובטבלת התפקידים מתעדכן הצומת.
   לרשום כמה זמן עבר.

### 8. השהיית צומת (אופציונלי, בחלון תחזוקה; פריט 17)
1. ב-Failover Cluster Manager: Pause ‹ Drain Roles (בידי המנהל).
2. ב-NetworkMonitor: הצומת מסומן **בצהוב** („מושהה”). **לא** נפתח חלון תחזוקה, וההתרעות על השרת לא מושתקות. זו
   ברירת המחדל של פריט 17, עד שתחליטו.
3. Resume ‹ Fail Roles Back. הצומת חוזר לירוק.

### 9. איסוף דרך צומת אחר כשצומת אחד לא זמין (אופציונלי) [S4-07 לכרטיס ולסדר]
1. בכרטיס „אשכול כשל”: „נאסף דרך הצומת X”. לרשום את X.
2. אצל המנהל, **בצומת X בלבד**: לעצור את שירות WinRM (`services.msc` ‹ Windows Remote Management ‹ Stop).
3. באיסוף הבא (עד 2 דקות), הכרטיס מראה „נאסף דרך הצומת Y”, והנתונים ממשיכים להתעדכן. ברשימת התקלות מופיע צומת X.
4. **סדר האיסוף**: להזיז את Y לראש הרשימה ולשמור.
5. אצל המנהל: להפעיל שוב את WinRM ב-X. אחרי כ-5 דקות (ההגדרה „ניסיון חוזר בצומת אשכול”), X חוזר להיות זמין.

### 10. אירועי האשכול (פריט 15)
1. ברשימת האירועים מופיעים אירועי האשכול עם **שם הצומת**. המקור הוא FailoverClustering ביומן System של כל צומת.
2. לבחור אירוע אחד ולהשוות ל-Event Viewer באותו צומת (Windows Logs ‹ System, מקור FailoverClustering).
3. **פריט 15**: שגיאות ואזהרות של האשכול נספרות בחיישן „אירועי האשכול” **בצהוב**. התרעה אדומה מגיעה רק מחיישני
   המצב.
4. **שאלה פתוחה:** האם אירוע חשוב שמופיע רק ב-Failover Cluster Manager ‹ Cluster Events **לא** הגיע ל-System?
   אם ראיתם כזה, לרשום אותו.

### 11. הרשאות האשכול בדוח ההרשאות
1. בדף של כל צומת, בכרטיס Windows: „בדיקת ההרשאות עכשיו”. צפוי „קריאה בלבד”, בלי הערה על גישה לאשכול.
2. **(אופציונלי, אשכול בדיקה בלבד)** אצל המנהל: `Grant-ClusterAccess -User <DOMAIN>\svc-netmon-read -Full`.
   - שוב „בדיקת ההרשאות עכשיו” בצמתים: צפוי „יותר מהרשאות קריאה” עם „cluster full access”, והצמתים נחסמים לאיסוף
     האשכול.
   - לאשר את הסיכון ואחר כך לבטל, כמו בסבב S3.
   - אצל המנהל, להחזיר: `Remove-ClusterAccess -User <DOMAIN>\svc-netmon-read`, ואז שוב
     `Grant-ClusterAccess … -ReadOnly`.
   - בדיקה חוזרת: „קריאה בלבד”.
3. אם בצעד 2 מוצגת הערה „לא ניתן היה לקרוא את הרשאות האשכול”: לרשום. זה אומר שהשדה שאנחנו קוראים לא קיים בגרסה
   שלכם.

### 12. צומת חדש / צומת שהוצא (רק אם יש אשכול בדיקה שמותר לשנות; פריט 14) [S4-07]
1. הוספת צומת לאשכול (בידי המנהל): בכרטיס מופיע „צומת אחד באשכול עדיין לא הוגדר כרכיב”, עם אירוע אחד. **לא**
   נוצר התקן אוטומטית (פריט 14). „החלה” מקשרת או יוצרת אותו.
2. הוצאת צומת (Evict): הוא מסומן „כבר אינו חבר באשכול”. הוא **לא** נמחק ולא מושהה. „ניתוק…” מסיר רק את החברות.

אם אין אשכול בדיקה כזה: „לא בוצע”.

### 13. הרצת כלי הלכידה (בשביל הצוות)
`netmon infra-capture --binding <מספר השיוך של האשכול> --out cluster-capture.json`
- הקובץ מכיל את התשובות של **כל צומת**, מוסתרות: שמות צמתים, אשכול, תפקידים ומשאבים, SIDs, נתיבים וכתובות
  מוחלפים, ומתאר האבטחה נמחק.
- לפתוח את הקובץ ולחפש בו את שם האשכול ושמות הצמתים שלכם. הם לא אמורים להופיע.
- **לא** להשתמש ב-`--keep-free-text`.

### 14. ‏Kerberos לשם האשכול (לידיעה בלבד)
ב-NetworkMonitor, „בדיקת חיבור” של פרופיל ה-WinRM **לשם האשכול** (לא לצומת). צפוי כישלון בשלב auth. זה צפוי;
בגלל זה האשכול נקרא דרך הצמתים. לרשום את ההודעה. אם הבדיקה **הצליחה**, גם זה מעניין.

### 15. החזרת המצב
1. תפקיד שהועבר: להחזיר, אם רוצים. צומת בהשהיה: Resume. WinRM שנעצר: לוודא שהוא פועל.
2. אצל המנהל: אם ניתנה גישה `-Full` בצעד 11, לוודא שהוחזר `-ReadOnly`.
3. ב-NetworkMonitor: להשאיר או לבטל את שיוך האשכול. בביטול נשאלת שאלה מה לעשות בהתקנים שהאשכול **יצר**
   (להשאיר / להשהות / למחוק). התקנים שרק קושרו לא נמחקים לעולם.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראיתם / למה לא בוצע |
|---|---|---|---|---|
| 1 | גישת קריאה לאשכול, WMI על `root\MSCluster` | הוחל | | |
| 2 | `Test-NetmonReadAccess.ps1` בצומת | MSCluster ו-Cluster access: PASS | | |
| 3 | באנר „השרת הזה נמצא באשכול כשל” | מופיע בצמתים בלבד | | כמה זמן: |
| 4 | צומת קורא, תצוגה מקדימה, קישור לפי שם (פריט 14) [S4-07] | נכון | | |
| 5.1–5.5 | צמתים, תפקידים, משאבים, רשתות, דיסקים | זהים ל-FCM | | הבדלים / „גרסה לא נתמכת”: |
| 6 | חיישנים לתפקידים (פריט 16) | כמתואר | | דעתכם: |
| 7 | העברת תפקיד | אירוע `OwnerNode` מ-A ל-B | | כמה זמן: |
| 8 | השהיית צומת (פריט 17) | צהוב, בלי חלון תחזוקה | | |
| 9 | איסוף דרך צומת אחר, סדר האיסוף [S4-07] | ממשיך דרך Y | | |
| 10 | אירועי האשכול עם שם הצומת (פריט 15) | זהים ל-Event Viewer | | חסר ב-System? |
| 11 | הרשאות האשכול; `-Full` (אופציונלי) | „קריאה בלבד”; חסימה ב-Full | | |
| 12 | צומת חדש / הוצא [S4-07] | כמתואר | | |
| 13 | קובץ לכידה | בלי שמות שלכם | | |
| 14 | Kerberos לשם האשכול | נכשל ב-auth (צפוי) | | ההודעה: |
| 15 | החזרת המצב | הכול הוחזר | | |

---

## Part B — the same steps in English (team), what each proves, where it is recorded

| Step | Owner action (summary of Part A) | Proves / answers | Recorded in |
|---|---|---|---|
| 1 | `Grant-ClusterAccess -ReadOnly` once; WMI read on `root\MSCluster` on every node | design § 4.7.4's **unverified** claim that this grant (plus the namespace read access) is what non-admin `root\MSCluster` reads need | § 12 (the cluster row) |
| 2 | `Test-NetmonReadAccess.ps1` on one node | the script's cluster checks on a real node (namespace security, `Get-ClusterAccess`) | § 12; AR's script notes |
| 3 | The "in a failover cluster" banner on a node; time until shown; absent on a standalone server | `cluster_probe` (`service_state ClusSvc`) and the declared fact `cluster_member` (305ed05, a4e53c8: facts set only by an ok result, fact queries every 3600 s) on real servers | § 12 |
| 4 | **[S4-07]** Seed picker (members first), preview (name, functional level, quorum, nodes matched by name), apply | `MSCluster_Cluster` reads through a real seed; matching by name only (S4-06 / 3aa257a); owner item 14 (existing nodes linked, nothing duplicated) | § 12; IT.9.9-5 (functional level values) |
| 5 | Nodes, roles + owner node, resources (witness), networks / interfaces, disks / CSV vs Failover Cluster Manager | the template's classes and properties (7bb27a6: `MSCluster_Node` / `ResourceGroup` / `Resource` / `Network` / `NetworkInterface` / `DiskPartition`, the state value maps) on a real version; **IT.9.9-2** CSV redirected state (`csv_state` `ok` or `not_present`) | template `verified` per query (the owner's version only); § 12 |
| 6 | Role sensors for non-VM roles; VM roles in the view and the rollup | owner item 16 default on real data; the owner's opinion feeds item 16 | infra-pending-owner item 16 |
| 7 | Optional: a role moved by the admin → "moved from A to B" event | `track: event` on `OwnerNode` on real data | § 12 |
| 8 | Optional: a node paused (drain) and resumed | node state value map (paused → warning) and owner item 17's default (no follow window) | infra-pending-owner item 17 |
| 9 | Optional **[S4-07 for the card and order]**: WinRM stopped on the serving node → collection continues via the next node; order edited; node back after the retry time | collection through nodes with one node down (7a5c911): immediate move to the next node, runtime rules 1–3 (in-memory retry clock, no back-off counting from cluster passes) | architecture IT.9.1; § 12 |
| 10 | Cluster events in the event list with the node name vs Event Viewer (System, source FailoverClustering); an important event seen only in Cluster Events? | `each_node` `event_log` with per-node cursors; **IT.9.9-3** whether the significant operational events reach the System log; owner item 15 (yellow) | IT.9.9-3; § 12 |
| 11 | Node privilege checks: `read_only`, no cluster note. Optional, test cluster only: `-Full` granted → `excess` "cluster full access", blocked; accept / withdraw; restored to `-ReadOnly` | **IT.9.9-4** (2b6485c): the security-descriptor property name (`Security_Descriptor`, then `SecurityDescriptor`), whether a read-only cluster user may read it (note `cluster_access_unknown` otherwise), and the full-access mask (`CLUSAPI_CHANGE_ACCESS` 0x2 or GENERIC_ALL / GENERIC_WRITE) on a real cluster | architecture IT.9.5 / IT.9.9-4 |
| 12 | Optional **[S4-07]**, test cluster only: a node added → one notice, nothing created (item 14); a node evicted → marked, kept, unlink | node notices / `created_nodes` (3aa257a) on real data | § 12 |
| 13 | `netmon infra-capture` on the cluster binding, checked by the owner, sent | S4-Q4 on real per-node answers; consistent placeholders across nodes; the security descriptor dropped | `tests/sim/winrm/cluster` (a recorded fixture) |
| 14 | Connection test of the WinRM profile against the **cluster name** | **IT.9.9-1** Kerberos to the cluster name object (expected to fail at `auth`) | IT.9.9-1 |
| 15 | Undo | environment back; unbind choices only for created devices | — |

**Open technical questions of IT.9.9 — where this stop answers them.**
1. Kerberos to the cluster name — step 14.
2. CSV redirected state properties — step 5.5.
3. Operational events mirrored in System — step 10.4.
4. Security-descriptor property name and readability, and the full-access mask — step 11.
5. `ClusterFunctionalLevel` values — step 4.3 (the owner's version only; other values stay open).

**What QA does with the form.** The same as the S3 round:
- ✓: the claim becomes "verified on Windows Server <version> failover cluster (owner's stop, <date>)";
- ✗: a defect with the step number;
- "—": the item stays open with the reason. **[S4-07]** steps not done because the API was missing are repeated once
  S4-07 lands.

**Not asked of the owner, on purpose:**
- any password (S4 needs none);
- WinRM to the cluster name for collection;
- cluster changes outside a test cluster or a maintenance slot (evicting / adding nodes, pausing, `-Full` access);
- the `--keep-free-text` capture option.
