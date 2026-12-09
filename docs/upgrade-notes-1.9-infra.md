# Upgrade notes — infrastructure templates changed during the 1.9 release round

Infrastructure monitoring arrives in 1.9, so these notes matter only to installations that bound these templates during
the 1.9 test rounds. A binding is upgraded from its card ("a newer version is available"); nothing changes until then.

| Template | From → to | What an upgraded binding shows |
|---|---|---|
| `windows_failover_cluster` | 1 → 2 | The quorum sensor reads the nodes' votes; the witness comes from the resources. The channels `dynamic_quorum`, `witness_weight` and `functional_level` are no longer fed and **stay on the sensor with no value** (an upgrade never deletes a channel in 1.9). To drop them, delete the binding and bind again (this loses that binding's history). A removal step in the upgrade is planned for 1.9.1. |
| `windows_failover_cluster` | 2 → 3 | The views show the cluster's states as words (node Up / Paused, drain status, role Online / Offline and type, resource, network and interface states, network role; an undocumented value shows its number), the node's highest version as `12.6` instead of `786,438`, and the networks' subnet and mask. The Roles view shows each role's own state instead of the sensor status (which the cluster's core groups never had: "—"). The cluster's internal groups (type 124, "User Manager Group") are left out by default (`include_internal_roles` = off); an existing one becomes **missing**, and as the roles set alerts on missing roles **its sensor turns down** ("Instance no longer present") — set it to not monitored, delete its sensor, or turn the parameter on (which brings it back with its history). Nothing is deleted. |
| `windows_server` | 2 → 3 | Volumes without a drive letter or mount point (recovery, EFI, system reserved) are excluded by default (`include_volumes_without_letter` = off). Their existing instances become **missing** (a warning, per the set's missing policy; nothing is deleted). Turning the parameter on brings them back, named readably ("Recovery (614 MB)"), with their history. The cpu / memory queries wait 60 s instead of 30 s. |
| `netapp_ontap` | 2 → 4 | `takeover_check` reads `ha.takeover.state` on ONTAP before 9.14.1 (instead of failing). Cluster-scoped LIFs (no SVM) are kept, labelled by their name; SVM LIFs keep their label and key. |
| `exchange_endpoints` | 2 → 3 (1.9.1) | A new optional **Service name (HTTPS certificate)**, empty: with it empty, the checks and their values are exactly as before. Set it to the namespace the 443 certificate is issued to (e.g. `mail.example.com`) and OWA, EWS, autodiscover and the 443 certificate are checked under that name instead of failing "Hostname mismatch" (`docs/setup/exchange-read-access.md` § 3). The preview lists the "Answered" channels as changed: they now count only answers that passed (the same values for the checks without the name). |


## SQL Server read-access login: two more grants (no template change)

The `mssql_instance` "Agent jobs" set reads `msdb.dbo.sysjobs` and `msdb.dbo.sysjobhistory`. `SQLAgentReaderRole` does
not grant `SELECT` on these tables, so a login set up by the earlier guide gets `SQL error 229` on that set. In `msdb`,
run `GRANT SELECT ON [dbo].[sysjobs] TO [<login>];` and `GRANT SELECT ON [dbo].[sysjobhistory] TO [<login>];` (not on
Express). Nothing else changes: the template version, the bindings and the role stay as they are
(`docs/setup/sqlserver-read-access.md` § 3).

---

# הערות שדרוג — תבניות תשתית ששונו בסבב השחרור של 1.9

ניטור התשתית מגיע ב-1.9, ולכן ההערות רלוונטיות רק להתקנות ששייכו את התבניות האלה בסבבי הבדיקה של 1.9. שדרוג שיוך נעשה
מהכרטיס שלו ("גרסה חדשה זמינה"); עד אז שום דבר לא משתנה.

| תבנית | מ → ל | מה מציג שיוך משודרג |
|---|---|---|
| `windows_failover_cluster` | 1 → 2 | חיישן הקוורום קורא את הקולות של הצמתים; העד נקרא מהמשאבים. הערוצים `dynamic_quorum`, `witness_weight` ו-`functional_level` כבר לא מוזנים, ו**נשארים בחיישן ללא ערך** (שדרוג ב-1.9 אף פעם לא מוחק ערוץ). כדי להסיר אותם, מוחקים את השיוך ומשייכים מחדש (ההיסטוריה של השיוך הזה תאבד). שלב הסרה בשדרוג מתוכנן ל-1.9.1. |
| `windows_failover_cluster` | 2 → 3 | התצוגות מציגות את מצבי האשכול במילים (צומת פעיל / מושהה, מצב ריקון, תפקיד מקוון / לא מקוון וסוגו, מצבי משאבים, רשתות וממשקים, תפקיד הרשת; ערך שאינו מתועד מוצג כמספר), את הגרסה הגבוהה של הצומת כ-`12.6` במקום `786,438`, ואת הרשת והמסכה של רשתות האשכול. תצוגת התפקידים מציגה את המצב של כל תפקיד במקום מצב החיישן (שלקבוצות הליבה של האשכול אין: "—"). הקבוצות הפנימיות של האשכול (סוג 124, ‏"User Manager Group") מוחרגות כברירת מחדל (`include_internal_roles` כבוי); קבוצה קיימת הופכת **לחסרה**, ומכיוון שקבוצת התפקידים מתריעה על תפקיד חסר **החיישן שלה עובר למצב מושבת** ("Instance no longer present") — מסמנים אותה כלא מנוטרת, מוחקים את החיישן שלה, או מפעילים את הפרמטר (שמחזיר אותה עם ההיסטוריה). שום דבר לא נמחק. |
| `windows_server` | 2 → 3 | כרכים ללא אות כונן או נקודת עגינה (שחזור, EFI, שמור למערכת) מוחרגים כברירת מחדל (`include_volumes_without_letter` כבוי). המופעים הקיימים שלהם הופכים **לחסרים** (אזהרה, לפי מדיניות החוסר של הקבוצה; שום דבר לא נמחק). הפעלת הפרמטר מחזירה אותם, עם שם קריא ("Recovery (614 MB)") ועם ההיסטוריה. שאילתות ה-cpu / הזיכרון ממתינות 60 שניות במקום 30. |
| `netapp_ontap` | 2 → 4 | `takeover_check` קורא את `ha.takeover.state` ב-ONTAP לפני 9.14.1 (במקום להיכשל). ממשקי LIF ברמת האשכול (ללא SVM) נשמרים, בתווית לפי שמם; LIF של SVM שומרים את התווית והמפתח שלהם. |
| `exchange_endpoints` | 2 → 3 ‏(1.9.1) | שדה רשות חדש, **שם השירות (תעודת HTTPS)**, ריק: כשהוא ריק, הבדיקות והערכים שלהן בדיוק כמו קודם. כשמזינים בו את השם שאליו הונפקה תעודת ה-443 (למשל `mail.example.com`), ‏OWA,‏ EWS,‏ autodiscover ותעודת 443 נבדקים לפי השם הזה במקום להיכשל עם "Hostname mismatch" ‏(`docs/setup/exchange-read-access.he.md` סעיף 3). התצוגה המקדימה מציגה את ערוצי "ענה" כמשתנים: הם סופרים עכשיו רק תשובות תקינות (אותם ערכים בבדיקות בלי השם). |

## כניסת הקריאה של SQL Server: שתי הרשאות נוספות (ללא שינוי בתבנית)

קבוצת "משימות Agent" של `mssql_instance` קוראת את `msdb.dbo.sysjobs` ואת `msdb.dbo.sysjobhistory`. ‏`SQLAgentReaderRole`
לא נותן `SELECT` על הטבלאות האלה, ולכן כניסה שהוגדרה לפי המדריך הקודם מקבלת `SQL error 229` בקבוצה הזו. ב-`msdb`
מריצים `GRANT SELECT ON [dbo].[sysjobs] TO [<login>];` ו-`GRANT SELECT ON [dbo].[sysjobhistory] TO [<login>];` (לא
ב-Express). שום דבר אחר לא משתנה: גרסת התבנית, השיוכים והתפקיד נשארים כמו שהם
(`docs/setup/sqlserver-read-access.he.md` סעיף 3).
