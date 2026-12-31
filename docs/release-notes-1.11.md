# NetworkMonitor 1.11: release notes

## Cloud

<!-- [1.11 exposure rollup] begin -->
### Internet exposure: blocked scans as one row (setting `cloud_traffic_exposure_reject_rollup`, OFF by default)

A port scan that the security groups reject used to take one row per port in *Flows › AWS › Internet exposure* and
could fill the row limit (`cloud_traffic_search_page_max`, default 1,000). With the new setting on (Settings › Cloud ›
VPC Flow Logs › Limits, "Internet exposure"), the ports of one ENI and protocol where every record was rejected are
merged into one row once there are at least `cloud_traffic_exposure_rollup_min_ports` of them (default 10): the row
shows the port range and the number of ports, for example "1000–1099/tcp (99 ports)", with the packets, bytes and
records added up and the distinct public sources across them. Ports with accepted traffic and sensitive ports always
keep a row of their own. "Open in search" opens exactly the merged records, and the CSV export follows the same
setting (a `rollup_ports` column is added while it is on). Off by default: while it is off the view, its API and its
CSV are exactly as before. No migration.

### חשיפה לאינטרנט: סריקות חסומות כשורה אחת (ההגדרה `cloud_traffic_exposure_reject_rollup`, כבויה כברירת מחדל)

סריקת פורטים שקבוצות האבטחה דוחות תפסה עד כה שורה לכל פורט ב-*Flows › AWS › חשיפה לאינטרנט* ויכלה למלא את מגבלת
השורות (`cloud_traffic_search_page_max`, ברירת מחדל 1,000). כשההגדרה החדשה פעילה (הגדרות › ענן › VPC Flow Logs ›
מגבלות, „חשיפה לאינטרנט”), הפורטים של ENI ופרוטוקול אחד שכל הרשומות בהם נדחו ממוזגים לשורה אחת כשיש לפחות
`cloud_traffic_exposure_rollup_min_ports` כאלה (ברירת מחדל 10): השורה מציגה את טווח הפורטים ואת מספרם, למשל
„1000–1099/tcp (99 פורטים)”, עם סכום החבילות, הבתים והרשומות ומספר כתובות המקור הציבוריות השונות בכולם. פורטים עם
תעבורה שהתקבלה ופורטים רגישים תמיד נשארים בשורה משלהם. „פתח בחיפוש” פותח בדיוק את הרשומות הממוזגות, וייצוא ה-CSV
פועל לפי אותה הגדרה (נוספת עמודה `rollup_ports` כשהיא פעילה). כבויה כברירת מחדל: כשהיא כבויה התצוגה, ה-API שלה
וה-CSV שלה בדיוק כמו קודם. בלי מיגרציה.
<!-- [1.11 exposure rollup] end -->
