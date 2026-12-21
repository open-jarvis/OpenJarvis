# OpenJarvis — מה Jarvis יודע לענות ולעשות

תאריך: 2026-12-18
מקור: רשימת הכלים החיה מ-`/v1/tools` + בדיקות שבוצעו בטלגרם.

- מודל: `qwen3.5:4b` · סוכן: `orchestrator`
- ערוץ פעיל: Telegram (בוט `DoronHA_bot`, צ'אט ומשתמש מורשים בלבד)

## 1. בית חכם (Home Assistant)

| יכולת | דוגמה | סטטוס |
|---|---|---|
| מצב התקנים בזמן אמת | "מה דולק?", "המזגן פועל?", "מה מצב האור בסלון?" | נבדק חי בטלגרם |
| שאלות המשך | "ומה בסלון?" | נבדק בבדיקות |
| פעולות על אורות/מתגים/מזגן מוגדרים | "תדליק את האור מעל הדלת", "תקבע את המזגן ל-24" (18–28°C) | מיידי + קריאה חוזרת של המצב לפני דיווח הצלחה |
| פעולות הדורשות אישור (T2) | טלוויזיה, תריסים, מאווררים, כל ישות שאינה ברשימה המוגדרת | `/approve <id>` (תקף 15 דק׳); "כן all" מאשר רק T2 |
| פעולות רגישות (T3) | נעילה, אזעקה, אוטומציות, גיבוי/מחיקה | `/approve <id>` מפורש בלבד (תקף 10 דק׳) |
| אוטומציות, גיבויים, סקירת מערכת | `ha_config_*`, `ha_manage_backup`, `ha_get_overview` | כלי MCP זמינים |
| ניתוח פקודות בעברית | `hanlp_analyze_command`, `hanlp_propose_home_action` | זמין |

פקודות טלגרם: `/start`, `/help`, `/status`, `/lights`, `/climate`, `/security`, `/pending`, `/approve`, `/deny`.

## 2. תחבורה בישראל

חיפוש תחנות וקווים, זמני יציאה, הגעות בזמן אמת, נסיעות ישירות:
`israel_transport_*` (8 כלים).

## 3. שיחה, חשיבה וחישוב

- שיחה חופשית בעברית ובאנגלית (התשובה בשפת ההודעה האחרונה)
- `current_datetime` ו-`calculator` — זמינים תמיד לסוכן הערוץ; "מה השעה?" ו-"כמה זה 12*7" נענים ללא מודל
- `think`, `llm`
- תקרת זמן אחת (120 שנ׳) להודעה; בחריגה — תשובת timeout ספציפית
- הרצת קוד: `code_interpreter`, `code_interpreter_docker`, `repl`

## 4. מידע וחיפוש

- `web_search`, `http_request` (עם הגנת SSRF), `browser`
- `knowledge_search`, `knowledge_sql`, `scan_chunks`, `retrieval`
- יומן: `calendar_upcoming`, `calendar_search`
- `pdf_extract`, `audio_transcribe`, `text_to_speech`, `digest_collect`

## 5. זיכרון וידע אישי

- זיכרון מפורש בלבד, לכל משתמש בנפרד: "תזכור ש…", "תתקן: …", "תשכח ש…", "מה אתה זוכר עליי?" (ללא מודל; `~/.openjarvis/explicit_memory.db`)
- שיחה רגילה לעולם אינה נשמרת לזיכרון קבוע
- `memory_store/retrieve/search/index/manage`
- `user_profile_manage`, `skill_manage` (כתיבה לקבצי זיכרון גלובליים חסומה למשתמשי ערוץ)
- גרף ידע: `kg_add_entity`, `kg_add_relation`, `kg_query`, `kg_neighbors`
- `db_query`

## 6. קבצים, מערכת וגיט

- `file_read`, `file_write`, `apply_patch`
- `shell_exec`, `docker_shell_exec`
- `git_status`, `git_diff`, `git_log`, `git_commit`

## 7. הודעות והתראות

- `channel_send`, `channel_list`, `channel_status`
- ערוצים מוגדרים: Telegram, Gmail, Twilio, Sendblue, Twitter, Webhook, IRC, WebChat, WhatsApp Baileys
- שליחה לטלגרם מותרת רק ליעד המורשה

## 8. פעולות יזומות (proactive)

כלי תור האישורים (`check_permission`, `queue_action`, `get_pending_actions`, `record_decision`, `execute_pending_actions`) **אינם חשופים למודל** בערוץ. אישור והרצה נעשים רק על ידי אדם (`/approve`, `/deny`, REST מאומת); ‎`ProactiveAgent` מריץ פעולות שאושרו באופן פנימי בלבד.

## 9. לא מוגדר כרגע (חסרים מפתחות)

| כלי | חסר |
|---|---|
| `get_weather` | `OPENWEATHERMAP_API_KEY` |
| `fx_macro_data` | `FXMACRODATA_API_KEY` (חלק עובד ללא מפתח) |
| `image_generate` | `OPENAI_API_KEY` |
| Discord, Slack, Email, WhatsApp, Signal, Teams ועוד | הגדרת ערוץ |

## 10. מגבלות ידועות

- תקרת הזמן להודעה היא 120 שניות; שאלה כללית ארוכה על CPU עלולה לחרוג ותקבל הודעת timeout ספציפית (ולא תשובה לא קשורה).
- הבוט עונה רק לצ'אט ולמשתמש המורשים; טקסט בלבד (קול/תמונה — תשובת "טקסט בלבד").
- פעולות כתיבה ב-HA עוברות מדיניות בצד השרת: T1 מיידי, T2/T3 באישור אנושי. ישויות שאינן ברשימה המוגדרת דורשות אישור.
- ‏`toggle` אינו נתמך (לא ניתן לאמת); פקודות על קבוצות (אזור/התקן/"הכל") נדחות, למעט "כיבוי כללי" שמפרק למכשירים בודדים.
- ניתוב דטרמיניסטי מכסה הדלקה/כיבוי/טמפרטורת מזגן ושאלות מצב; ניסוחים אחרים עוברים למודל הקטן (4B), שעשוי לדרוש ניסוח מחדש.
- זיכרון מפורש: ניסוחים שאינם מזוהים (למשל "keep in mind that…") נדחים באופן דטרמיניסטי ואין מסירתם למודל; אין הצפנה של `explicit_memory.db` (הרשאות 600).
- אימות חי של Telegram/HA עבור הקוד הנוכחי דורש הפעלה מחדש של השירות באישור המשתמש (ראו דוח הסיום).
