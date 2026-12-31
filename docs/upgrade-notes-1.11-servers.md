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

The IPMI collector runs `ipmitool`. The Docker image includes it; `deploy/linux/install.sh` installs it (best
effort). On a native install without it the IPMI collector reports *not installed* and nothing else changes
(Debian / Ubuntu: `apt-get install ipmitool`; RHEL: `dnf install ipmitool`).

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

אוסף ה-IPMI מריץ `ipmitool`. תמונת ה-Docker כוללת אותו, ו-`deploy/linux/install.sh` מתקין אותו (במידת האפשר). בהתקנה
מקומית בלעדיו אוסף ה-IPMI מדווח *לא מותקן* ושום דבר אחר לא משתנה.

## חזרה לגרסה קודמת

אין מה לבטל. פרטי גישה של IPMI, אם נוצרו, נשארים שמורים (מוצפנים) ואינם מוצגים בגרסה הישנה.
