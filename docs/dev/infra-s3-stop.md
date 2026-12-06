# [infra-S3] Real-environment stop — Windows servers over WinRM (task S3-Q3)

Draft by QA, 2026-12-04, written against the S3 build as tested on the WS-Man simulator (`tests/sim/winrm`,
synthetic fixtures 2012 R2 / 2016 / 2019 / 2022 / 2025 / Windows 11) and the KDC simulator (`tests/sim/kdc`).
Basis: infra-monitoring.md § 11 (the S3 row), architecture § IT.8 and its open technical questions IT.8.13-1…6, the
plan `docs/dev/infra-s3-plan.md` (S3-Q3). The results go into infra-monitoring.md § 12 (the verification register)
and into the template / contract marks (`verified: true` only for the Windows versions the owner actually has, only
for what passed).

Part A is the owner's script and result form (Hebrew). Part B is the same steps in English for the team, with what
each step proves and where QA records it. The step numbers are the same in both parts.

**Ground rules (both parts)**
- **No password is ever pasted anywhere**: not into this form, a chat, an e-mail, a ticket, a screenshot or a
  command line. The Windows account's password is typed **only** into NetworkMonitor's credential form (it is stored
  sealed and never shown again), and in step 12 only into the AD import's password field. If a step seems to need a
  password elsewhere, stop and ask QA.
- NetworkMonitor never changes anything on the Windows servers (owner rule 3): it only reads (WS-Man `Identify`,
  `Enumerate`, `Pull`, `Release` and a fixed list of read-only registry calls). Everything that changes something —
  creating the account, the group memberships and WMI permissions (the GPO steps), stopping a test service, adding
  the account to Administrators for the optional step 11 — is done **by the owner's administrator, by hand**, only on
  servers and services the owner chooses as safe, and is undone at the end (step 14).
- A step that is not safe in the owner's environment is skipped and marked "not done" with the reason — that is a
  valid result; it stays an open item, it is not a failure.
- Screenshots: only of NetworkMonitor and of Windows' own tools (Task Manager, Disk Management, Services, Event
  Viewer); crop out anything confidential. Server names may be replaced by "server-1", "server-2" in the form.
- The capture file of step 13 is made safe by default (names, addresses, SIDs and event messages replaced). It is
  handed to QA only after the owner has looked at it.

---

## Part A — לבעלים: תסריט הבדיקה וטופס התוצאות (עברית)

**מה צריך לפני שמתחילים**
- גרסת NetworkMonitor שקיבלת מהצוות לבדיקה, על **בסיס נתונים לבדיקה בלבד** (לא על המערכת הפעילה; ראו
  docs/dev/infra-team.md, „Migrations”).
- מנהל מערכת של הדומיין (אתה או מי שאתה ממנה) לצעדים שמסומנים „אצל המנהל”: יצירת משתמש, קבוצות, GPO.
- לבחור מראש:
  1. **1 עד 3 שרתי Windows לבדיקה** בדומיין (רצוי גרסאות שונות, למשל 2016 / 2019 / 2022 / 2025). כתבו לעצמכם את
     השם המלא של כל שרת (FQDN), למשל `srv01.corp.example`.
  2. על אחד מהם — **שירות לא חשוב** שמוגדר להפעלה אוטומטית ושמותר לעצור לכמה דקות (לא שירות של ייצור). אם אין
     כזה — מדלגים על צעד 8.
  3. אם רוצים את הצעד האופציונלי 11 — שרת בדיקה שמותר להוסיף בו את חשבון הבדיקה לקבוצת המנהלים המקומית לכמה דקות.
- בערך שעתיים (בלי הצעדים האופציונליים).

**סימון בטופס:** ✓ עבר · ✗ לא עבר (מה ראית) · — לא בוצע (למה).

### 1. משתמש דומיין ייעודי, בלי הרשאות מנהל (אצל המנהל)
1. ב-Active Directory Users and Computers: משתמש חדש, למשל `svc-netmon-read`. הסיסמה נשמרת אצלכם בלבד; היא
   תוקלד אחר כך **רק** בטופס של NetworkMonitor.
2. לוודא שהמשתמש **לא** חבר באף קבוצת מנהלים (Domain Admins, Administrators, Server Operators, Backup Operators).

### 2. הרשאות קריאה בלבד דרך GPO (אצל המנהל)
לפי המדריך `docs/setup/windows-read-access.he.md` (הצוות שולח אותו יחד עם הגרסה). בקצרה, על שרתי הבדיקה בלבד:
1. להוסיף את המשתמש לקבוצות המקומיות **Remote Management Users**, **Performance Monitor Users** ו-**Event Log
   Readers**.
2. לתת למשתמש הרשאת **קריאה** (Enable Account + Remote Enable) ב-WMI על `root\cimv2` ועל `root\default`.
3. לחכות שה-GPO יחול (או `gpupdate` על השרת — בידי המנהל).
לרשום: באיזה שרתים, ואם היה צעד במדריך שלא היה ברור.

### 3. בדיקה מקומית בשרת אחד — רק קריאה (אצל המנהל)
על **שרת אחד** מהבדיקה, ב-PowerShell **כמנהל**: להריץ את הסקריפט `Test-NetmonReadAccess.ps1` (מגיע עם הגרסה,
בתיקייה `deploy/windows-read-access`) עם שם המשתמש מצעד 1. הסקריפט **לא משנה דבר**; הוא רק מדפיס מה קיים ומה
חסר. לרשום מה הוא הדפיס (אפשר צילום מסך בלי שמות רגישים).

### 4. הפעלת התכונה ב-NetworkMonitor
הגדרות ‹ תכונות ‹ „תשתיות ולוחות מחוונים” ‹ **שרתים** ‹ להפעיל. מופיעים: סוג פרופיל החיבור „WinRM”, וב„גילוי”
הכניסה „ייבוא מ-Active Directory”.

### 5. פרטי התחברות ובדיקת חיבור (Kerberos)
1. הגדרות ‹ פרופילי חיבור ‹ הוספת פרופיל ‹ סוג **WinRM**: אימות **Kerberos**, שם משתמש בצורה
   `svc-netmon-read@CORP.EXAMPLE` (שם הדומיין באותיות גדולות), והסיסמה — **מקלידים רק כאן**. HTTPS (5986) הוא
   ברירת המחדל.
2. אם אישור ה-HTTPS של השרתים חתום על ידי רשות אישורים פנימית (CA): להדביק את אישור ה-CA (קובץ PEM ציבורי,
   לא סיסמה) בשדה המתאים. אם אין CA פנימי, „בדיקת חיבור” תציע לנעוץ את האישור של השרת. **לפני נעיצה — לפנות
   לצוות**: Windows מציג טביעת אצבע מסוג SHA-1, ו-NetworkMonitor מציג SHA-256, כך שהן לא אמורות להיות זהות.
3. **בדיקת חיבור** לכל שרת **בשם המלא (FQDN)** — לא בכתובת IP (Kerberos צריך את השם). לרשום לכל שרת: אילו
   שלבים עברו (resolve / connect / tls / auth / identify / query / privileges), מה מוצג בשורת מערכת ההפעלה (שם
   וגרסה), ומה מוצג ב„הרשאות החשבון” (קריאה בלבד / יותר מקריאה / לא ניתן היה לקרוא).
4. אם שלב נכשל: לרשום את **הודעת השגיאה כפי שהיא** (בלי סיסמה, היא לא מופיעה שם).

### 6. שיוך התבנית „שרת Windows” (1–3 שרתים)
1. לכל שרת: הוספת התקן (שם המחשב, הכתובת = ה-FQDN), סוג תשתית „שרת”, עם פרופיל החיבור מצעד 5.
2. בדף ההתקן ‹ תבניות ‹ שיוך **שרת Windows** ‹ תצוגה מקדימה. לרשום: הגרסה שזוהתה (למשל 10.0.20348), מצב
   התמיכה (נתמך / תמיכה מורחבת / מאמץ סביר), ההרשאות, ומספרי הכוננים / השירותים / כרטיסי הרשת.
3. לאשר. תוך דקה-שתיים מופיעים הנתונים: בראש הדף שורת השרת (מערכת הפעלה, זמן אתחול אחרון, האם ממתין לאתחול).

### 7. השוואת ערכים מול Windows (שרת אחד)
באותו רגע, בשרת עצמו (או מרחוק בכלי הרגיל שלכם):
1. **מעבד וזיכרון**: Task Manager ‹ Performance. מול החיישנים „מעבד” ו„זיכרון” ב-NetworkMonitor. הפרש של כמה אחוזים
   בגלל זמן הדגימה — תקין; פי 10 או פי 100 — לא.
2. **כוננים**: Disk Management (diskmgmt.msc). לכל כונן: גודל, מקום פנוי, אחוז מלא — מול לשונית התצוגות ‹ „כוננים”.
   אם יש **נקודת עיגון** (כונן שמחובר לתיקייה, בלי אות) — לבדוק שגם היא מופיעה.
3. **זמן אתחול**: Task Manager ‹ Performance ‹ CPU ‹ Up time, מול שורת השרת בראש הדף.

### 8. שירות שנעצר (רק השירות הלא חשוב שבחרתם)
1. בשרת: services.msc ‹ השירות ‹ **Stop** (בידיכם; NetworkMonitor לא עוצר ולא מפעיל שירותים).
2. ב-NetworkMonitor: חיישן השירות עובר ל„למטה” וחיישן „שירותים אוטומטיים שנעצרו” מראה את שמו. לרשום **כמה זמן**
   עבר עד שזה הופיע (צפוי: עד כ-2 דקות — מחזור איסוף אחד).
3. בשרת: **Start**. החיישן חוזר ל„למעלה” (שוב עד כ-2 דקות).

### 9. שגיאות ביומן האירועים
1. בדף השרת ‹ לשונית **יומנים**: מופיעות שגיאות מיומני System ו-Application מ-24 השעות האחרונות (אם היו).
2. לבחור שגיאה אחת ולהשוות ב-Event Viewer (eventvwr.msc ‹ Windows Logs ‹ System או Application): אותו זמן, אותו
   מקור (Source), אותו מספר אירוע (Event ID).
3. לנסות את המסננים „יומן” ו„מקור” בלשונית — הרשימה מתעדכנת.
4. לרשום: כמה זמן לוקח האיסוף של יומן גדול (מוצג בסטטוס האיסוף של השרת), אם השרת איטי באופן ניכר.

### 10. ממתין לאתחול (רק אם יש שרת כזה)
אם לאחד השרתים יש עדכונים שממתינים לאתחול: בכרטיס „שרת Windows” מופיע „ממתין להפעלה מחדש” עם הסיבה (Windows Update / רכיבי
מערכת / שינוי שמות קבצים). לרשום מה מוצג. **לא** לאתחל שרת בשביל הבדיקה.

### 11. חשבון עם הרשאות מנהל — חסימה, אישור, ביטול (אופציונלי, שרת בדיקה בלבד)
1. אצל המנהל: להוסיף את `svc-netmon-read` **לקבוצת Administrators המקומית** של שרת הבדיקה.
2. ב-NetworkMonitor, בכרטיס Windows של השרת ‹ „בדיקת ההרשאות עכשיו”: צפוי „יותר מהרשאות קריאה” עם הפירוט (הפירוט מוצג באנגלית, למשל
   `member of Administrators`), והאיסוף **נחסם** (רק בדיקת ההרשאות ממשיכה).
3. „לאשר את הסיכון…” ‹ האיסוף ממשיך; „לבטל את האישור…” ‹ נחסם שוב. שתי הפעולות ביומן הביקורת.
4. אצל המנהל: להוציא את המשתמש מ-Administrators ‹ שוב „בדיקת ההרשאות עכשיו”: צפוי „קריאה בלבד”, האיסוף ממשיך.

### 12. ייבוא מ-Active Directory — תצוגה מקדימה בלבד (אופציונלי)
1. גילוי ‹ „ייבוא מ-Active Directory”. בקר תחום: השם המלא של בקר תחום, LDAPS (636). פרופיל: מצעד 5. כשמתבקשת
   סיסמה — מקלידים אותה **רק בשדה הזה** (היא לא נשמרת).
2. לבחור **יחידה ארגונית אחת** (OU) עם שרתים, ‹ תצוגה מקדימה. להשוות את מספר המחשבים ל-Active Directory Users
   and Computers (בלי מחשבים מושבתים ובלי מחשבים שלא התחברו 90 יום).
3. **לא** לייבא, או לייבא לקבוצה לבדיקה בלבד ולמחוק אחר כך (צעד 14).

### 13. הרצת כלי הלכידה (בשביל הצוות)
על השרת של NetworkMonitor, בשורת הפקודה (מי שמתחזק את השרת):
`netmon infra-capture --binding <מספר השיוך> --out windows-capture.json`
(מספר השיוך מופיע בכתובת של דף השיוך). הקובץ שנוצר **כבר מוסתר**: שמות מחשבים, דומיינים ומשתמשים, כתובות,
SIDs ותוכן הודעות האירועים מוחלפים. לפתוח את הקובץ, לחפש בו את שם השרת ואת שם הדומיין שלכם — לא אמורים
להופיע. רק אחרי זה לשלוח לצוות. **לא** להשתמש באפשרות `--keep-free-text`.

### 14. החזרת המצב
1. אם עצרתם שירות — לוודא שהוא פועל.
2. אצל המנהל: להוציא את המשתמש מ-Administrators אם נשאר (צעד 11); את המשתמש, הקבוצות וה-GPO מצעדים 1–2 אפשר
   להשאיר (אם ממשיכים לנטר) או להסיר.
3. ב-NetworkMonitor: לבטל את השיוכים או להשאיר — לבחירתכם; אם ייבאתם לקבוצת בדיקה — למחוק אותה. אם מופיעה
   שגיאה — לרשום.

### טופס התוצאות

| צעד | מה בודקים | צפוי | תוצאה (✓ / ✗ / —) | מה ראית / למה לא בוצע |
|---|---|---|---|---|
| 1 | משתמש ייעודי בלי קבוצות מנהל | נוצר | | |
| 2 | קבוצות + WMI דרך GPO | הוחל על שרתי הבדיקה | | שרתים: |
| 3 | `Test-NetmonReadAccess.ps1` | מדפיס, לא משנה; לא חסר כלום | | מה הודפס: |
| 4 | הפעלת „שרתים” | WinRM ו„ייבוא מ-AD” מופיעים | | |
| 5 | בדיקת חיבור Kerberos ב-FQDN | כל השלבים עברו | | שרת 1: __ · שרת 2: __ · שרת 3: __ |
| 5 | הרשאות בבדיקת החיבור | „קריאה בלבד” | | |
| 6 | תצוגה מקדימה ושיוך | גרסה ומצב תמיכה נכונים | | גרסאות: __ / __ / __ |
| 7.1 | CPU / זיכרון | קרובים ל-Task Manager | | NM __ / TM __ |
| 7.2 | כוננים כולל נקודת עיגון | זהים ל-Disk Management | | |
| 7.3 | זמן אתחול | זהה | | |
| 8 | שירות נעצר והופעל | „למטה” ואז „למעלה”, עד כ-2 דקות | | כמה זמן: |
| 9 | שגיאות ביומנים, מסננים | זהות ל-Event Viewer | | |
| 9.4 | זמן איסוף יומן גדול | — | | |
| 10 | ממתין לאתחול | מוצג עם סיבה (אם יש) | | |
| 11 | מנהל מקומי: חסימה, אישור, ביטול | כמתואר | | |
| 12 | ייבוא מ-AD: תצוגה מקדימה | מספר המחשבים זהה | | |
| 13 | קובץ לכידה | אין בו שמות / כתובות שלכם | | |
| 14 | החזרת המצב | הכול הוחזר, בלי שגיאה | | |

---

## Part B — the same steps in English (team), what each proves, where it is recorded

| Step | Owner action (summary of Part A) | Proves / answers | Recorded in |
|---|---|---|---|
| 1 | Domain user `svc-netmon-read`, in no admin group | the account shape the guide asks for | — |
| 2 | GPO steps of `docs/setup/windows-read-access.md` on the test servers only: Remote Management Users, Performance Monitor Users, Event Log Readers, WMI namespace read (Enable Account + Remote Enable) on `root\cimv2` and `root\default` | that the guide's grants are enough for every `windows_server` query (the `grant_text` of the six kinds, IT.8.4) | § 12 "Windows read-access grants" |
| 3 | `Test-NetmonReadAccess.ps1` on one server, read-only report | the AR check script on a real server (it changes nothing; its "missing" list is empty after step 2) | § 12; AR's script notes |
| 4 | Settings › Features › Servers ON | toggle, WinRM profile kind, Discovery entry on a real install | — |
| 5 | WinRM profile, auth Kerberos, `user@REALM`, password typed **only** in the form; CA PEM or pin; **Test connection** to each server's **FQDN**; record the steps, OS line and privilege report, and any failure text as shown | Kerberos on raw gssapi against a real KDC and HTTP SPN (IT.8.12: krb5-only SPNEGO, mutual auth, `MEMORY:` ccache), `Negotiate` chosen when both offered, the MS-WSMV encrypted framing **only if** the owner's servers have an HTTP listener and the protection `infra_winrm_https_only` is switched off for this step (else not tested — stays **unverified**); TLS verify / pin; `identify`; the privilege report on a non-admin domain account (`read_only`, method `check_access`) — part of **IT.8.13-1** | architecture IT.8.12 (framing, set_neg_mechs), § 12 |
| 6 | Server devices (FQDN), bind `windows_server`: preview (version, support status, privileges, set counts), apply; header strip | version probe (`Version`, `ProductType`, `Caption`) and the support table of IT.8.5 per real version; the `>=6.3` variant's classes present on each version (every query `ok` or `not_present`); time to first data | template `verified` marks per version (2016 / 2019 / 2022 / 2025 only as seen); § 12 |
| 7 | CPU / memory vs Task Manager; volumes (incl. a mount point) vs Disk Management; uptime vs Task Manager | perf_counter units (`PercentProcessorTime`, `AvailableMBytes`, commit) and `Win32_Volume` paths (`DeviceID` GUID key, mount-point `Name`), `LastBootUpTime` parsing | § 12; template `verified` per query |
| 8 | A non-critical automatic service stopped and started **by the owner**; time until NetworkMonitor shows it | `service_state` + the `services` set and the `auto_stopped` rollup on real data; the sensor shows the value observed now (lead ruling 2ced62a: the `track: event` confirmation delays only the attribute and its event), so a stop shows at the next collection (≤ 2 min with the 120 s interval) | § 12 |
| 9 | Logs tab: errors of System / Application in the last 24 h vs Event Viewer (time, source, event ID); log / source filters; collection time of a large log | `event_log` (`Win32_NTLogEvent`, cursor `{log, record}`, `TimeWritten`), vendor events with their fields; **IT.8.13-2** cost of `RecordNumber > N` on a large log (the query's duration in the collection status; if slow: interval up, `max_rows` down) | § 12; IT.8.13-2 answered |
| 10 | Pending reboot shown with its reason, only if a server has one (no reboot for the test) | `registry.pending_reboot` reads (Component Based Servicing `RebootPending`, Windows Update `RebootRequired`, `PendingFileRenameOperations`) on a real server | § 12 |
| 11 | Optional, a test server: the account added to local Administrators → *Check privileges now* → `excess` ("member of Administrators", note `uac_filtered` expected), blocked; accept → collects; withdraw → blocked (audited); removed again → `read_only` | **IT.8.13-1**: what `StdRegProv.CheckAccess` answers for a remote, UAC-filtered local admin token and whether the group-membership path catches it; block / accept / withdraw on real data. A domain-admin case (`CheckAccess` granted) is not asked of the owner — stays **unverified** unless the owner offers it | architecture IT.8.6 / IT.8.13-1 |
| 12 | Optional: AD import preview of one OU over LDAPS (password typed only in the import's field; no import, or into a test group) | ldap3 simple bind with the UPN over LDAPS to a real DC, paged search, the filter terms (disabled / stale / non-server), the counts vs ADUC | § 12; S3-10 notes |
| 13 | `netmon infra-capture --binding <id> --out windows-capture.json` on the NetworkMonitor server (no `--keep-free-text`); the owner checks the file for their names before sending it | S3-Q4 on real answers: the sanitiser on real computer / domain / account names and SIDs; the file becomes a simulator fixture (`tests/sim/winrm/server.py --capture`) after QA's review | `tests/sim/winrm` (a recorded fixture, marked so in its README) |
| 14 | Undo: service running, account out of Administrators, test group deleted; account / GPO kept or removed | environment back as before; unbind on real data | — |

**Open technical questions of IT.8.13 — where this stop answers them.**
1. `StdRegProv.CheckAccess` with the remote caller's token — steps 5 (non-admin) and 11 (local admin). The
   domain-admin case stays open unless the owner offers a step for it.
2. `Win32_NTLogEvent` cost on large logs — step 9.4.
3. Operational (crimson) channels are not in `Win32_NTLogEvent` — not a stop question; recorded for the S4 contract.
4. Whether `Identify` answers unauthenticated on default listeners — not asked of the owner (it would need a tool run
   against the servers); stays open for the discovery slice.
5. MIT krb5 re-reading the composed `krb5.conf` after a rewrite — tested against `tests/sim/kdc` (S3-07); on the stop
   only indirectly: step 5 works after the profile was saved (the composer wrote the realm).
6. `DelayedAutoStart` on `Win32_Service` per version — step 6 (the services query `ok` per version; on 2012 R2 it is
   retried without the property and says so) and step 8 (a delayed-start service is not counted).

**Timing (as built and tested on the simulator, for reading the owner's notes).**
- The first collection runs right after the bind; the header strip and the views fill within about a minute.
- A stopped service shows down at the next collection after the stop (lead ruling 2ced62a; the `State` attribute
  and its change event still wait for the confirming collection).
- The event-log sensors ("System log errors", "Application log errors") read 0 after a collection without a new
  error (`test_quiet_event_log_reads_zero_errors`). A grey "no data" on them in the owner's build is a defect to
  record at step 9.

**What QA does with the form.** For each step: ✓ → the matching claim becomes "verified on Windows Server <version>
(owner's stop, <date>)" in infra-monitoring.md § 12 and, where a template or contract carries a mark, that mark (only
the versions seen); ✗ → a defect with the step number and what was seen, and the claim stays unverified; "—" → the
item stays open in IT.8.13 with the reason. The capture file of step 13 replaces nothing by itself: QA reviews it,
adds it as a recorded fixture beside the synthetic ones, and reruns the S3 tests against it.

**Not asked of the owner, on purpose:** any password outside the credential form and the AD import's password field;
running scripts against the servers other than the read-only check script of step 3; enabling Basic authentication
or an HTTP listener on WinRM for the test; NTLM (`infra_ntlm_allowed` stays OFF); stopping production services;
rebooting a server; the `--keep-free-text` option of the capture tool.
