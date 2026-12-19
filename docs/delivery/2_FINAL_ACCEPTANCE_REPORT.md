# OpenJarvis — דוח קבלה סופי (Master Finalization Mission)

**מספר דוח:** 2
**תאריך:** 2026-12-19
**ענף:** `fix/telegram-response-reliability`
**HEAD:** `f8fed2d6` — לא בוצע commit / push / reset / clean / stash / rebase / merge
**מודל:** `qwen3.5:4b` (לא שונה)
**Git:** 38 קבצים משתנים (+6973 / −1442 שורות), 30 קבצים חדשים (untracked), 0 staged, stash אחד קיים שלא נגעתי בו

---

## 1. סטטוס סופי ונימוק

### READY WITH DOCUMENTED LIMITATIONS — עץ העבודה (קוד + בדיקות)

> **הקוד החדש עדיין לא פרוס.** `openjarvis-local.service` (PID 461237, פעיל מאז 09:57:47 IST) מריץ את הבנייה *הקודמת*.
> עד להפעלה מחדש מאושרת, התיקונים הבאים אינם פעילים בייצור: סגירת self-approval ב-REST, מצבי הביצוע הסופיים
> של approvals, ה-ledger של מסירת Telegram ושחזור אחרי קריסה.

למה לא READY: הקריטריון "Telegram outbound API success is accurately tracked" הוכח בקוד, בבדיקות, מול sockets אמיתיים
מקומיים ומול kill אמיתי של תהליך — אך **לא** מול Telegram API האמיתי עם ה-ledger החדש, כי זה דורש הפעלה מחדש של
שירות הייצור (גבול הרשאה). למה לא NOT READY: אין פגם אבטחה/אמינות קריטי או גבוה ידוע בקוד; כל המגבלות מפורטות בסעיף 12.

| # | קריטריון קבלה (§12) | ראיה | מצב |
|---|---|---|---|
| 1 | מעברי מצב ב-approval לא מאפשרים ביצוע כפול | 56 בדיקות state-machine (כולל concurrency, replay, TTL, lease), smoke על שרת HTTP אמיתי (409 על `uncertain`) | הוכח בעץ |
| 2 | REST identity / self-approval סגור | 8 בדיקות identity + בדיקות routes, smoke על `jarvis serve` אמיתי על העץ הסופי (401/403/409/approved) | הוכח בעץ |
| 3 | המודל לא עוקף אישור אנושי | 10 בדיקות self-approval; channel agent לא מקבל כלי אישור; `ToolExecutor` חוסם `HUMAN_ONLY_TOOL_NAMES`; דקדוק אישור קפדני | הוכח בעץ |
| 4 | כל נתיבי ה-HA עוברים את המדיניות המרכזית | `ToolExecutor` כנקודת choke יחידה (גם לכלי שלא סומן — לפי שם); תיוג גם בגילוי עצל של MCP; 67 בדיקות enforcement | הוכח בעץ |
| 5 | גבולות T1/T2/T3 נבדקים | `tests/security/test_ha_policy_enforcement.py` | הוכח |
| 6 | Explicit memory לא נעקף ולא מדווח כוזב | 964 בדיקות + בדיקות bridge; הכלים הכותבים מסוננים מה-channel agent; claim כוזב נחסם גם בלי cue | הוכח ל-Telegram; מגבלה ל-REST (סעיף 12) |
| 7 | קבלת Telegram ויצירת תשובה | ראיה חיה: updates `503836317`, `503836318` (דוח 1) | הוכח חי (בנייה קודמת) |
| 8 | מעקב מדויק אחרי הצלחת שליחה | ledger + `SendOutcome` + 18/18 תרחישי socket אמיתי | הוכח; **לא חי** עם ה-ledger החדש |
| 9 | Retry / dedupe / crash / 409 | mock + socket אמיתי + SIGKILL אמיתי (3/3); 409 חי לא נבדק במכוון | הוכח / מגבלות מדויקות |
| 10 | אין כתיבות HA לא מורשות | לא בוצעה אף קריאת HA כתיבה; כל הבדיקות עם fakes | הוכח |
| 11 | בדיקות ו-Ruff עוברים, כשלים מסווגים | סעיפים 7–8 | הוכח |
| 12 | Review בלתי תלוי ללא ממצא high/critical פתוח | שני סבבי review (5 Reviewers); כל High/Medium תוקן עם בדיקה; תיקוני סבב 2 של הניתוב ללא סבב שלישי | הוכח, עם מגבלה (סעיף 9) |
| 13 | Git ומגבלות מתועדים | סעיפים 10 ו-12 | הוכח |

---

## 2. ראיות חיות (Live evidence)

### 2.1 ייצור — נבדק בדוח 1 (בנייה קודמת)

| פריט | ערך |
|---|---|
| הפעלה מחדש מאושרת | `2026-12-19 09:57:47 IST`, PID `461237`, `ActiveState=active` |
| `GET /health` | `{"status":"ok"}` |
| Telegram `getMe`, `getChat` (הצ'אט המורשה, `type=private`) | עברו |
| Updates שהתקבלו אחרי ההפעלה | `503836317`, `503836318` (correlation: `tg-503836317`, `tg-503836318`) |
| תשובות assistant ב-SessionStore | `responded` (53 תווים), `verified` (83 תווים) |
| `reply_not_delivered` / `delivery_failed` | לא נצפו |

### 2.2 ייצור — בדיקות קריאה בלבד שבוצעו עכשיו

- השירות עדיין פעיל: PID `461237`, מאז `09:57:47`; `GET /health` → `200` ב-`10:51:40`.
- **ממצא:** `GET /v1/models` ו-`GET /v1/approvals/pending` **ללא מפתח** החזירו `200`. מפתח ה-API שמוגדר ב-`[server.auth]`
  אינו נאכף בפועל (ראה סעיף 12, R1).

### 2.3 בדיקות על תהליכים אמיתיים בסביבה מבודדת (לא ייצור, ללא קשר ל-Telegram)

כל הבדיקות רצו עם `OPENJARVIS_HOME` זמני, ובלי לגעת ב-`~/.openjarvis/*.db` או בבוט. הסקריפטים חד-פעמיים ולא נשמרו במאגר.

| בדיקה | תוצאה |
|---|---|
| `jarvis serve` אמיתי על העץ הסופי, עם מפתח: בלי מפתח / מפתח שגוי | `401` / `401` |
| מפתח תקף, loopback ישיר: רשימת approvals אישיים | `200` |
| מפתח תקף עם `X-Forwarded-For` (פרוקסי) | `403` |
| אישור פעולה במצב `uncertain` | `409` — לא רץ שוב |
| אישור פעולה ממתינה (מפתח + loopback), ואז replay | `approved`, ואז `409` |
| שרת בלי מפתח (המצב האפקטיבי של הייצור): list / deny / **approve** | `200` / `200` / **`403`** ("requires API-key authentication") |
| עלייה: "1 interrupted execution(s) marked uncertain and NOT retried" | נרשם בלוג ההפעלה (בהרצה קודמת עם שורה זרועה) |
| `send_detailed` מול שרת HTTP מקומי עם exceptions אמיתיים של httpx | **18/18 כצפוי** (ראה סעיף 4) |
| SIGKILL אמיתי בשלושה מצבי ledger + תהליך חדש שמשחזר | **3/3 כצפוי** (ראה סעיף 4) |
| `OrchestratorAgent` אמיתי + stubs של HA: 33 מחרוזות עוינות (כולל כל דוגמאות ה-review: "remind me to turn off everything", `Don’t …`, "תכבה הכל ותשאיר את מזגן הסלון", "he said turn off…", "turn off the speaker in the living room"…) | **0 כתיבות**; 9 פקודות תקינות — כתבו כצפוי (4 הצהרות עבר/מצב עוברות למודל בלי כתיבת ה-router) |

### 2.4 מה לא נבדק חי

- ה-ledger החדש מול Telegram API האמיתי (דורש הפעלה מחדש).
- HTTP 409 עם poller שני אמיתי (לא מופעל poller שני מול הבוט האמיתי — במכוון).
- Flood control אמיתי, redelivery של Telegram אחרי קריסה אמיתית.
- אין צילום מסך מלקוח Telegram (אופציונלי; ראיית API + correlation חשובה יותר).

---

## 3. ממצאי אבטחה שתוקנו ובדיקות שמוכיחות אותם

| # | ממצא | תיקון | הוכחה |
|---|---|---|---|
| S1 | `fail_execution` החזיר פעולה ל-`PENDING` → אישור חוזר יכול לחזור על תופעת לוואי חלקית | מכונת מצבים מפורשת: `pending→approved→executing→executed \| not_executed \| failed \| uncertain` (+`denied`/`expired`); כל התוצאות סופיות; `uncertain` לעולם אינו retry עיוור; ליס יחיד (300 ש') שנסגר כ-`uncertain` אחרי קריסה/נטישה | `tests/security/test_approval_execution_states.py` (56) |
| S2 | ביצוע מקבילי / replay / payload שונה | `UPDATE` מותנה יחיד שכולל `payload` + `payload_sha256`; אישור מחייב requester, TTL, שימוש יחיד | אותו קובץ: `test_concurrent_execution_has_exactly_one_side_effect`, `test_replayed_approval_...`, `test_tampered_payload_is_never_executed` |
| S3 | self-approval ב-REST במצב ללא מפתח (`rest:local`) | זהות רק מ-`request.state`; approve דורש `auth_method == "api_key"` + loopback ישיר; מפתח משותף מרחוק → 403; ללא זהות → fail-closed | `tests/server/test_approval_rest_identity.py` (8), `tests/server/test_approval_routes.py`, smoke אמיתי |
| S4 | המודל יכול להגיע לכלי אישור/ביצוע | `record_decision`, `execute_pending_actions`, `queue_action`, `check_permission`, `get_pending_actions` לא ניתנים ל-channel agent; `ToolExecutor` חוסם `HUMAN_ONLY_TOOL_NAMES`; `ToolUsingAgent` מסנן אותם | `tests/security/test_approval_self_approval.py`, `tests/cli/test_serve_tools.py::test_channel_agent_never_gets_approval_or_memory_write_tools` |
| S5 | טקסט אישור דו-משמעי (שלילה, ציטוט, שאלה) | דקדוק מחמיר: ההחלטה היא ההודעה כולה; `yes all` לעולם לא מאשר T3; הודעה לא חד-משמעית לא מאשרת ולא מועברת למודל | `tests/security/test_approval_text_parsing.py` (61) |
| S6 | כתיבות HA דרך כלי עטוף/משונה, smuggling של `area/device/entity_id` | מדיניות מרכזית ב-`ToolExecutor`; סיווג לפי שם הכלי האמיתי; דחיית `data`/`target`/רשימות; כלי עטוף שאינו `ha_call_service` → T3 | `tests/security/test_ha_policy_enforcement.py` (67) |
| S7 | T1 רחב מדי / `toggle` שאינו ניתן לאימות | T1 = רק `turn_on/off` ל-light/switch ו-`turn_on/off/set_temperature/set_hvac_mode/set_fan_mode` ל-climate על entities ברשימה; 18–28°C; `toggle` הוסר | אותו קובץ |
| S8 | כתיבת HA "הצליחה" בלי אימות | מחלקות תוצאה: `not_executed` / `failed` / `uncertain`; timeout מתיישב ל-`executed` רק עם readback מאומת | `test_approval_execution_states.py::test_ha_*` |
| S9 | פקודת מכשיר שלא זוהתה הועברה למודל | נתב דטרמיניסטי: not_found/clarify, לעולם לא למודל; `ha_outcome` ב-metadata סומך רק על קוד | `tests/agents/test_ha_commands.py` (182), `tests/smart_home/test_intents.py` (256), `tests/server/test_channel_bridge.py` |
| S10 | "שמרתי" בלי שמירה בפועל | read-back חובה לפני אישור; `guard_false_memory_claim`; ביטויים לא נתמכים ("keep in mind…") מקבלים תשובה כנה | `tests/server/test_explicit_memory.py` (964) |
| S11 | כלי זיכרון כותבים חשופים ל-channel agent | `memory_store`, `memory_index`, `memory_manage`, `user_profile_manage`, `skill_manage`, `kg_add_*` מסוננים בקוד | `tests/cli/test_serve_tools.py` |
| S12 | עדכון Telegram אובד בקריסה | ledger עמיד + שחזור בהפעלה (סעיף 4) | `tests/server/test_telegram_crash_recovery.py` (36) + SIGKILL אמיתי |
| S13 | תשובה שנוצרה סומנה כנמסרה / retry עיוור אחרי read-timeout | `SendOutcome` טיפוסי; `delivered` רק על 2xx **עם `ok:true`** לכל chunk; read/write timeout → `delivery_unknown` ואינו נשלח שוב | `tests/channels/test_telegram_delivery_semantics.py` (72) + socket אמיתי |
| S14 | מזהה צ'אט מלא נרשם בלוג התראות | נרשמות 4 ספרות אחרונות בלבד | `tests/server/test_telegram_crash_recovery.py` (בדיקות log) |
| S15 | ~705 שורות מטפלי HA ישנים ללא הפניה (עוקפים את המדיניות באופן פוטנציאלי) | נמחקו; אין הפניות; `_try_home_assistant_read` נשמר | `tests/agents/test_orchestrator.py`, `tests/test_query_orchestrator.py` |
| S16 | *(Review A-H1)* כלי HA שנתגלו "בעצלות" אחרי כשל MCP בעלייה לא סומנו → עקיפת המדיניות | תיוג ב-`agent_manager_routes` + זיהוי לפי שם (`ha_`/`hass`) ב-`ToolExecutor`, גם לכלי האמיתי שמאחורי wrapper | `test_untagged_ha_tool_is_still_guarded_by_its_name` (נכשל על הקוד הישן), `test_lazily_discovered_home_assistant_tools_carry_the_policy_tag` |
| S17 | *(A-M1)* מאשר "עיוור" במסלול model-driven (רק id) | ההודעה מציגה לכל id את התיאור שנבנה בשרת מה-payload המאומת | `test_model_driven_approval_notice_shows_what_is_waiting` |
| S18 | *(A-M2)* timeout/5xx שדווח ע"י MCP סומן `failed`; `success:false` בתוך payload נחשב `executed` | טקסט timeout/gateway → `uncertain` (או `executed` רק עם readback); דגל כשל בתוך ה-payload → `failed` | `test_ha_server_reported_timeout_or_gateway_error_is_uncertain_not_failed`, `test_ha_in_band_failure_report_is_failed_even_without_a_readback` |
| S19 | *(A-L1)* מנקה תיאור האישור היה no-op: שדות שהמודל שולט בהם הזריקו Markdown/קישורים ודחקו את `service` | allow-list + חיתוך אורך; `service` ראשון | `test_approval_description_strips_markup_and_keeps_the_service_first` |
| S20 | *(A-L2/L3)* REST approve חסם את ה-event loop; timeout כתיבה (600 ש') > lease (300 ש'); `action_type` לא-מחרוזת קטע ריצה של ProactiveAgent | `asyncio.to_thread`; timeout ≤ lease−30 ש'; דילוג על פריט פגום | `tests/server/test_approval_routes.py` |
| S21 | *(B-M1)* עוזר ה-typing/"מעבד…" פרסם לצ'אט מחוץ ל-allowlist של השליחה | רק לנמען מורשה | `test_progress_signal_only_goes_to_allowlisted_chats` |
| S22 | *(B-M2)* התראה בתור עם תוצאה עמומה נשלחה שוב עד 3 פעמים; drains מקבילים יכלו לשלוח אותה שורה פעמיים | `delivery_unknown` → השורה "מוצתה" בלי retry; drain מסודר עם lock | `TestNotificationQueue` (3 בדיקות) |
| S23 | *(B-M4)* שחזור + drain בעלייה יכלו לעכב את העלייה ברשת איטית | רצים ב-thread ברקע אחרי חיבור הערוצים | `TestConnect` |
| S24 | *(B-L5/L6)* 5xx ואחריו דחייה אחרת סומן `delivery_failed`; 2xx בלי `ok:true` סומן `delivered` | `delivery_unknown` בשני המקרים | 4 תרחישים חדשים ב-`test_telegram_delivery_semantics.py` + socket אמיתי (S17, S18) |
| S25 | *(B-L8)* `/v1/channels/status` חסם את ה-event loop (SQLite תחת lock) | `asyncio.to_thread` | `tests/server/test_channel_routes.py` |
| S26 | *(C-H1/H2/M1/M2/M3)* נתב דטרמיניסטי: "כיבוי כללי" בניסוח עקיף/מושהה/סיפורי ("remind me to…", "מחר תכבה הכל") כתב לכל הבית; שלילה עם גרש `’` לא זוהתה; "עוד 5 דקות"/"ל-20 דקות" (נקרא כ-20°C); בחירת מכשיר שגוי; "it" שנקשר למכשיר ישן; פקודות שנפלו למודל | נרמול (NFKC, גרשים, bidi), בדיקת שאלה/שלילה/דחייה לפני `off_all`, `not_found`/`clarify` במקום ניחוש, תשובה דטרמיניסטית ללא כתיבה | `test_intents.py` (256) + `test_ha_commands.py` (182); 133 מהבדיקות של סבב 1 נכשלות על הקוד הישן |
| S26b | *(סבב 2 — ניתוב, E-H1/H2/H3 + M1–M8)* מכשיר שגוי מהתאמה חלקית של qualifier ("כבה את המצלמה בסלון" כיבה את תאורת הסלון); alias עוקף בדיקת מילים ("תכבה הכל ותשאיר את מזגן הסלון" כיבה את המזגן — ההפך מהבקשה); `switch` כפועל וכשם עצם; שאלות עם פנייה ל-Jarvis, שלילה (`שלא`, `doesn't`, `can't`), שעות מילוליות ("at ten", "בעשר"), עבר בעברית ("האור כבה"), "it" שנקשר לבלוק זיכרון, over-blocking ("good night, turn off everything", `pls`, `יאללה`), over-claim של "כיבוי כללי" | כל מילת שם חייבת להתאים בשני נתיבי הבחירה; alias עובר את אותה בדיקה; קבוצת contrast מורחבת → `clarify`; `other_device_mentions` בלי התאמה → `not_found`; נרמול niqqud/גרש/ברכה; דיווח "לא הצלחתי לבדוק: …" כשחיפוש תחום נכשל | ~110 בדיקות חדשות ב-`test_ha_commands.py` ו-`test_intents.py`; 1314 עוברות ב-`tests/smart_home tests/agents` |
| S27 | *(C-M4/M5)* תיקון "actually X, not Y" בצ'אט רגיל שכתב זיכרון לא קשור; "אזכור"/"I'll remember" שקרי בלי cue עבר | תיקון מותנה דורש שייכות (key/מילה משותפת) וחד-משמעיות; claim זיכרון נחסם בלי תלות ב-cue | כ-120 בדיקות חדשות ב-`test_explicit_memory.py` (13 + 65 נכשלות על הקוד הישן) |
| S28 | *(C-M6)* `round(5, -10**9)` תוקע את ה-GIL (DoS) שה-timeout של הכלי לא מבטל | `ndigits ≤ 15`, טבלאות arity, דחיית kwargs, תקרת 100K ביט לביניים | `tests/tools/test_calculator.py` (57 חדשות; הרצה ב-subprocess עם timeout) |
| S29 | *(C-L3, C-M3)* אימות מצבי climate/media במסלול המודל נכשל; claim "בוצע" שקרי ("האור כובה", "Done.", `I’ve`) עבר | `_KNOWN_HA_STATES` הורחב; regex מורחב + נרמול + תחולה גם להודעות negated/deferred/ambiguous | `test_model_cannot_claim_a_device_change_without_a_verified_write` (12 מקרים) |
| S30 | *(סבב 2 — מדיניות)* כלי הגדרות בלי entity שדיווח `success:false` בתוך ה-payload נחשב `executed`; שגיאות שרת כמו `500 Server Error`/`ECONNRESET`/`Remote end closed` סווגו `failed`; מנעול/אזעקה במעבר (`unlocking`, `arming`…) הסתיימו `uncertain` | בדיקת כשל-בתוך-payload לפני החזרה של entity-less; regex רחב יותר; מצבי מעבר ידועים — ה-readback ממשיך לדגום (עד 3 ש') | `test_ha_entity_less_tool_in_band_failure_is_failed_not_executed`, `test_ha_readback_waits_through_a_transitional_state`, 4 מקרים נוספים ב-`..._is_uncertain_not_failed` |
| S31 | *(סבב 2 — claim guard)* בקשות נעילה/פתיחה/סגירה/חימוש (הנתב לא מבצע אותן — המודל עונה): "נעלתי את הדלת" בלי כתיבה עברה | ה-guard חל גם על בקשה imperative לדלת/שער/חלון/אזעקה/מנעול; שאלות מצב ("is the door locked?") לא נוגעים | 5 מקרים חדשים + `test_state_questions_about_sensitive_devices_are_not_touched` |
| S32 | *(סבב 2 — זיכרון)* תיקון "actually X, not Y" בלי key שכתב עובדה אחרת ("I want to buy a coffee machine" ← "I want tea, not coffee"); claim-guard בלי cue שכתב תשובות עובדתיות ("It's stored on the NAS") | תיקון keyless דורש שחזור ≥60% מ"מסגרת" הזיכרון; שלב ללא cue דורש נושא גוף ראשון / אובייקט זיכרון מפורש | 150 בדיקות חדשות ב-`test_explicit_memory.py` (0 מ-35 תשובות עובדתיות נכתבות מחדש; 23 מתוך 23 claims אמיתיים נתפסים) |

---

## 4. Telegram: מסירה / retry / dedupe / קריסה / 409

### 4.1 סמנטיקת מסירה (Delivery ledger)

טבלה `channel_delivery_ledger` ב-`~/.openjarvis/sessions.db` (נוצרת idempotent; לא משנה טבלאות קיימות):

`received → processing → reply_generated → send_attempted → delivered | delivery_failed | delivery_unknown`
(יציאות צד: `interrupted` אחרי קריסה, `ignored` כשאין תשובה). כל מעבר הוא compare-and-swap; מצבים סופיים אינם משתנים.
לא נשמרים token, URL או תוכן הודעה; ה-API מחזיר רק `chat_ref` מוסתר ו-`requester_ref` מגובב.

- **`delivered`** — Telegram החזיר HTTP 2xx **עם `ok: true`** לכל chunk, עם message ids.
- **`delivery_failed`** — ודאי שלא התקבל (אין token, נמען מחוץ לרשימה, 4xx, 429 אחרי הניסיונות, שגיאת חיבור לפני שליחה). לא נשלח שוב מאוחר יותר (התשובה נשארת בהיסטוריה; נרשם `reply_not_delivered`).
- **`delivery_unknown`** — ייתכן שהתקבל (read/write timeout, reset, 5xx **בכל שלב של ה-chunk**, 2xx בלי `ok:true`, חלק מה-chunks בלבד). **לעולם לא נשלח אוטומטית שוב.**
- **אין exactly-once.** ניסיונות חוזרים מוגבלים בתוך ה-adapter: 429 (מכבד `retry_after` עד 10 ש'), שגיאות חיבור ו-5xx — פעמיים כל אחד.
  5xx עלול ליצור כפילות אם Telegram כבר עיבד את הבקשה הראשונה (מתועד). תור ההתראות (הודעות הפעלה מחדש, התראות proactive) ניסיונות חוזרים: עד 3 אחרי כשל ודאי; תוצאה עמומה מוציאה את השורה מהתור במקום לחזור עליה.
- שינוי התנהגות מכוון: read-timeout כבר לא נשלח מחדש.

### 4.2 הוכחה על sockets אמיתיים (שרת HTTP מקומי, httpx אמיתי)

| תרחיש | מצב | ניסיונות | הערה |
|---|---|---|---|
| 200 תקין | `delivered` | 1 | message id נרשם |
| 500, 502 ואז 200 | `delivered` | 3 | backoff 0.5/1.0 |
| 500 תמידי | `delivery_unknown` | 3 | |
| 429 (`retry_after=1`) ואז 200 | `delivered` | 2 | |
| 429 מתמשך | `delivery_failed` | 3 | `retry_after=1.0` |
| 429 עם `retry_after=30` | `delivery_failed` | 1 | לא ממתינים inline |
| **read timeout** | `delivery_unknown` | **1** | השרת ראה בקשה אחת — לא נשלח שוב |
| חיבור נסגר בלי תשובה | `delivery_unknown` | 1 | `RemoteProtocolError` |
| connection refused | `delivery_failed` | 3 | השרת ראה 0 |
| Markdown parse error | `delivered` | 2 | הפוסט השני בלי `parse_mode` |
| 200 עם `ok:false` | `delivery_failed` | 1 | |
| 2 chunks, השני נדחה / timeout | `delivery_unknown`, `partial` | 2 | `chunks=1/2` |
| נמען מחוץ לרשימה | `delivery_failed` | 0 | לא נשלח דבר |
| 502 ואז 400 (התשובה הראשונה אולי עובדה) | `delivery_unknown` | 2 | לא `delivery_failed` |
| 200 עם גוף שאינו של Telegram (captive portal) | `delivery_unknown` | 1 | `UnacknowledgedResponse` |
| token בכל הלוגים | לא נמצא | — | |

### 4.3 שחזור אחרי קריסה — SIGKILL אמיתי

תהליך ילד (adapter + bridge + SQLite אמיתיים) נעצר בכל מצב ואז נהרג ב-`SIGKILL`; תהליך חדש (boot id חדש) פתח את אותו קובץ:

| מצב בקריסה | התוצאה בשחזור | הודעות שנשלחו |
|---|---|---|
| `processing` | `interrupted`, הודעת "הופעלתי מחדש, אפשר לשלוח שוב?" אחת (`notice_sent`) | 1, לצ'אט המקורי בלבד |
| `reply_generated` | התשובה השמורה נשלחה פעם אחת → `delivered` | 1 |
| `send_attempted` | `delivery_unknown`, `no_auto_resend` | 0 |

הרצה שנייה של השחזור לא עושה דבר בשלושת המקרים. ההודעה הנכנסת אינה משוחזרת (replay) לעולם.
השחזור רץ ב-thread ברקע מיד אחרי חיבור הערוצים (לא חוסם עלייה) ומוגבל: 50 שורות, 5 שליחות חוזרות, 20 ש'; חריגה בשחזור לא עוצרת עלייה.

### 4.4 HTTP 409 / poller כפול

`error_callback` של python-telegram-bot: כל Conflict נרשם (`stage=poll_conflict`, ללא token); אחרי 5 ברצף שורת ERROR אחת
(`poll_conflict_persistent`); ה-backoff של PTB חסום ב-30 ש' (לכל היותר שתי בקשות `getUpdates` בדקה), ללא לולאת restart ב-adapter.
18 בדיקות כולל `Updater` אמיתי של PTB עם בוט מדומה: 15 Conflicts → 15 backoffs (1, 1.5, 2.25 … 30); עדכון שמגיע פעמיים סביב
ה-conflict מייצר תשובה אחת, קריאת `system.ask` אחת ושורת ledger אחת. **לא נבדק חי מול Telegram** (לא מופעל poller שני).

### 4.5 דה-דופליקציה

`claim_update` עמיד (SQLite) + קליטה בזיכרון ב-adapter; שורת ledger נוצרת רק לעדכון מורשה שנתבע; עדכונים לא מורשים וכפולים לא משאירים עקבות.

### 4.6 נראות

`GET /v1/channels/status` מחזיר כעת גם `delivery` (ספירות ledger, `unresolved`, בריאות polling; ללא token/chat id/טקסט). ניתן לאמת איתו את הפריסה.

---

## 5. HA policy ו-approvals

| רמה | דוגמאות | התנהגות |
|---|---|---|
| T0 | קריאות מצב/חיפוש | מיידי, כל entity |
| T1 | light/switch `turn_on/off`; climate `turn_on/off/set_temperature (18–28°C)/set_hvac_mode/set_fan_mode` על entities ברשימה | מיידי + readback לפני דיווח הצלחה |
| T2 | media, cover, fan, scene, כל entity שאינו ברשימה | אישור אנושי (15 דק') |
| T3 | lock, alarm, automation, script, backup/restore, מחיקה, קונפיגורציה, כלי עטוף לא-`ha_call_service` | אישור לפי id מפורש (10 דק'); לא ב-`yes all` |

- אישור: `/approve <id>`, `/deny <id>` או `yes <id>` כהודעה שלמה בצ'אט המורשה; REST רק עם מפתח + loopback ישיר.
- כל approval קשור ל-requester, לפעולה ול-SHA-256 של ה-payload המדויק; שימוש יחיד; TTL; audit (`approval_audit`).
- ביצוע לעולם לא נשלח שוב: `executed` / `not_executed` / `failed` / `uncertain` (ראה S1–S2, S8). התאוששות מ-`uncertain` = פקודה חדשה + אישור חדש.
- `/pending` מציג גם פעולות `uncertain`.
- בהודעה על פעולה שממתינה לאישור (גם במסלול שהמודל יזם) מוצג לכל id התיאור שנבנה בשרת מה-payload המאומת (שדות שהמודל מספק מנוקים מ-markup ומוגבלי אורך), כדי שהמאשר יראה מה הוא מאשר. `yes all` עדיין מאשר פעולות T2 ממתינות (לא T3) — ראה R13.

---

## 6. זיכרון: התנהגות ובידוד

- כתיבה רק בכוונה מפורשת ("תזכור ש…", "remember that…"); תיקון, "תשכח ש…", "מה אתה זוכר עליי?" — דטרמיניסטי, ללא מודל. תיקון מותנה בצ'אט רגיל ("actually X, not Y") כותב רק כשיש שייכות ברורה לזיכרון קיים וחד-משמעית; אחרת הטקסט נשאר שיחה רגילה.
- בידוד לפי requester; זהות משותפת/לא ידועה → fail-closed (כולל `telegram:user:` ריק).
- "שמרתי" נאמר רק אחרי read-back; ביטוי לא נתמך מקבל תשובה כנה; claim שווא של המודל ("אזכור", "I'll remember", "שמרתי") נחסם גם כשהמשתמש לא ביקש לשמור (`guard_false_memory_claim`).
- הקשר זיכרון מוזרק כבלוק מסומן ומנוטרל; `explicit_memory.db` נוצר ב-0600 (נוצר עצלנית; עוד לא קיים בייצור).
- חילוץ אוטומטי נשאר כבוי; HanLP כבוי; ללא הצפנה ברמת היישום (הצפנת דיסק של ה-OS היא השכבה הנכונה למודל האיומים של שרת ביתי יחיד).

---

## 7. בדיקות

| שכבה | פקודה (מקוצר) | תוצאה |
|---|---|---|
| 1. בדיקות regression ממוקדות — 15 קבצים חדשים (1962 בדיקות) + 14 ששונו | `pytest <new+changed test files>` | **2614 passed** |
| 2–3. מודולים ששונו: security, smart_home, tools, agents, cli | `pytest tests/security tests/smart_home tests/tools tests/agents tests/cli` | **4286 passed**, 137 skipped |
| 2–3. channels + server | `pytest tests/channels tests/server` | **2881 passed**, 2 skipped |
| 4. Backend רחב לא-חי | `pytest tests -m "not live and not cloud and not slow" --ignore=tests/evals --ignore=tests/bench` | **11816 passed**, 233 skipped, 20 deselected, **0 failed** |
| 4. evals + bench לא-חי | `pytest tests/evals tests/bench -m "not live and not cloud and not slow"` | **670 passed**, 6 skipped, 14 deselected |
| 4. connectors (כולל live) | `pytest tests/connectors` | 482 passed, 5 skipped, **5 failed — כולם live/קיימים מראש (ראה למטה)** |
| 5. Ruff | `ruff check` על כל קבצי ה-Python ששונו/חדשים | **All checks passed** |
| בסיס להשוואה (דוח המשימה הראשונה) | ממוקד 5563 passed; רחב 9559 passed + 8 כשלים חיצוניים | לא נכשלה אף בדיקה שעברה קודם |

הערה: הרצה של `tests/cli` לפני `tests/channels/test_telegram_reliability.py` חשפה תלות בסדר (ה-CLI מנמיך את לוגר `openjarvis` ל-WARNING לכל התהליך); תוקן בקובץ הבדיקות (fixture שמחזיר את הרמה), ללא שינוי קוד ייצור.

### כשלים שסווגו — 13 בדיקות "live", **נכשלות זהה גם על ייצוא נקי של HEAD** (`git archive HEAD`) ולכן אינן רגרסיה

| בדיקות | סיבה | סיווג |
|---|---|---|
| `tests/engine/test_gemma_cpp.py::TestGemmaCppLive` (4) | `gemma.cpp model_path not configured` | תלות חיצונית חסרה |
| `tests/skills/test_integration_live.py` (4) | `No inference engine available` / קטלוג skills ריק בסביבת הבדיקה | live — דורש מנוע פעיל |
| `tests/connectors/test_new_connectors_live.py` (4: Oura, Strava, Spotify, Google Tasks) | חסרים קובצי credentials/OAuth | live credential |
| `tests/connectors/test_live_smoke.py::test_live_obsidian_full_pipeline` | `Authenticated requester identity is required` (מ-`632e57c6`, קדם לעבודה זו) | קיים מראש (פער בין הבדיקה להקשחה) |

לא דווח כ"עבר": 20 + 14 בדיקות שהוסרו בבחירת marker (live/cloud/slow) ו-239 skips. לא הורצו שוב סוויטות live שדורשות credentials.

---

## 8. Ruff

`uv run ruff check` על כל קבצי ה-Python ששונו וחדשים — **All checks passed**.
`ruff format` לא הורץ על קבצים משותפים (קיימת סטיית עיצוב ישנה ב-HEAD, כגון `routes.py`).

---

## 9. Review בלתי תלוי

**סבב 1 — שלושה Reviewers עצמאיים (read-only) על כל העץ**

| Reviewer | Critical | High | Medium | Low | טיפול |
|---|---|---|---|---|---|
| A — approvals / HA / REST | 0 | 1 (גילוי MCP עצל ללא תיוג) | 2 (מאשר עיוור; `failed` במקום `uncertain`) | 5 | כל ה-High/Medium תוקנו (S16–S18); L1–L3 תוקנו (S19–S20); L4, L5 תועדו (R16, R17) |
| B — מסירת Telegram | 0 | 0 | 4 (typing מחוץ ל-allowlist; תור התראות עם תוצאה עמומה; כשל ודאי אבוד; עלייה חוסמת) | 5 | M1, M2, M4 תוקנו (S21–S23); M3 תועד (R14); L5, L6, L8 תוקנו (S24–S25); L7 הובהר בקוד (R19); L9 תועד (R3) |
| C — זיכרון / ניתוב | 0 | 2 ("כיבוי כללי" בניסוח עקיף; שלילה עם `’`) | 6 | 6 | H1, H2, M1–M6 תוקנו (S26–S29); L3, L5 תוקנו; L1, L2, L4, L6 תועדו (R18) |

כל ממצא High/Medium תוקן עם בדיקת regression שנכשלת על הקוד הישן (אומת לפחות עבור S16, S26–S28), ללא שינוי בדיקות כדי "להסתיר" כשלים. שלוש בדיקות קיימות ב-`tests/agents/test_orchestrator.py` נכשלו בגלל חיזוק S16 (stub כלי HA שלא סומן עקף את המדיניות); הן הותאמו בהתאם (fixture מדיניות פתוחה רק לבדיקות ה-router) ולא הוחלשה אף בדיקת מדיניות.

**סבב 2 — review של התיקונים עצמם (delta), שני Reviewers**

| Reviewer | Critical | High | Medium | Low | טיפול |
|---|---|---|---|---|---|
| D — Telegram / זיכרון / מדיניות (התיקונים של סבב 1) | 0 | 0 | 3 (כשל-בתוך-payload ל-entity-less; claim guard לא מכסה נעילה/פתיחה; תיקון זיכרון keyless) | 6 | כל ה-Medium תוקנו (S30–S32); Low: regex שגיאות ומצבי מעבר תוקנו (S30), claim מזכרון עובדתי תוקן (S32); 3 Low של תור ההתראות תועדו (R20) |
| E — ניתוב דטרמיניסטי (התיקונים של סבב 1) | 0 | 3 (התאמה חלקית של qualifier; alias עוקף בדיקת מילים → "תכבה הכל ותשאיר את מזגן הסלון" כיבה את המזגן; הפועל/שם העצם `switch`) | 8 | 7 | כל ה-High ו-M1–M8 תוקנו בסבב אחרון (S26b), עם בדיקה לכל מחרוזת; 7 ה-Low תועדו (R15). לא נערך סבב review שלישי — ראה R15: ניתוב מבוסס regex אינו ניתן להשלמה מלאה, והכלל הנאכף הוא "בספק — לא כותבים" |

**מסקנה לקריטריון 12:** אין ממצא Critical/High ידוע שנשאר פתוח. כל ממצאי High/Medium של שני הסבבים תוקנו עם בדיקות; ה-Low שנותרו מפורטים בסעיף 12. **מגבלה:** התיקונים של סבב 2 בניתוב (E) לא עברו סבב review שלישי; הם נבדקו בבדיקות (כל מחרוזת של ה-reviewer) ובבדיקה ברמת הסוכן האמיתי (סעיף 2.3), לא בקריאה עצמאית נוספת.

---

## 10. מצב Git

- ענף: `fix/telegram-response-reliability`; HEAD: `f8fed2d6` ("docs(delivery): add status fix report")
- 38 קבצים משתנים (+6973 / −1442 שורות), 30 קבצים חדשים; 0 staged; stash אחד קיים (לא נגעתי)
- ללא commit / push / reset / clean / stash / rebase / merge

## 11. קבצים ששונו ומטרתם

**קוד (עיקרי)**
- `tools/approval_store.py`, `tools/approval_execution.py` (חדש) — מכונת מצבים, ליס, תוצאות סופיות, נתיב ביצוע יחיד.
- `tools/proactive_tools.py` — דקדוק אישור קפדני, executors עם תוצאות מפורשות.
- `smart_home/policy.py` — מדיניות HA מרכזית, tiers, readback, outcome classes.
- `tools/_stubs.py`, `agents/_stubs.py`, `tools/mcp_adapter.py` — choke point ב-`ToolExecutor`, חסימת כלים אנושיים, `error_kind`.
- `server/approval_routes.py`, `server/auth_middleware.py` — זהות REST fail-closed.
- `server/channel_bridge.py`, `server/session_store.py`, `channels/telegram.py`, `server/routes.py` — אישורים, נתב דטרמיניסטי, ledger מסירה, שחזור, 409, `/v1/channels/status`.
- `server/explicit_memory.py` (חדש), `tools/memory_manage.py`, `tools/user_profile_manage.py` — זיכרון מפורש בלבד.
- `agents/orchestrator.py` (−705 שורות ישנות), `agents/_ha_commands.py`, `agents/_utility_commands.py`, `smart_home/intents.py` (חדשים), `tools/current_datetime.py` (חדש), `tools/calculator.py` — ניתוב ושירותים.
- `cli/serve.py` — סינון כלי channel, שחזור approvals בעלייה.
- `agents/proactive_agent.py`, `system/orchestrator.py`, `security/capabilities.py`, `tools/__init__.py` — תמיכה.
**תיעוד:** `docs/local-jarvis.md` (HA, סמנטיקת מסירה, אימות API), `docs/delivery/*`.
**בדיקות:** 15 קבצים חדשים (1962 בדיקות) ו-14 ששונו.

---

## 12. סיכונים שנותרו ולמה

| # | סיכון | חומרה | סיבה שנשאר |
|---|---|---|---|
| R1 | **מפתח ה-API המוגדר אינו נאכף בייצור.** `ServerConfig` אין לו שדה `auth`, ולכן `resolve_server_api_key("", config=cfg)` מחזיר ריק כשמועבר אובייקט config; `/v1/*` נגיש ללא אישורים (נבדק חי: 200). תיעוד קודם טען אחרת (תוקן) | בינונית (קיים מראש; השרת על `127.0.0.1` בלבד) | אכיפה משנה את חוזה ה-API לכל הקוראים (צ'אט בדפדפן, `rest_command` של HA, סקריפטים) — דורש החלטה והרשאה. REST approve סגור גם בלי זה |
| R2 | התיקונים אינם פרוסים; בייצור פועלת הבנייה הקודמת (כולל נתיב self-approval ב-REST) | בינונית עד שתתבצע פריסה | דורש הפעלה מחדש מאושרת |
| R3 | עדכון Telegram שממתין לנעילת ה-session ב-adapter בזמן קריסה אינו ב-ledger עדיין ואובד בשקט | נמוכה | נדרש hook ב-adapter לפני הנעילה; חלון צר (הודעות עוקבות + קריסה) |
| R4 | 5xx נשלח שוב פעמיים → כפילות אפשרית אם Telegram כבר עיבד (וגם תור ההתראות עד 3 ניסיונות אחרי כשל *ודאי*) | נמוכה | ה-API אינו מספק idempotency |
| R5 | קריסה בין כתיבת `send_attempted` לקריאת ה-HTTP נרשמת `delivery_unknown` | נמוכה | שמרני במכוון — לא נשלח שוב |
| R6 | ה-REST/web agent עדיין עם `memory_store`/`memory_manage`/`user_profile_manage`; שורות ישנות ב-`memory.db` עדיין מוזרקות (`context_from_memory=true`) | נמוכה–בינונית | שינוי קונפיגורציה/כלים עלול לפגוע בזרימות קיימות — דורש הרשאה |
| R7 | T1 כולל `switch.smart_plug_socket` (מחובר ל-LED), `set_hvac_mode`/`set_fan_mode` | נמוכה | הפיכים; החלטת מוצר |
| R8 | אין אכיפת קידומת `homeassistant_*` ברמת ה-store (רק ב-`QueueActionTool` וב-`ProactiveAgent`; ל-channel agent אין `queue_action`) | נמוכה (defense in depth) | נוסף לרשימת שיפורים |
| R9 | קבצי `memory.db`, `agents.db`, `digest.db` בהרשאות 644 בתוך `~/.openjarvis` (700) | נמוכה | `chmod 600` — המלצה בלבד, לא בוצע |
| R10 | זיכרון לפי requester ולא לפי צ'אט; ביטויים כמו "keep track of my expenses" ובקשות קבורות במשפט ארוך אינם נכתבים מראש (ה-guard חל) | נמוכה | מחוץ להיקף |
| R11 | אם `handle_incoming` זורק חריגה — השורה `delivery_failed` והמשתמש לא מקבל תשובה (כמו קודם) | נמוכה | גלוי ב-ledger; לא הורחב היקף |
| R12 | Live: 409 אמיתי, flood control, redelivery אחרי קריסה — נבדקו רק עם fakes/sockets מקומיים | — | לא מפעילים poller שני מול הבוט האמיתי |
| R13 | `yes all` מאשר את כל פעולות T2 הממתינות (לא T3). ההודעה מציגה כעת תיאור לכל פעולה, אך אין הגבלה ל-ids שהוצגו בהודעה האחרונה | נמוכה–בינונית | החלטת מוצר קיימת ("T3 לא ב-bulk"); המלצה: להגביל ל-ids שהוצגו |
| R14 | תשובה חיה ש-`delivery_failed` סופית (429 > 10 ש', ניתוק רשת ארוך) אינה נשלחת שוב ולא נשלחת הודעה למשתמש; אחרי הפסקת חשמל ארוכה שליחה חוזרת/הודעת שחזור נכשלות ויוצאות מהתור אחרי 3 ניסיונות | נמוכה | התשובה נשמרת בהיסטוריה ונרשם `reply_not_delivered`; retry מאוחר דורש תכנון תור נפרד |
| R15 | נתב דטרמיניסטי מבוסס regex — לא ניתן להשלמה מלאה: נשארו (Low) בלי תיקון: חלון שלילה שחוצה פסיק, "turn off the light?" מקבל תשובת "זו שאלה", qualifier של תו אחד ("light 2"), "raise the AC by 2 degrees", "I always turn off my phone at night", מפרידי zero-width. `set_temperature` מול מזגן יחיד עם qualifier לא מוכר עדיין נכתב; ישויות ששמן כולל שם-עצם של מכשיר אחר ("Window lamp") נגישות רק דרך alias/entity id. הכלל הנאכף: בספק — `not_found`/`clarify`/no_action, לא ניחוש | נמוכה (light/switch הפיכים; media ו-climate שאינם ברשימה דורשים אישור) | סבבי review 1+2 סגרו את כל ה-High/Medium; סבב 3 לא בוצע |
| R16 | זהות REST "direct": reverse proxy מקומי שמסיר headers ומשכתב Host ל-loopback ייראה ישיר | נמוכה (סביבתי) | מתועד; אין proxy כזה היום (Jarvis על `127.0.0.1`) |
| R17 | `TOOL_CALL_START` מפרסם ארגומנטים גולמיים (כולל `code` של מנעול) ל-traces לפני ה-guard | נמוכה (קיים מראש) | מחוץ להיקף; מומלץ לטשטש ארגומנטים רגישים ב-collector |
| R18 | מחשבון: אם מותקן `openjarvis_rust.CalculatorTool` ההגנות אינן חלות (לא מותקן ב-venv); `current_datetime` משתמש באזור הזמן של המארח (לא `[system_prompt] timezone`); תקציב הזמן להודעה אינו כולל כל הרצת כלי; `shared_file_write_blocked` לא פועל ב-batches מקביליים (ל-channel agent אין את הכלים) | נמוכה | מתועד; ללא השפעה בקונפיגורציה הנוכחית |
| R19 | `requester_ref` ב-ledger הוא pseudonym של 12 תווי hash — לא סוד; אין route שחושף אותו | נמוכה | תועד בקוד |
| R20 | תור ההתראות (קיים מראש, Low): שורה יכולה להישאר ללא retry אם timer ירה לפני שורה מאוחרת; חריגת store באמצע drain קוטעת מעבר; נתיב האירועים אינו תחת `_drain_lock` (חלון צר לכפילות); כישלון ב-`mark_notification_unknown` משאיר שורה כשירה ל-retry | נמוכה | סמנטיקת at-least-once מוגבלת של התור; תיקון מלא דורש תכנון claim לכל שורה |
| R21 | claim guard: כתיבה מוצלחת של מכשיר אחד מכשירה claim על מכשיר אחר באותה הודעה ("תכבה את האור ותנעל את הדלת") | נמוכה | התאמת דומיין claim↔כתיבה אינה מיושמת |

---

## 13. הרשאות שנדרשות מהמשתמש (מינימום, בסדר עדיפות)

1. **הפעלה מחדש אחת של `openjarvis-local.service`** כדי לפרוס את העץ המאומת (אין בלי זה תיקון בייצור). מה יקרה ומה אאמת אחרי:
   - בעלייה: נוצרת טבלת `channel_delivery_ledger` ב-`sessions.db` (תוספת בלבד), פעולות `executing` ישנות ב-`approvals.db` נסגרות כ-`uncertain` ולא מורצות שוב; `explicit_memory.db` ייווצר עצלנית בפקודת זיכרון ראשונה.
   - אימות (קריאה בלבד + הודעה אחת שאתה שולח): `systemctl --user is-active`, PID חדש, `/health`, אין traceback ב-journal, `GET /v1/channels/status` עם שדה `delivery`; אחרי הודעה אחת מהצ'אט הפרטי המורשה — שורת ledger במצב `delivered` עם correlation (`tg-<update_id>`) ו-message id. **ללא כתיבות HA, ללא poller שני, ללא הודעות לצ'אטים אחרים.**
   - אין rollback אוטומטי: העץ אינו committed (לא ביצעתי commit). אם תרצה אפשרות חזרה, שמור snapshot (commit/branch) לפני ההפעלה — החלטה שלך.
2. **החלטה על אכיפת מפתח ה-API (R1):** `OPENJARVIS_API_KEY` בסביבת השירות, או תיקון הטעינה מהקונפיגורציה. השפעה: צ'אט בדפדפן, `rest_command` של HA וסקריפטים יצטרכו `Authorization: Bearer`. עד אז REST approve נשאר סגור (403) ללא מפתח מאומת.
3. **אופציונלי (R6, R9, R13):** הסרת `memory_store`/`memory_manage`/`user_profile_manage` מ-`[agent].tools` ו-`[tools].enabled`; ביטול `context_from_memory` או ניקוי שורות ישנות; `chmod 600` על קבצי ה-DB; הגבלת `yes all` ל-ids שהוצגו.
