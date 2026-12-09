# NetworkMonitor 1.9.1: release notes

> A fix release on top of 1.9.0, released 9 December 2026. It contains two fixes and nothing else.

## Fixed

**Kerberos to Windows and SQL Server failed when Kerberos SSO uses the same realm.**

With Kerberos SSO on for the web interface, NetworkMonitor does not look up KDCs in DNS, so the connection test
asks for the KDC in the credential (`kdc_required_with_sso`). When the credential's realm was the SSO realm, which
is the common case of one Active Directory domain, the KDCs entered there were dropped from the Kerberos
configuration. The connection test then failed with "No KDC can be found for the realm" (`realm_unknown`), and
WinRM and SQL Server collection with Kerberos could not work.

- The KDCs entered in WinRM, SQL Server and PowerShell credentials are now written for the SSO realm as well.
  SSO's own settings stay exactly as they were. SSO validates tickets with its keytab and never contacts a KDC.
- A credential with no realm, whose user name has no `@REALM`, uses the SSO default realm for its KDCs.
- Who may set the KDC is unchanged: an administrator who can edit credentials.

**Exchange HTTPS checks failed with "Hostname mismatch" when the certificate names the service namespace.**

The `exchange_endpoints` template checked OWA, EWS, Autodiscover and the port 443 certificate under the server's own
name. Behind a load balancer the certificate is usually issued to the service name (for example `mail.example.com`),
so with certificate verification on, every HTTPS check failed.

- Template version 3 adds an optional **service name** parameter. When it is set, the HTTPS checks send it as the
  server name (SNI and Host) and check the certificate against it. The connection still goes to the device's own
  address, verification stays on, and no credential is sent.
- Left empty, the checks are exactly those of version 2.
- Existing bindings stay on version 2 until you upgrade them.

## Upgrade notes

- No database migration.
- Kerberos: if a connection test showed `realm_unknown` after you entered the KDCs, run the test again after the
  upgrade.
- Exchange: on each Exchange device, upgrade the `exchange_endpoints` binding to version 3 from its binding card
  (the usual preview), then set **service name** to the name on the certificate. Without these steps nothing
  changes.

## Moved

The work planned as 1.9.1 moves to **1.9.2**:
- the (i) help buttons;
- the two findings of the 1.9.0 RC round;
- the Lenovo ENOS monitoring template.

---

## בקצרה (עברית)

**תוקן:** כשכניסת Kerberos SSO לממשק פעילה ושרתי Windows או SQL נמצאים באותו דומיין, ה-KDC שהוזנו בפרטי הגישה לא
נכתבו לתצורת Kerberos, ובדיקת החיבור נכשלה עם "לא נמצא KDC לתחום". מעכשיו ה-KDC נכתבים גם לתחום של ה-SSO, והגדרות
ה-SSO עצמן לא משתנות.

**תוקן:** בדיקות ה-HTTPS של Exchange נכשלו עם "Hostname mismatch" כשהתעודה מונפקת לשם השירות (למשל mail) ולא לשם
השרת. בגרסה 3 של התבנית יש פרמטר רשות "שם שירות". אחרי השדרוג: בכרטיס הקישור של כל שרת Exchange משדרגים את התבנית
לגרסה 3 וממלאים את שם השירות שעל התעודה. בלי זה שום דבר לא משתנה.

אין שינוי במסד הנתונים. מה שתוכנן ל-1.9.1 עובר ל-1.9.2.
