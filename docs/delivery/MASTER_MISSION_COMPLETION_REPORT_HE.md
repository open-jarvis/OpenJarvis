# OpenJarvis — דוח סיום משימה מרוכזת

**תאריך:** 2026-12-19 · **ענף:** `fix/telegram-response-reliability` · **HEAD:** `f8fed2d6` (ללא שינוי)
**מודל:** `qwen3.5:4b` (ללא שינוי) · **לא בוצע commit, push, reset, stash או restart על ידי.**

## 1. סטטוס מנהלים — הושלם עם מגבלות

| תחום | סטטוס |
|---|---|
| א. אבטחת אישורים (G-01) בכל נתיבי הביצוע | **הושלם** — נבדק ביחידה/אינטגרציה + בדיקה חיה לקריאה בלבד מול שרת ה-MCP האמיתי |
| ב. מדיניות Home Assistant ופעולות מאומתות | **הושלם** (נבדק עם mocks); כתיבה חיה ל-HA לא בוצעה בכוונה |
| ג. ניתוב דטרמיניסטי עברית/אנגלית | **הושלם** (בדיקות יחידה) |
| ד. כלי עזר ותקרות זמן | **הושלם** (בדיקות יחידה) |
| ה. זיכרון מפורש בלבד | **הושלם** (בדיקות יחידה, בידוד בין משתמשים) |
| ו. אמינות Telegram (מתאם, תור, dedupe, דיאגנוסטיקה) | **הושלם** ברמת mocks |
| **ו. Telegram חי: הודעה נכנסת → עיבוד → תשובה עבור הקוד הסופי** | **אומת חי** (ראו סעיף 7) |

## 2. מה מומש ולמה

**א/ב — מדיניות אחת בצד השרת על כל נתיב** (`smart_home/policy.py`, `tools/_stubs.py`)
- `ToolExecutor.execute` קורא כעת ל-`guard_homeassistant_call` עבור כל כלי Home Assistant, כך שסוכנים, REST, סוכנים מנוהלים ו-MCP חולקים החלטה אחת. קודם המדיניות חוברה רק לסוכן הטלגרם; סוכן ה-REST הראשי הריץ `ha_call_write_tool` ללא מדיניות.
- דרגות: **T0** קריאה (כל ישות, `ha_search`/overview מותרים); **T1** הדלקה/כיבוי של אור/מתג/מזגן מוגדרים וטמפרטורת מזגן **18–28°C** → מיידי + קריאה חוזרת; **T2** מדיה/תריסים/מאווררים/סצנות/כל ישות שאינה ברשימה → אישור (15 דק׳); **T3** נעילה/אזעקה/אוטומציה/סקריפט/גיבוי/מחיקה/קונפיג → אישור לפי מזהה מפורש (10 דק׳).
- הקשחת כתיבה: ישות בודדת מדויקת בלבד (ללא רשימות/`all`/פסיקים), ללא הברחת יעדי אזור/התקן/תווית/`target`, דחיית `data.entity_id` סותר וערכים סותרים בין רמה עליונה ל-`data`, רק `ha_call_service` רגיל מדורג לפי הארגומנטים שלו (כל כלי כתיבה עטוף אחר או proxy מחיקה הוא T3), proxy קריאה נחשב קריאה רק כשהכלי העטוף עצמו קריאה, `toggle` הוסר (לא ניתן לאימות), רשימה סגורה של מצבי HVAC, וסימון כלי HA לפי חתימת השם `ha_`/`hass` גם בשרת בשם אחר.
- פעולה שאושרה נבדקת מחדש בעת הביצוע (טווח, יעדים); הקריאה החוזרת הורחבה לטמפרטורה, מצב HVAC, תריסים ומדיה; כלים ללא ישות (T3) ודומיינים ללא מצב משמעותי (סצנות) כבר לא מייצרים כשלים שקריים.

**סגירת G-01 (שלמות האישור)** (`approval_store.py`, `proactive_tools.py`, `channel_bridge.py`, `serve.py`)
- המודל לא יכול לאשר או להריץ: `record_decision`/`execute_pending_actions` חסומים ב-`ToolExecutor`; `queue_action`/`check_permission`/`get_pending_actions` לא מוצעים עוד לסוכן הערוץ; סוגי פעולה `homeassistant_*` לא ניתנים ליצירה על ידי מודל (`QueueActionTool`, `ProactiveAgent`).
- תוקף ≤ 15 דק׳ (T3 = 10), מכונת מצבים חד-פעמית, קישור SHA-256 ל-payload, קישור ל-requester, טבלת `approval_audit`.
- "כן all" מאשר T2 בלבד ולעולם לא T3 (הגשר מסביר מדוע). הודעת אישור חייבת להיות קצרה, ללא שלילה וללא שאלה ("אני לא מאשר <id>", "should I approve <id>?", "yes all the lights" — מתעלמים). תקלה בפענוח → כישלון סגור.
- אישורים ממתינים מדווחים בכנות עם מזהה ותוקף גם בנתיב הדטרמיניסטי וגם בנתיב המונחה-מודל.

**ג — ניתוב דטרמיניסטי** (`smart_home/intents.py`, `agents/_ha_commands.py`)
- מפענח הדלקה/כיבוי, "כבה הכל", טמפרטורת מזגן, בקשה מנומסת מול שאלה, שלילה, תזמון/תנאים (נדחים במפורש), מזהי ישות מפורשים, כינויי בית מוכרים, שאלות המשך ("תכבה אותו" אחרי שהוזכר מכשיר) ועמימות → שואל במקום לנחש. התשובה בשפת ההודעה האחרונה ומדווחת אחד מהבאים: אומת / ממתין לאישור / נדחה / timeout / לא זמין / אי-התאמה / לא אומת.
- המטפל הישן (regex) כבר לא נקרא — לא היו בו הגנות שאלה/שלילה/תנאי.

**ד — כלי עזר ותקרות זמן** (`tools/current_datetime.py`, `agents/_utility_commands.py`)
- כלי חדש `current_datetime`; `current_datetime` ו-`calculator` זמינים תמיד לסוכן הערוץ. שאלות שעה/תאריך וחשבון טהור נענים ללא מודל עבור בקשות מזוהות. המחשבון הוקשח (חזקות עצומות, אורך, overflow).
- תקציב זמן אחד (60 שנ׳) להודעה על פני כל קריאות המודל; חריגה מחזירה תשובה ספציפית בשפת המשתמש במקום ההודעה הגנרית.

**ה — זיכרון מפורש** (`server/explicit_memory.py`)
- שמירה/תיקון/שכחה/שליפה רק לפי בקשה מפורשת, לכל משתמש בנפרד, ללא מודל; שיחה רגילה לעולם לא נשמרת; requester ריק/משותף → כישלון סגור. כתיבה לקבצי זיכרון גלובליים (`memory_manage`, `user_profile_manage`) חסומה למשתמשי ערוץ. החילוץ האוטומטי נשאר כבוי.

**ו — Telegram** (`channels/telegram.py`, `channel_bridge.py`)
- הרשאה לפני claim של dedupe; backoff מוגבל; כיבוד `retry_after`; פיצול הודעות ללא אובדן; retry ל-5xx/תקלות רשת; תשובת "טקסט בלבד" מנומסת להודעות לא-טקסט; לוגים מובנים לכל שלב עם מזהה מתאם (`cid=tg-<update_id>`), טוקנים מצונזרים כולל בטקסט חריגים; אידמפוטנטיות אחרי restart נבדקה מול sqlite אמיתי; התראה שנכשלה → retry → נשלחה בדיוק פעם אחת נבדק.

## 3. החלטות ארכיטקטורה חשובות
1. האכיפה ב-`ToolExecutor` (נקודת חנק אחת) ולא לפי סוכן; המודל לעולם אינו סמכות אבטחה.
2. הרשימה המוגדרת מכריעה **T1 מול אישור**, לא מותר מול נדחה: אור/מתג שאינו ברשימה דורש אישור אנושי במקום להידחות בשקט.
3. עבודת `orchestrator.py` המקבילה **שולבה ולא נזרקה**: לוגיקת הפעולה המאומתת/קריאה חוזרת נשמרה ונבדקה; ההתנהגות החדשה יושבת בשני mixins (`_ha_commands.py`, `_utility_commands.py`) כדי לא להתנגש בכותב המקביל. מתודות ה-regex הישנות נשארו בקובץ אך אינן נגישות (מועמד לניקוי).
4. קיצורי הדרך הדטרמיניסטיים של כלי העזר פועלים רק לבקשות מזוהות (`JarvisSystem.ask`), כך ש-`agent.run()` חשוף ובדיקות לולאת המודל לא השתנו.

## 4. קבצים ששונו
**ששונו:** `agents/{_stubs,orchestrator,proactive_agent}.py`, `channels/telegram.py`, `cli/serve.py`, `security/capabilities.py`, `server/channel_bridge.py`, `smart_home/policy.py`, `system/orchestrator.py` (מטא-דאטה אישור בתוצאות), `tools/{__init__,_stubs,approval_store,calculator,memory_manage,proactive_tools,user_profile_manage}.py`, תיעוד (`docs/local-jarvis.md`, `docs/delivery/JARVIS_CAPABILITIES.md`).
**חדשים:** `agents/_ha_commands.py`, `agents/_utility_commands.py`, `server/explicit_memory.py`, `smart_home/intents.py`, `tools/current_datetime.py`.
**בדיקות חדשות/מעודכנות:** `tests/security/{test_ha_policy_enforcement,test_approval_self_approval}.py`, `tests/agents/{test_ha_commands,test_utility_commands,test_orchestrator}.py`, `tests/smart_home/{test_intents,test_smart_home}.py`, `tests/server/{test_explicit_memory,test_telegram_restart_recovery,test_channel_bridge}.py`, `tests/channels/{test_telegram_reliability,test_telegram}.py`, `tests/tools/*`.
**שינויים מכוונים בבדיקות קיימות:** "כן all" כבר לא מאשר פעולה ברמה גבוהה; 5xx בטלגרם נשלח שוב; timeout של מודל מחזיר הודעה ספציפית.
**קבצים שגם הכותב המקביל ערך (נשמרו, לא הוחזרו):** `orchestrator.py`, `channel_bridge.py`, `system/orchestrator.py`, פקודות ב-`telegram.py`, `test_query_orchestrator.py`.

## 5. סקירת אבטחה וערבויות אישור
בוצעה סקירה עצמאית לקריאה בלבד (14 ממצאים). ממצאים גבוהים ובינוניים תוקנו ומכוסים בבדיקות: דירוג לפי ארגומנטים מטעים (1), "כבה את כל האורות" → כיבוי כללי (2), אישורים בשלילה/שאלה (3), fallback ישן (4), הצהרות/תנאים שמבוצעים (5), תור HA של ה-proactive (6), פערי סימון (7), הברחת ארגומנטים (8), כשלים שקריים בביצוע מאושר (9), אישורים ממתינים נסתרים בנתיב המודל (10), חטיפת שיחה על ידי כלי עזר/overflow (16).

ערבויות (נבדקו): המודל לא יכול לאשר/להריץ/להכניס לתור פעולות HA; אישורים מזויפים, requester שגוי, replay, פקיעה, שינוי payload ואישור/ביצוע במקביל — כולם נכשלים סגור; פלט כלי/מודל לא יכול לאשר; אין נתיב executor שעוקף את המדיניות; מזגן מחוץ ל-18–28°C נדחה לפני ואחרי אישור; T3 לא מאושר בכמות.

## 6. פקודות בדיקה ותוצאות בפועל
| פקודה | תוצאה |
|---|---|
| `uv run pytest tests/smart_home tests/security tests/agents tests/server tests/channels tests/tools tests/cli tests/integration tests/test_query_orchestrator.py -q` | **5563 עברו, 147 דולגו** |
| הרצה לפי תיקייה של כל `tests/*` פרט ל-`evals`, `bench`, `connectors` | **9559 עברו**; 8 כשלים, כולם חיצוניים/חיים וקיימים מראש (להלן) |
| `uv run pytest tests/connectors -q` | 482 עברו, 5 נכשלו (חיים) |
| `uv run ruff check` על כל קבצי ה-Python ששונו | כל הבדיקות עברו |

כשלים קיימים/חיים (לא נגרמו מהעבודה): `tests/engine/test_gemma_cpp.py::TestGemmaCppLive` ×4 (דורש בינארי), `tests/skills/test_integration_live.py` ×4 (דורש מנוע מודל פעיל), `tests/connectors/test_new_connectors_live.py` ×4 (רשת/הרשאות), `tests/connectors/test_live_smoke.py::test_live_obsidian_full_pipeline` (נכשל זהה על HEAD `f8fed2d6`: הקשחת זהות requester מ-commit קודם). `tests/evals` ו-`tests/bench` לא הורצו. ה-frontend לא שונה, ולכן לא הורצה בנייה.

## 7. אימות חי ומגבלות
- **אומת חי (קריאה בלבד):** שרת ה-MCP האמיתי של Home Assistant נבדק דרך ה-guard החדש עם אובייקטי הכלים האמיתיים: התגלו 11 כלי HA; `ha_search` ו-`ha_get_state` דרך ה-proxy לקריאה הצליחו; כתיבה לנגן מדיה נעצרה כ-T2, כתיבת מזגן ל-35°C נדחתה, פתיחת מנעול נעצרה כ-T3 — דבר לא הגיע ל-Home Assistant (האישורים נרשמו במאגר זמני). לא בוצעה כתיבה חיה ל-HA.
- **Telegram: אומת חי לאחר ההפעלה המאושרת.** שירות `openjarvis-local` הופעל מחדש ב-`2026-12-19 09:57:47` כ-PID `461237`; `/health` החזיר `{"status":"ok"}`. בדיקות קריאה-only דרך Telegram API אישרו את הבוט ואת הצ'אט המורשה (סוג `private`). אחרי ההפעלה הופיעו בקובץ `~/.openjarvis/sessions.db` קבלות update `503836317` ו-`503836318`, ולכל אחת יש תור משתמש מוסמך ותור assistant (`responded` / `verified`). לא הופיעה אזהרת `reply_not_delivered` או `delivery_failed`. רינדור סופי ביישום Telegram עצמו לא נלכד בצילום.
- פגמים שנראים רק חי: 409 בין שני pollers, ספירת מגבלת 4096 בפועל, קריסה באמצע טיפול מאבדת את ההודעה הבודדת ולא מכפילה אותה, retry ל-5xx עלול לשכפל תשובה אם הבקשה הראשונה בפועל הצליחה.

## 8. פגמים וסיכונים שנותרו
- מתודות `_try_home_assistant_action`/named/token/general-off הישנות ב-`orchestrator.py` הן קוד מת (נשארו כדי לא לערוך את קובץ הכותב המקביל).
- `ApprovalStore.fail_execution` מחזיר פעולה מאושרת שנכשלה למצב PENDING; אישור חוזר אחרי פעולה שהוחלה חלקית עלול לחזור על תופעת הלוואי.
- T1 כולל `set_hvac_mode`/`set_fan_mode` על מזגן מוגדר (הפיך).
- הנחיית האישור מציגה payload קטום (ה-hash מקשר את המלא); ל-`update_status` בחנות אין מכונת מצבים (אין קוראים בייצור).
- ללא API key ה-`rest:local` יכול לבקש ולאשר בעצמו אישורי REST (בקונפיג החי יש מפתח).
- פתרון כינויים/הקשר קודם הוא היוריסטי; המודל ה-4B מטפל במה שהמפענח לא מזהה. ניסוחי זיכרון לא מזוהים ("keep in mind …") מגיעים למודל, שעלול לטעון ששמר.
- `explicit_memory.db` בטקסט גלוי (הרשאות 600). `memory_store` עדיין ברשימת `agent.tools` החיה; מומלץ להסירו מ-`~/.openjarvis/config.toml` (לא שונה).

## 9. מצב Git
ענף `fix/telegram-response-reliability`, HEAD `f8fed2d6`, 26 קבצים במעקב שונו (+3494/−456) וקבצים חדשים לא-מעקביים כמפורט לעיל; ללא commit, push, שינוי stash או reset. רשומת stash אחת קיימת מראש נותרה ללא נגיעה.

## 10. פעולה נדרשת מהמשתמש
1. ההפעלה מחדש הושלמה; אין צורך נוסף בהפעלת השירות מחדש.
2. אין פעולה Telegram נכנסת ממתינה כרגע: עדכונים `503836317` ו-`503836318` אחרי ההפעלה עובדו ונשמרו עם תגובות assistant.
3. אופציונלי: לאשר ניקוי המתודות הישנות המתות והסרת `memory_store` מהקונפיג.
