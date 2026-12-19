# OpenJarvis — סקירת אבטחה מרוכזת

**תאריך:** 2026-12-19
**ענף:** `fix/telegram-response-reliability`
**HEAD:** `f8fed2d6`
**מודל:** `qwen3.5:4b`

## סטטוס

הסקירה זיהתה **אין ממצאים קריטיים** ו-5 ממצאים שניתנים לתיקון:

| # | Severity | File | Lines | Vulnerability | Confidence |
|---|----------|------|-------|---------------|------------|
| 1 | 🟠 HIGH | [proactive_tools.py](../../src/openjarvis/tools/proactive_tools.py) | 296-318 | Payload של כתיבת HA יכול להיות מוסווה כפעולת מדגם/מודל בלי action type או tier שרת | 9/10 |
| 2 | 🟡 MEDIUM | [policy.py](../../src/openjarvis/smart_home/policy.py) | 856-879 | שירות מזגן `turn_on` יכול לקבל טמפרטורה מחוץ לטווח 18-28°C | 9/10 |
| 3 | 🟡 MEDIUM | [proactive_tools.py](../../src/openjarvis/tools/proactive_tools.py) | 912-922 | `yes all` מאשר T2 גם ללא הקשר מחרוזת המוצגת למשתמש | 10/10 |
| 4 | 🟡 MEDIUM | [telegram.py](../../src/openjarvis/channels/telegram.py) | 1133-1140 | תגובת 5xx נשלחת שוב למרות שהבקשה יכולה כבר להתבצע ב-Telegram | 9/10 |
| 5 | 🟡 MEDIUM | [auth_cmd.py](../../src/openjarvis/cli/auth_cmd.py) | 58-74 | `revoke-key` לא מבטל מפתח שמוחזק כבר בתהליך שרת פעיל וגם משתנה הסביבה גובר | 9/10 |
| 6 | 🟡 MEDIUM | [auth_cmd.py](../../src/openjarvis/cli/auth_cmd.py) | 29-43,76-77 | regex יכול להשאיר key single-quoted או malformed TOML ולא לעדכן אותו | 9/10 |
| 7 | 🟡 MEDIUM | [telegram.py](../../src/openjarvis/channels/telegram.py) | 306-318,1030 | `LocalProtocolError` יכול להסתיים כ-not-sent במקום delivery_unknown | 8/10 |
| 8 | 🟡 MEDIUM | [auth_cmd.py](../../src/openjarvis/cli/auth_cmd.py) | 114-127 | revoke-key אינו משנה מפתח מחזיק בתהליך שרת פעיל | 10/10 |

## סדר תיקון מומלץ

1. **לסגור את #1** — חיבור payload של HA לסוג-פעולה, tier ולמזהה שרתיים.
2. **לסגור את #3** — לא לאפשר `yes all` בלי רשימת פעולות T2 מוצגות ולאישור-הקשר מדויק.
3. **לסגור את #2** — לאמת טמפרטורה בכל payload של climate, לא רק ב-`set_temperature`.
4. **לסגור את #4** — להפסיק retry אוטומטי ל-5xx ולהחזיר `delivery_unknown`.
5. **לסגור את #5** — להוסיף ביטול חי/תגובת שימושית ל-revoke וודאות שסוד env מוחלף ב-config רק לפי מדיניות ברורה.

## תנאים לאחר תיקון

- כל תיקון יובא עם בדיקות regression המתרחשות על הקשר קוד הישן.
- אישור אוטומטי ל-T3 יישאר אסור.
- Telegram לא ימספר כתיבת 5xx כנכשלה בוודאות ולא יחזור ויישלח result בעייתי.
- revoke/restart יפורטו במפורש בממשק ובדוקומנטציה.

## גבולות ההסלמה

- אין ממצא Critical.
- לא בוצעו שינויים בקוד במסמך זה.
- לא בוצעה הפעלה מחדש, שינוי config חי, כתיבת HA או שליחת Telegram.
- אין commit/push/reset או שינוי קבצי נתונים קיימים.

## מצב תיקון לאחר המשימה הנוכחית

| ממצא | סטטוס |
|---|---|
| #1 HA מוסווה | תוקן — queue/store/approval/CLI מרכזיים דוחים payload HA תחת action type זר |
| #2 טווח climate | תוקן — כל המפתחות הטמפרטוריים בכל שירות climate מאומתים לטווח 18–28°C |
| #3 yes all | תוקן — batch שרת, requester/chat, action IDs ו-payload digests; stale/changed/removed/replay נדחים |
| #4 5xx Telegram | תוקן — 5xx אינו נשלח מחדש; outcome עמום מוגדר delivery_unknown |
| #5 revoke API key | תוקן במובן תפעולי — CLI מתעד את הצורך בהפעלה מחדש; שינוי env/config מפורש; אין revoke in-process פעיל |
| #6 TOML create/revoke | תוקן — `tomlkit` מעדכן ערכים double/single-quoted ומחזיר שגיאה על parse failure |
| #7 LocalProtocolError | תוקן — אינו מוכיח no-request-sent ולכן לא נשלח retry; outcome delivery_unknown |
