# OpenJarvis — דוח מרוכז (2026-12-19)

**ענף:** `fix/telegram-response-reliability` · **HEAD:** `f8fed2d6` · **Checkpoint מאומת:** `5a3e4a5b`
**לא בוצע commit / push.** המודל נשאר `qwen3.5:4b`.

## 1. סטטוס לפי שלב

| שלב | נושא | סטטוס |
|-----|------|--------|
| P0 | אבטחת אישורים (G-01) | **נבדק (tested)** — לא אומת חי |
| P1 | Home Assistant (שאילתות, מדיניות) | **לא בוצע** |
| P2 | ניתוב דטרמיניסטי | **לא בוצע** |
| P3 | `current_datetime`, מחשבון, timeouts | **לא בוצע** |
| P4 | זיכרון מפורש | **לא בוצע** |
| P5 | אמינות Telegram ו-UX | **לא בוצע** (לא אומת חי בשלב זה) |
| P6 | קבלה סופית | **לא בוצע** |

## 2. ממצא G-01 (קריטי) — ופתרונו

**הבעיה:** הכלים `record_decision` ו-`execute_pending_actions` היו זמינים למודל וקיבלו `approved` ו-`human_approval` מהארגומנטים של המודל עצמו. מודל (או prompt injection) יכול היה לאשר ולהריץ פעולה רגישה בעצמו.

**הפתרון:**
- `ToolExecutor` חוסם את שני הכלים (fail closed), מסתיר אותם מסכמות המודל, ומסיר `human_approval` שהמודל שלח.
- סוכנים (`ToolUsingAgent`) מסננים אותם; `jarvis serve` לא בונה אותם גם עם `tools.enabled=["*"]`.
- רק `ProactiveAgent` שומר `execute_pending_actions` פנימית (מונחה מדיניות, ללא tier גבוה).
- אישור אנושי רק דרך `/approve` או "yes <id>" בטלגרם, ו-REST מאומת — שניהם קשורים ל-requester.
- `ApprovalStore`: תוקף מקסימלי 15 דקות; אימות SHA-256 של ה-payload לפני ביצוע; מכונת מצבים חד-פעמית (pending → approved → executing → executed); טבלת `approval_audit` עם `list_audit()`.
- שגיאה בעיבוד ביטוי אישור → תשובת כישלון, לא העברה למודל.

## 3. בדיקות

- חדש: `tests/security/test_approval_self_approval.py` — ניסיון אישור עצמי, הסתרת כלים, replay, החלפת requester, פקיעה, תקרת TTL, שינוי payload, audit trail.
- ריצה רחבה (`tests/tools security server agents cli channels`): **5063 עברו, 2 נכשלו** — מקרים פרמטריים ב-`tests/tools/test_stubs.py` שציפו לבדיקת capability לפני החסימה; הוצאו מהפרמטריזציה (מכוסים בקובץ החדש).
- אחרי התיקון הורצו מחדש רק `tests/tools/test_stubs.py` והקובץ החדש (103 עברו). הסוויטה המלאה לא הורצה שוב.
- Ruff נקי על הקבצים ששונו.

## 4. קבצים

**ששיניתי (לא ב-commit):**
- `src/openjarvis/tools/approval_store.py`
- `src/openjarvis/tools/_stubs.py`
- `src/openjarvis/agents/_stubs.py`
- `src/openjarvis/agents/proactive_agent.py`
- `src/openjarvis/cli/serve.py`
- `src/openjarvis/server/channel_bridge.py`
- `tests/tools/test_stubs.py`
- `tests/security/test_approval_self_approval.py` (חדש)
- `docs/delivery/P0_APPROVAL_SECURITY_REPORT.md` (חדש)

**שינויים של כותב אחר, לא נגעתי ולא ב-commit:**
- `src/openjarvis/agents/orchestrator.py` (+409/−76) — מחליף את עקיפת ה-HA לפי entity-id מדויק בנתיב פעולה מאומת עם קריאה חוזרת.
- `tests/agents/test_orchestrator.py` (+215)
- `docs/delivery/HA_ACTION_COMMAND_STATUS.md` (לא במעקב)

## 5. מגבלות ופערים

- אישורי ה-Proactive agent פוקעים אחרי 15 דקות (במקום 24 שעות).
- לא בוצעה אימות חי של Telegram או Home Assistant.
- הכותב המקביל ל-`orchestrator.py` חוסם את P1/P2 עד הכרעה.
- P1–P6 דורשים בדיקות חיות מול הבוט/HA המורשים; כתיבות ל-HA רק בתוך זרימת אישור מפורשת.

## 6. הצעד הבא

1. להכריע אם שינויי `orchestrator.py` של הכותב האחר הם באחריותי (לאמץ) או להשאיר.
2. לאשר commit מקומי ל-P0.
3. אחר כך: התחלת P1 — גילוי ישויות ושאילתות מצב (כולל "מה דולק?"), אכיפת מדיניות T2/טווח מזגן 18–28/מנעולים ואזעקות.
