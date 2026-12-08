# Release notes — My operations

**What was missing.** Long actions ran out of sight. A discovery scan, applying a template, a bulk change to
thousands of sensors, moving a large part of the tree or exporting the audit log either held the screen until it
ended or ran somewhere in the background with no single place to see whether it was still running, how far it
had got, or what it changed. Some large actions ran in a loop inside the browser and stopped when the tab was
closed; others had fixed size ceilings.

**What changes.**

- **My operations.** A new button with an activity icon in the top bar, always visible, with a counter of your
  running operations. It opens a panel (a sheet on a phone) listing every long operation you started:
  running ones with live progress and **Cancel** where the operation supports it, and finished ones with their
  result (succeeded, finished with problems, failed, cancelled, stopped by a server restart), a link to the
  result, the items that failed, and **Run again**. The full list is on the **History** page.
- **Large actions run on the server.** Bulk sensor actions (impact, severity, noise, pause/resume, delete,
  edit), tree moves, applying a template, adding interfaces and disks, the existing-problems action of an alert
  rule, turning many event rules on or off, and importing discovery results now run as server-side operations. Closing the tab no longer stops them.
  The dialog shows the operation to its end and offers **Continue in background**. A tree move is all or
  nothing. Unknown items are refused before anything starts.
- **Background exports.** The audit log, configuration backups, the assistant history and a device's ports
  list (CSV) can be exported in the background, at any size. Small exports still download at once; the button always offers the
  background option and remembers your choice. A finished export appears in the panel and in a notification,
  and its file is kept for 72 hours.
- **Notifications on completion.** By default every operation you started shows a short notification when it
  ends, except on the operation's own screen. This is a preference in your account.
- **Scheduled runs.** Scheduled discovery profiles and scheduled reports can also be shown in the panel of the
  user who set them up. This is off by default (account preference).
- **The old fixed ceilings are now settings.** Every limit has a setting with a documented reason. Above a
  limit the old direct endpoints answer with the limit and the operation kind to use instead; nothing is
  dropped silently.

**What changes on upgrade — please read.**

- **More discovery scans are kept.** `discovery_keep_scans` is now **200** (1.8.1 kept 20). After the upgrade
  the server keeps up to 200 scans, so the "Open result" links of finished scans stay valid for about 30 days of
  typical scanning. Lower the setting to return to the old behaviour.
- **A per-user limit on running operations.** One user can have at most **20** operations queued or running at
  the same time (`operations_active_max_per_user`, 0 turns the limit off). A 21st start is refused with a clear
  message until one ends. It applies to every user, administrators included.
- Operations older than **30 days** are removed from the history (`operations_retention_days`).
- Export files are stored under the data directory in `exports/` (owner-only permissions) and are excluded from
  backups. The server refuses a new export when the disk is short of space (`exports_min_free_mb`, default
  1 GB) or the exports already take 5 GB (`exports_max_total_mb`), and says so.
- An operation that was running when the server stopped is marked **Stopped by a server restart**. It is not
  resumed by itself; **Run again** repeats it with the same input.
- The open-screen connection limit from 1.8.1 is unchanged: `ws_queue_max_frames` stays 10 000 (see the
  release notes on open screens during large outages, included in this release).

**New settings** (Settings → Operations, or `PUT /api/settings`; defaults suit most sites):
`operations_retention_days` 30, `operations_active_max_per_user` 20, `operations_failure_details_max` 1000,
`operations_result_details_max` 10 000, `sensor_bulk_sync_max` 1000, `tree_move_sync_max_devices` 5000,
`tree_move_sync_max_groups` 1000, `discovery_import_sync_max_items` 256, `discovery_keep_scans` 200,
`existing_problems_notify_max` 10 000, `audit_export_direct_max_rows` 100 000,
`config_export_direct_max_devices` 2000 (1–10 000: the direct ZIP is built in memory; tested to 10 000
devices at ~75 KB each, peak +1 GB and 12 s to the first byte; for more devices use the background export; it is
the only setting for this limit: the network line's `config_export_max_devices` was folded into it),
`assistant_export_direct_max_rows` 5000,
`exports_assistant_max_rows` 100 000, `exports_assistant_timeout_s` 300, `exports_retention_hours` 72,
`exports_max_total_mb` 5120, `exports_min_free_mb` 1024, `exports_concurrency` 2, and the tuning values
`operations_flush_interval_s` 2, `operations_frame_interval_ms` 500, `operations_sensor_batch_size` 1000.

**Compatibility.** The existing endpoints keep working with the same answers below their limits. Each user sees
only their own operations; another user's operation answers "not found". Parameters, failures and export files
never contain passwords, community strings or keys.

---

## בקצרה (עברית)

**הפעולות שלי.** בסרגל העליון יש כפתור חדש עם סמל פעילות, ועליו מונה הפעולות הרצות. הכפתור פותח חלונית (בטלפון היא נפתחת מלמטה) שמציגה כל פעולה ארוכה שהתחלת: פעולות שרצות עם התקדמות חיה ואפשרות ביטול, ופעולות שהסתיימו עם התוצאה, קישור אליה, הפריטים שנכשלו והפעלה מחדש. ההיסטוריה המלאה נמצאת בעמוד **היסטוריה**.

**פעולות גדולות רצות עכשיו בשרת.** זה כולל פעולות על הרבה חיישנים בבת אחת, העברות בעץ, החלת תבנית, הוספת ממשקים ודיסקים, טיפול בבעיות קיימות וייבוא תוצאות גילוי. סגירת הדפדפן כבר לא עוצרת אותן. ייצוא יכול לרוץ ברקע בכל גודל, והקובץ נשמר 72 שעות. כל תקרה קבועה הפכה להגדרה.

**מה משתנה בשדרוג:**
- נשמרות עכשיו עד 200 סריקות גילוי (ב-1.8.1 נשמרו 20).
- למשתמש אחד יכולות לרוץ במקביל עד 20 פעולות. ההגבלה חלה על כל המשתמשים, ואפשר לכבות אותה עם הערך 0.
- ההיסטוריה נשמרת 30 יום.
- פעולה שרצה בזמן הפעלה מחדש של השרת מסומנת ככזו שנעצרה, ואפשר להפעיל אותה מחדש.

**העדפות בחשבון:** התראה בסיום כל פעולה פועלת כברירת מחדל. הצגת הרצות מתוזמנות כבויה כברירת מחדל.
