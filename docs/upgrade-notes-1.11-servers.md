# Upgrade notes — 1.11 server and hardware collectors (stage E)

1.11 adds four read-only collectors: **Hyper-V** (over WinRM), **Linux** (over SSH), **Redfish** (HTTPS GET) and
**IPMI** (read commands). **No migration and nothing changes on upgrade**: every new switch is OFF, so screens, APIs
and collection are exactly as before until an administrator turns one on. Contract: `docs/api.md` and
`docs/data-model.md` § "[1.11 stage E]".

## Turning a collector on

Settings › Features › Dashboards, cloud and server collectors: turn on **Server and hardware collectors**, then the collector
you need under it. Then link its template to the device (device kind: hypervisor for Hyper-V, server or VM for
Linux, BMC for Redfish and IPMI) and give the device a credential:

- **Hyper-V**: a WinRM credential with read access to the WMI namespace `root/virtualization/v2` (granted to
  *Hyper-V Administrators*, or as a namespace permission) and *Performance Monitor Users* for the counters. Not
  checked against a real Hyper-V host in this build (simulator only).
- **Linux**: the device's SSH credential (the same one config backup uses): a key (recommended) or a password. The
  account needs no sudo; every command only reads `/proc`, `/etc/os-release`, `df` and `systemctl list-units`. The
  host key is pinned on first use and a changed key is refused (accept the new key on the device page or on Config backups).
- **Redfish**: an HTTPS API credential with the *ReadOnly* role.
- **IPMI**: a new IPMI credential (user at privilege level *User*, cipher suite 17 unless the BMC is older). IPMI's
  security is weaker than Redfish's: prefer Redfish where the BMC offers it.

## Package: ipmitool

The IPMI collector has two clients that run the same read commands and give the same answers: `ipmitool` and a
built-in one (pyghmi, a Python dependency installed with NetworkMonitor). The setting `infra_ipmi_backend` chooses:
`auto` (the default) uses `ipmitool` when it is installed and the built-in client otherwise; `ipmitool` or `pyghmi`
forces one (`PUT /api/settings`).

- **Docker and native Linux**: the image includes `ipmitool` and `deploy/linux/install.sh` installs it (best effort),
  so `auto` uses `ipmitool`, as before.
- **Native Windows**: nothing to install. There is no `ipmitool` there, so `auto` uses the built-in client.
  `ipmitool` is used if you put it on the service's PATH.
- The built-in client offers cipher suites 3 and 17 (the default) only; for a BMC that needs 8 or 12, install
  `ipmitool`. The IPMI collector reports *not installed* only if neither client is available.

## Downgrade

Nothing to undo. An IPMI credential, if one was made, stays stored (encrypted) and is not shown by the older build.

---

# הערות שדרוג — 1.11 אוספי שרתים וחומרה (שלב E)

‏1.11 מוסיף ארבעה אוספים לקריאה בלבד: **Hyper-V** ‏(דרך WinRM), **Linux** ‏(דרך SSH), **Redfish** ‏(HTTPS GET) ו-**IPMI**
‏(פקודות קריאה). **אין מיגרציה ושום דבר לא משתנה בשדרוג**: כל המתגים החדשים כבויים, ולכן המסכים, ה-API והאיסוף
זהים לקודם עד שמנהל מפעיל אחד מהם.

## הפעלת אוסף

הגדרות › תכונות › לוחות מחוונים, ענן ואוספי שרתים: הפעילו את **אוספי שרתים וחומרה**, ואז את האוסף הדרוש מתחתיו. קשרו את
התבנית שלו להתקן (סוג ההתקן: hypervisor ל-Hyper-V, שרת או VM ל-Linux, ‏BMC ל-Redfish ול-IPMI) ותנו להתקן פרטי גישה:

- **Hyper-V**: פרטי גישה של WinRM עם הרשאת קריאה במרחב ה-WMI ‏`root/virtualization/v2` ‏(ניתנת ל-*Hyper-V
  Administrators*, או כהרשאת מרחב) ו-*Performance Monitor Users* למוני הביצועים. לא נבדק מול שרת Hyper-V אמיתי בגרסה זו.
- **Linux**: פרטי ה-SSH של ההתקן (אותם שגיבוי התצורה משתמש בהם): מפתח (מומלץ) או סיסמה. אין צורך ב-sudo; כל פקודה רק
  קוראת. מפתח השרת ננעל בשימוש הראשון ומפתח שהשתנה נדחה (אישור המפתח החדש בדף ההתקן או בגיבויי תצורה).
- **Redfish**: פרטי גישה של HTTPS API עם התפקיד *ReadOnly*.
- **IPMI**: פרטי גישה חדשים מסוג IPMI ‏(משתמש ברמת הרשאה *User*, חבילת הצפנה 17 אלא אם ה-BMC ישן). האבטחה של IPMI
  חלשה מזו של Redfish: העדיפו Redfish כשה-BMC תומך בו.

## חבילה: ipmitool

לאוסף ה-IPMI שני לקוחות שמריצים את אותן פקודות קריאה ומחזירים את אותן תשובות: `ipmitool` ולקוח מובנה (pyghmi, תלות
Python שמותקנת עם NetworkMonitor). ההגדרה `infra_ipmi_backend` בוחרת: `auto` (ברירת המחדל) משתמש ב-`ipmitool` כשהוא
מותקן ובלקוח המובנה אחרת; `ipmitool` או `pyghmi` מכריחים אחד מהם (`PUT /api/settings`).

- **Docker ו-Linux מקומי**: התמונה כוללת את `ipmitool` ו-`deploy/linux/install.sh` מתקין אותו (במידת האפשר), ולכן
  `auto` משתמש ב-`ipmitool`, כמו קודם.
- **Windows מקומי**: אין מה להתקין. אין שם `ipmitool`, ולכן `auto` משתמש בלקוח המובנה. אם תשימו `ipmitool` ב-PATH
  של השירות, ייעשה בו שימוש.
- הלקוח המובנה מציע רק את חבילות ההצפנה 3 ו-17 (ברירת המחדל); ל-BMC שדורש 8 או 12 התקינו `ipmitool`. אוסף ה-IPMI
  מדווח *לא מותקן* רק אם אף אחד מהלקוחות אינו זמין.

## חזרה לגרסה קודמת

אין מה לבטל. פרטי גישה של IPMI, אם נוצרו, נשארים שמורים (מוצפנים) ואינם מוצגים בגרסה הישנה.
