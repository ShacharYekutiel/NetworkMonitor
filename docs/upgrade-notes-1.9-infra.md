# Upgrade notes — infrastructure templates changed during the 1.9 release round

Infrastructure monitoring arrives in 1.9, so these notes matter only to installations that bound these templates during
the 1.9 test rounds. A binding is upgraded from its card ("a newer version is available"); nothing changes until then.

| Template | From → to | What an upgraded binding shows |
|---|---|---|
| `windows_failover_cluster` | 1 → 2 | The quorum sensor reads the nodes' votes; the witness comes from the resources. The channels `dynamic_quorum`, `witness_weight` and `functional_level` are no longer fed and **stay on the sensor with no value** (an upgrade never deletes a channel in 1.9). To drop them, delete the binding and bind again (this loses that binding's history). A removal step in the upgrade is planned for 1.9.1. |
| `windows_server` | 2 → 3 | Volumes without a drive letter or mount point (recovery, EFI, system reserved) are excluded by default (`include_volumes_without_letter` = off). Their existing instances become **missing** (a warning, per the set's missing policy; nothing is deleted). Turning the parameter on brings them back, named readably ("Recovery (614 MB)"), with their history. The cpu / memory queries wait 60 s instead of 30 s. |
| `netapp_ontap` | 2 → 4 | `takeover_check` reads `ha.takeover.state` on ONTAP before 9.14.1 (instead of failing). Cluster-scoped LIFs (no SVM) are kept, labelled by their name; SVM LIFs keep their label and key. |

---

# הערות שדרוג — תבניות תשתית ששונו בסבב השחרור של 1.9

ניטור התשתית מגיע ב-1.9, ולכן ההערות רלוונטיות רק להתקנות ששייכו את התבניות האלה בסבבי הבדיקה של 1.9. שדרוג שיוך נעשה
מהכרטיס שלו ("גרסה חדשה זמינה"); עד אז שום דבר לא משתנה.

| תבנית | מ → ל | מה מציג שיוך משודרג |
|---|---|---|
| `windows_failover_cluster` | 1 → 2 | חיישן הקוורום קורא את הקולות של הצמתים; העד נקרא מהמשאבים. הערוצים `dynamic_quorum`, `witness_weight` ו-`functional_level` כבר לא מוזנים, ו**נשארים בחיישן ללא ערך** (שדרוג ב-1.9 אף פעם לא מוחק ערוץ). כדי להסיר אותם, מוחקים את השיוך ומשייכים מחדש (ההיסטוריה של השיוך הזה תאבד). שלב הסרה בשדרוג מתוכנן ל-1.9.1. |
| `windows_server` | 2 → 3 | כרכים ללא אות כונן או נקודת עגינה (שחזור, EFI, שמור למערכת) מוחרגים כברירת מחדל (`include_volumes_without_letter` כבוי). המופעים הקיימים שלהם הופכים **לחסרים** (אזהרה, לפי מדיניות החוסר של הקבוצה; שום דבר לא נמחק). הפעלת הפרמטר מחזירה אותם, עם שם קריא ("Recovery (614 MB)") ועם ההיסטוריה. שאילתות ה-cpu / הזיכרון ממתינות 60 שניות במקום 30. |
| `netapp_ontap` | 2 → 4 | `takeover_check` קורא את `ha.takeover.state` ב-ONTAP לפני 9.14.1 (במקום להיכשל). ממשקי LIF ברמת האשכול (ללא SVM) נשמרים, בתווית לפי שמם; LIF של SVM שומרים את התווית והמפתח שלהם. |
