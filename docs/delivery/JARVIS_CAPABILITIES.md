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
| פעולות על אורות/מתגים מוגדרים | "תדליק את האור מעל הדלת" | קיים, דרך הרשאות |
| פעולות רגישות | נעילה, אזעקה וכד' | דורש אישור (`/approve`, `/deny`) |
| אוטומציות, גיבויים, סקירת מערכת | `ha_config_*`, `ha_manage_backup`, `ha_get_overview` | כלי MCP זמינים |
| ניתוח פקודות בעברית | `hanlp_analyze_command`, `hanlp_propose_home_action` | זמין |

פקודות טלגרם: `/start`, `/help`, `/status`, `/lights`, `/climate`, `/security`, `/pending`, `/approve`, `/deny`.

## 2. תחבורה בישראל

חיפוש תחנות וקווים, זמני יציאה, הגעות בזמן אמת, נסיעות ישירות:
`israel_transport_*` (8 כלים).

## 3. שיחה, חשיבה וחישוב

- שיחה חופשית בעברית ובאנגלית
- `calculator`, `think`, `llm`
- הרצת קוד: `code_interpreter`, `code_interpreter_docker`, `repl`

## 4. מידע וחיפוש

- `web_search`, `http_request` (עם הגנת SSRF), `browser`
- `knowledge_search`, `knowledge_sql`, `scan_chunks`, `retrieval`
- יומן: `calendar_upcoming`, `calendar_search`
- `pdf_extract`, `audio_transcribe`, `text_to_speech`, `digest_collect`

## 5. זיכרון וידע אישי

- `memory_store/retrieve/search/index/manage`
- `user_profile_manage`, `skill_manage`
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

`check_permission`, `queue_action`, `get_pending_actions`, `record_decision`, `execute_pending_actions`

## 9. לא מוגדר כרגע (חסרים מפתחות)

| כלי | חסר |
|---|---|
| `get_weather` | `OPENWEATHERMAP_API_KEY` |
| `fx_macro_data` | `FXMACRODATA_API_KEY` (חלק עובד ללא מפתח) |
| `image_generate` | `OPENAI_API_KEY` |
| Discord, Slack, Email, WhatsApp, Signal, Teams ועוד | הגדרת ערוץ |

## 10. מגבלות ידועות

- שאלה כללית ארוכה עלולה לחרוג מ-60 שניות של Ollama ולקבל "לא הצלחתי להפיק תשובה כרגע" (נצפה עם הודעה `123`).
- הבוט עונה רק לצ'אט ולמשתמש המורשים.
- פעולות כתיבה ב-HA עוברות מנגנון הרשאות ואישורים; לא כל פעולה מותרת אוטומטית.
- מודל קטן (4B): שאלות מורכבות במיוחד עשויות לדרוש ניסוח מחדש.
