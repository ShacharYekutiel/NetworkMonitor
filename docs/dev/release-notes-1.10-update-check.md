Merged into docs/release-notes-1.10.md

# Release notes text: new-version check (1.10.0, owner item 8)

Contract: [api.md § [update-check]](../api.md#update-check), [data-model § [update-check]](../data-model.md#update-check),
[architecture § 20](../architecture.md#update-check).

## English

**New versions (off by default).** Settings → General → New versions can tell administrators when a newer
NetworkMonitor version is published. While the switch is off, the server sends nothing anywhere to learn about
versions. When it is on, the server reads the latest release once a day (the interval can be longer) through the same
proxy, certificate and outbound-address rules as the other outbound connections. The request carries nothing about the
installation: no version, no server name, no identifier. The versions are compared on the server.

Administrators then see "Version X is available" at the top of the screen, with what changed, whether the release
includes a security fix, and a link to the release notes. Nothing is installed or downloaded. "Dismiss" hides the notice
for that version only (saved in the account); a later version shows it again. Viewers never see it.

A check that fails stays quiet: the settings card shows the reason in plain language (name not resolved, certificate not
trusted, proxy, timeout, HTTP status, not a release document). No event, alert or notification is written. For a network
without Internet access, set the release address to an internal https mirror of the same document.

Upgrade: nothing to do. The switch is off after the upgrade, and every existing screen and API answer is unchanged.

## עברית

**גרסאות חדשות (כבוי כברירת מחדל).** בהגדרות ← כללי ← גרסאות חדשות אפשר לבקש מ-NetworkMonitor להודיע למנהלי המערכת
כשמתפרסמת גרסה חדשה יותר. כל עוד המתג כבוי, השרת לא שולח שום דבר לשום מקום כדי לברר על גרסאות. כשהמתג פועל, השרת קורא
את הגרסה האחרונה שפורסמה פעם ביום (אפשר להאריך את המרווח). הבקשה עוברת דרך אותם כללי proxy, תעודות וכתובות יוצאות כמו
שאר החיבורים היוצאים. הבקשה לא נושאת שום מידע על ההתקנה: לא גרסה, לא שם שרת ולא מזהה. ההשוואה בין הגרסאות נעשית בשרת.

מנהלי המערכת רואים אז בראש המסך "גרסה X זמינה", עם מה השתנה, האם הגרסה כוללת תיקון אבטחה וקישור להערות הגרסה. שום דבר
לא מותקן ולא מורד. "סגירה" מסתירה את ההודעה לגרסה הזו בלבד (נשמר בחשבון); גרסה מאוחרת יותר תציג אותה שוב. משתמשי צפייה
לא רואים אותה.

בדיקה שנכשלת נשארת שקטה: כרטיס ההגדרות מציג את הסיבה בשפה פשוטה (השם לא תורגם, התעודה לא מהימנה, proxy, זמן תגובה,
סטטוס HTTP, התשובה אינה מסמך גרסה). לא נכתבים אירוע, התראה או הודעה. ברשת ללא גישה לאינטרנט אפשר להגדיר את כתובת
הגרסאות למראה פנימית ב-https של אותו מסמך.

שדרוג: אין צורך לעשות דבר. המתג כבוי אחרי השדרוג, וכל מסך ותשובת API קיימים לא משתנים.

## UI labels

| Place | English | עברית |
|---|---|---|
| Card title (Settings → General) | New versions | גרסאות חדשות |
| Switch | Check for new versions | בדיקת גרסאות חדשות |
| Interval | Check every (hours) | בדיקה כל (שעות) |
| Address | Release address | כתובת הגרסאות |
| Status (off) | Off: no check is made. | כבוי: לא מתבצעת בדיקה. |
| Status (failed) | The last check ({time}) did not succeed: {cause} | הבדיקה האחרונה ({time}) לא הצליחה: {cause} |
| Status (newer) | Checked {time}: version {version} is available (this server runs {current}). | נבדק {time}: גרסה {version} זמינה (בשרת הזה פועלת {current}). |
| Status (current) | Checked {time}: this server runs the latest version ({current}). | נבדק {time}: בשרת הזה פועלת הגרסה העדכנית ({current}). |
| Banner | Version {version} is available | גרסה {version} זמינה |
| Banner, security | Includes a security fix | כוללת תיקון אבטחה |
| Banner, notes toggle | What changed / Hide changes | מה השתנה / הסתרת השינויים |
| Banner, link | Release notes | הערות הגרסה |
| Banner, dismiss | Dismiss | סגירה |

Settings with their defaults and reasons:

| Setting | Default | Reason |
|---|---|---|
| `update_check_enabled` | off | no outbound request of any kind until an admin turns it on |
| `update_check_interval_h` | 24 (24–720) | once a day at most is polite to the release server; releases come weeks apart |
| `update_check_url` | the project's public release (`api.github.com/repos/shacharyekutiel/networkmonitor/releases/latest`) | the release the native installers already download from; overridable with an internal https mirror for air-gapped networks |
