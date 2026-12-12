<div dir="rtl">

# קריאת יומני זרימה של Amazon VPC (VPC Flow Logs) ב-NetworkMonitor 1.10.0

NetworkMonitor קורא יומני זרימה של VPC מהמקום שבו AWS כבר מוסר אותם — **דלי S3** או **קבוצת יומנים של
CloudWatch Logs** — ומציג אותם בדף התעבורה (היקף *AWS (VPC Flow Logs)*). המערכת קוראת בלבד: היא לעולם אינה יוצרת
או משנה יומן זרימה, דלי, קבוצת יומנים או מדיניות. את יומן הזרימה ואת ההרשאות יוצרים לפי השלבים שלהלן.
התכנון: [architecture.md § 15.2](../architecture.md#aws-flowlogs-1-10). באנגלית: [aws-flow-logs.md](aws-flow-logs.md).

## 1. לפני שמתחילים

- **חיבור AWS** ב-*הגדרות ← AWS* (מפתח גישה, אישור IAM Roles Anywhere או שרשרת ההרשאות של השרת). מקור יכול
  להשתמש בזהות החיבור ישירות או לעבור לתפקיד (`assume_role` עם ExternalId, או תפקיד אחר של אותו פרופיל Roles
  Anywhere).
- יש להפעיל את **יומני זרימה של AWS VPC** ב-*הגדרות ← תכונות* (אין צורך בתכונת התעבורה *Flows*).
- השרת צריך להגיע אל `s3.<region>.amazonaws.com`, אל `logs.<region>.amazonaws.com` ובאופן אופציונלי אל
  `ec2.<region>.amazonaws.com` — ישירות, דרך ה-proxy של החיבור, או דרך נקודות קצה של VPC שהוזנו
  כ-*Endpoint overrides* (`s3`, `logs`, `ec2`).

## 2. יצירת יומן הזרימה (במסוף AWS או ב-CLI)

נתמך ב-1.10.0: יומני זרימה ברמת VPC, תת-רשת וממשק רשת; יעד **S3 (טקסט)** או **CloudWatch Logs**; פורמט ברירת
המחדל או פורמט מותאם עם כל שדה של גרסאות 2–5. לא נתמך: Transit Gateway, קבצי Parquet, Amazon Data Firehose.

פורמט מומלץ (מזהי VPC ותת-רשת בכל רשומה, כך שהתעבורה מקובצת לפי VPC גם בלי מלאי AWS, והכיוון מדויק):

<div dir="ltr">

```
${version} ${account-id} ${vpc-id} ${subnet-id} ${instance-id} ${interface-id} ${srcaddr} ${dstaddr} ${srcport}
${dstport} ${protocol} ${packets} ${bytes} ${start} ${end} ${action} ${log-status} ${pkt-srcaddr} ${pkt-dstaddr}
${flow-direction}
```

</div>

## 3. הרשאות הזהות הקוראת

הלוח *הגדרות ← AWS ← יומני זרימה של VPC ← (מקור) ← מדיניות IAM צפויה* מציג את ה-JSON עם הערכים שלכם. מקור S3:
`s3:ListBucket` על הדלי בתנאי `s3:prefix = <prefix>AWSLogs/*`, ‏`s3:GetObject` על `<bucket>/<prefix>AWSLogs/*`,
ובאופן אופציונלי `ec2:DescribeFlowLogs`. מקור CloudWatch Logs: ‏`logs:FilterLogEvents` על
`arn:aws:logs:<region>:<account>:log-group:<name>:*` ובאופן אופציונלי `ec2:DescribeFlowLogs`.

- דלי מוצפן ב-KMS: יש להוסיף `kms:Decrypt` על המפתח ולאפשר את התפקיד במדיניות המפתח.
- דלי בחשבון אחר: מדיניות הדלי צריכה לאפשר את שתי פעולות ה-S3 לתפקיד הקורא.

אלה הפעולות היחידות שהקורא רשאי לשלוח ל-AWS (מלבד קריאות ההרשאה של החיבור); כל בקשה אחרת נחסמת בתוך
NetworkMonitor לפני שהיא יוצאת מהשרת.

## 4. הוספת המקור ב-NetworkMonitor

1. *איתור יומני זרימה*: בוחרים חיבור, גישה ואזור; המערכת מציגה את יומני הזרימה ו-**שימוש** ממלא את הטופס.
2. S3: דלי, **חשבון בעל הדלי** (נשלח בכל בקשה), והתחילית — החלק **שלפני** `AWSLogs/`.
3. CloudWatch Logs: קבוצת היומנים (שם או ARN), תחילית זרם אופציונלית, ורשימת השדות כאשר אין הרשאת
   `DescribeFlowLogs`.
4. **בדיקה**: כל שלב מציג מה נכשל ורמז עם הערכים שלכם. מקור פעיל נשמר רק אחרי בדיקה מוצלחת של הערכים הנוכחיים.
5. שמירה כ*פעיל*. הקריאה הראשונה מייבאת את `lookback_h` השעות האחרונות (ברירת מחדל 6).

## 5. למה לצפות

- לכל מקור מיקום משלו (מרשם אובייקטים ב-S3, סמן לפי זמן קליטה ב-CloudWatch Logs): הפעלה מחדש אינה מאבדת רשומות
  ואינה סופרת אותן פעמיים.
- כל מגבלה היא הגדרה עם הסבר; הגעה למגבלה נספרת במקור, נרשמת ביומן האירועים ומוצגת כבאנר בדף התעבורה.

</div>
