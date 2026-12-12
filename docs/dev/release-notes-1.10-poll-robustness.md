Merged into docs/release-notes-1.10.md

# NetworkMonitor 1.10.0: poll robustness (owner item ש7) — release-notes text

> Draft text for the 1.10.0 release notes (`docs/release-notes-1.10.md`), to be merged by the coordinator. Detail:
> [architecture.md § 20](../architecture.md#poll-robustness-1-10), [api.md § Poll robustness](../api.md#poll-robustness-1-10),
> [data-model.md § Poll robustness](../data-model.md#poll-robustness-settings). No migration.

## English

### Monitoring keeps running when the database holds a lock (protection, ON)

A check whose result could not be written because another database transaction held a lock (for example a
transaction left open, or a large delete that hung) used to wait without end. The sensor then stopped being checked,
and the only sign was an old *Last check* time.

- **A blocked write now gives up** after 5 seconds of waiting for a lock (setting `poll_write_lock_timeout_ms`) or
  30 seconds per statement (`poll_write_statement_timeout_s`). Nothing of that one check is stored, a warning is
  logged with the sensor and the setting, the event is counted, and the sensor runs again at its next time. *Run
  check now* answers "The check ran, but its result could not be saved because the sensor is locked by another
  database change. Try again shortly." Turn the protection off with `poll_write_timeouts_enabled` (the write then
  waits as before).
- **A check that does not finish** (running longer than its timeout plus 60 seconds, `poll_stuck_margin_s`) is
  logged once as a warning, with one more line when it ends. Admins see such checks, and results not saved in the
  last 5 minutes, in the monitoring-load banner. Turn this off with `poll_stuck_watch_enabled`.
- **"Stuck" sensors.** A sensor that has not been checked for 3 of its intervals (`sensor_stuck_intervals`; 0 turns
  it off) shows a clock symbol and the word **Stuck** next to its status, in the sensor list and on the sensor page.
  Its status itself does not change, and it is not an alert. Paused sensors, sensors of disabled devices and sensors
  that have not run yet are never shown as stuck. The API adds `stuck: true` and `stuck_since` to such a sensor only.

- **A lost result is shown.** When a check's result could not be saved, the event log gets one entry, for example
  "The result of a check of Ping on core-sw could not be saved: the database was busy (lock wait over 5000 ms). The
  sensor will run again at its next time." (at most one per sensor per hour; it is not an alert), and the sensor's
  page shows **Last result not saved** until the next result is saved.

With the defaults, nothing changes on a healthy system.

### UI texts (en)

| Where | Text |
|---|---|
| Status marker (sensor list, sensor page) | **Stuck** (clock symbol) |
| Its explanation (tooltip / screen reader) | Stuck: not checked as scheduled since {time}. The status shown may be out of date. |
| Explanation without a time | This sensor has not been checked as scheduled for several of its intervals. The status shown may be out of date. |
| Sensor page marker | **Last result not saved** (warning symbol) |
| Its explanation | Last result not saved: the check at {time} ran, but its result could not be saved because the database was busy. The sensor runs again at its next time. |
| Event log entry | The result of a check of {sensor} on {device} could not be saved: the database was busy (lock wait over {n} ms). The sensor will run again at its next time. |
| *Run check now* error | The check ran, but its result could not be saved because the sensor is locked by another database change. Try again shortly. |
| Load banner title (only stuck checks) | Some checks are not finishing |
| Load banner | 1 check has been running much longer than its timeout / {n} checks have been running much longer than their timeout |
| Load banner | 1 check result was not saved in the last 5 minutes (database lock) / {n} check results were not saved in the last 5 minutes (database lock) |
| Load banner button | Show the check / Show the {n} checks |
| Load banner list row | running {s} s (timeout and margin {limit} s) |

## עברית

### הניטור ממשיך לרוץ גם כשמסד הנתונים מחזיק נעילה (הגנה, פעילה)

בדיקה שלא ניתן היה לכתוב את התוצאה שלה, כי טרנזקציה אחרת במסד הנתונים החזיקה נעילה (למשל טרנזקציה שנשארה פתוחה,
או מחיקה גדולה שנתקעה), חיכתה בלי סוף. החיישן הפסיק להיבדק, והסימן היחיד היה זמן *בדיקה אחרונה* ישן.

- **כתיבה חסומה מוותרת עכשיו** אחרי 5 שניות של המתנה לנעילה (ההגדרה `poll_write_lock_timeout_ms`) או 30 שניות לכל
  פקודה (`poll_write_statement_timeout_s`). דבר מאותה בדיקה אחת לא נשמר, נרשמת אזהרה ביומן עם החיישן וההגדרה,
  המקרה נספר, והחיישן רץ שוב בזמן הבא שלו. *הרצת בדיקה עכשיו* עונה "הבדיקה רצה, אבל לא ניתן היה לשמור את התוצאה כי
  החיישן נעול על ידי שינוי אחר במסד הנתונים. נסו שוב בעוד רגע." אפשר לכבות את ההגנה עם `poll_write_timeouts_enabled`
  (הכתיבה תחכה כמו קודם).
- **בדיקה שאינה מסתיימת** (רצה יותר מהזמן הקצוב שלה ועוד 60 שניות, `poll_stuck_margin_s`) נרשמת פעם אחת כאזהרה,
  ועוד שורה אחת כשהיא מסתיימת. מנהלים רואים בדיקות כאלה, ותוצאות שלא נשמרו ב-5 הדקות האחרונות, בפס עומס הניטור.
  אפשר לכבות עם `poll_stuck_watch_enabled`.
- **חיישנים "תקועים".** חיישן שלא נבדק במשך 3 מרווחי בדיקה שלו (`sensor_stuck_intervals`; 0 מכבה) מציג סמל שעון
  והמילה **תקוע** ליד הסטטוס שלו, ברשימת החיישנים ובדף החיישן. הסטטוס עצמו לא משתנה, וזו אינה התראה. חיישן מושהה,
  חיישן של מכשיר מושבת וחיישן שעוד לא רץ לעולם אינם מוצגים כתקועים. ה-API מוסיף `stuck: true` ו-`stuck_since` רק
  לחיישן כזה.

- **תוצאה שאבדה מוצגת.** כשלא ניתן היה לשמור תוצאה של בדיקה, נרשמת רשומה אחת ביומן האירועים (לכל היותר אחת לחיישן
  בשעה; זו אינה התראה; טקסט הרשומה באנגלית, כמו שאר אירועי המערכת), ודף החיישן מציג **התוצאה האחרונה לא נשמרה** עד
  שהתוצאה הבאה נשמרת.

בברירות המחדל, דבר אינו משתנה במערכת תקינה.

### טקסטי ממשק (he)

| איפה | טקסט |
|---|---|
| סימון סטטוס (רשימת חיישנים, דף חיישן) | **תקוע** (סמל שעון) |
| ההסבר (חלונית / קורא מסך) | תקוע: לא נבדק כמתוכנן מאז {time}. ייתכן שהסטטוס המוצג אינו עדכני. |
| הסבר בלי זמן | החיישן לא נבדק כמתוכנן במשך כמה מרווחי בדיקה. ייתכן שהסטטוס המוצג אינו עדכני. |
| סימון בדף החיישן | **התוצאה האחרונה לא נשמרה** (סמל אזהרה) |
| ההסבר | התוצאה האחרונה לא נשמרה: הבדיקה ב-{time} רצה, אבל לא ניתן היה לשמור את התוצאה כי מסד הנתונים היה עסוק. החיישן ירוץ שוב בזמן הבא שלו. |
| שגיאת *הרצת בדיקה עכשיו* | הבדיקה רצה, אבל לא ניתן היה לשמור את התוצאה כי החיישן נעול על ידי שינוי אחר במסד הנתונים. נסו שוב בעוד רגע. |
| כותרת פס העומס (רק בדיקות תקועות) | חלק מהבדיקות אינן מסתיימות |
| פס העומס | בדיקה אחת רצה הרבה יותר מהזמן הקצוב שלה / שתי בדיקות רצות הרבה יותר מהזמן הקצוב שלהן / {n} בדיקות רצות הרבה יותר מהזמן הקצוב שלהן |
| פס העומס | תוצאת בדיקה אחת לא נשמרה ב-5 הדקות האחרונות (נעילה במסד הנתונים) / שתי תוצאות בדיקה… / {n} תוצאות בדיקה לא נשמרו ב-5 הדקות האחרונות (נעילה במסד הנתונים) |
| כפתור בפס העומס | הצגת הבדיקה / הצגת שתי הבדיקות / הצגת {n} הבדיקות |
| שורה ברשימה | רצה {s} שניות (זמן קצוב ומרווח {limit} שניות) |
