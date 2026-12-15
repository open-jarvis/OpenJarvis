"""Minimal local web chat interface for the Jarvis API server."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

chat_ui_router = APIRouter()

CHAT_UI_HTML = """<!doctype html>
<html lang="he" dir="rtl">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Jarvis - עוזר בית חכם</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #08111f;
      --panel: #111d2e;
      --panel-2: #17263a;
      --line: #263a55;
      --text: #edf4ff;
      --muted: #9fb0c7;
      --accent: #38bdf8;
      --ok: #22c55e;
      --warn: #f59e0b;
      --danger: #f87171;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: radial-gradient(circle at top, #13243a 0, var(--bg) 55%);
      color: var(--text);
      font: 16px/1.55 system-ui, -apple-system, "Segoe UI", sans-serif;
    }
    .shell {
      width: min(980px, calc(100% - 28px));
      margin: 0 auto;
      padding: 24px 0;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 16px;
    }
    h1 { margin: 0; font-size: 24px; }
    .status-row {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
    }
    .pill {
      border: 1px solid var(--line);
      background: var(--panel);
      border-radius: 999px;
      padding: 6px 10px;
      color: var(--muted);
      font-size: 13px;
    }
    .pill strong { color: var(--text); }
    .pill.ok strong { color: var(--ok); }
    .pill.warn strong { color: var(--warn); }
    .grid {
      display: grid;
      grid-template-columns: minmax(0, 1fr) 260px;
      gap: 14px;
    }
    .panel {
      border: 1px solid var(--line);
      background: rgba(17, 29, 46, 0.94);
      border-radius: 16px;
      box-shadow: 0 16px 44px rgba(0, 0, 0, 0.22);
    }
    .chat { min-height: 680px; display: flex; flex-direction: column; }
    .messages {
      flex: 1;
      overflow-y: auto;
      padding: 18px;
      min-height: 520px;
      max-height: calc(100vh - 210px);
    }
    .message {
      max-width: 82%;
      margin: 8px 0;
      padding: 11px 13px;
      border-radius: 14px;
      white-space: pre-wrap;
    }
    .message.user {
      margin-inline-start: auto;
      background: #124e70;
      border: 1px solid #1b6d94;
    }
    .message.assistant {
      margin-inline-end: auto;
      background: var(--panel-2);
      border: 1px solid var(--line);
    }
    .message.error {
      border-color: rgba(248, 113, 113, 0.55);
      color: #fecaca;
    }
    .composer {
      display: flex;
      gap: 8px;
      border-top: 1px solid var(--line);
      padding: 12px;
    }
    input, textarea, button {
      font: inherit;
    }
    textarea {
      flex: 1;
      min-height: 48px;
      max-height: 150px;
      resize: vertical;
      direction: rtl;
      border: 1px solid var(--line);
      border-radius: 10px;
      background: #0b1523;
      color: var(--text);
      padding: 10px 12px;
    }
    button {
      border: 0;
      border-radius: 10px;
      background: var(--accent);
      color: #04111b;
      font-weight: 700;
      padding: 10px 16px;
      cursor: pointer;
    }
    button:disabled { opacity: 0.55; cursor: wait; }
    .side { padding: 14px; }
    .side h2 { margin: 0 0 10px; font-size: 15px; }
    .field { margin-bottom: 12px; }
    .field label {
      display: block;
      margin-bottom: 5px;
      color: var(--muted);
      font-size: 13px;
    }
    .field input {
      width: 100%;
      direction: ltr;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #0b1523;
      color: var(--text);
      padding: 8px 10px;
    }
    .side button { width: 100%; }
    .hint {
      margin-top: 10px;
      color: var(--muted);
      font-size: 12px;
    }
    @media (max-width: 800px) {
      .grid { grid-template-columns: 1fr; }
      .side { order: -1; }
      .chat { min-height: 600px; }
      .messages { max-height: 440px; }
    }
  </style>
</head>
<body>
  <main class="shell">
    <header>
      <h1>Jarvis</h1>
      <div class="status-row">
        <span class="pill" id="health-pill">Health: <strong>בודק...</strong></span>
        <span class="pill" id="model-pill">מודל: <strong>--</strong></span>
        <span class="pill" id="channel-pill">WhatsApp: <strong>--</strong></span>
      </div>
    </header>

    <div class="grid">
      <section class="panel chat">
        <div class="messages" id="messages" aria-live="polite">
          <div class="message assistant">
            שלום. אפשר לשאול שאלות, לבדוק מצב Home Assistant
            או לבקש פעולה מפורשת והפיכה.
          </div>
        </div>
        <form class="composer" id="chat-form">
          <textarea id="prompt" rows="2"
            placeholder="לדוגמה: מה מצב האור מעל הדלת?" required></textarea>
          <button id="send" type="submit">שליחה</button>
        </form>
      </section>

      <aside class="panel side">
        <h2>חיבור מקומי מאובטח</h2>
        <div class="field">
          <label for="api-key">Jarvis API key</label>
          <input id="api-key" type="password" autocomplete="off"
            placeholder="oj_sk_...">
        </div>
        <button id="save-key" type="button">שמירת מפתח בדפדפן</button>
        <p class="hint">
          המפתח נשמר ב־localStorage של הדפדפן הזה.
          רשת LAN זו אינה HTTPS. העדיפו Tailscale HTTPS או Loopback
          ואל תשתפו מפתח ברשת ציבורית.
        </p>
      </aside>
    </div>
  </main>

  <script>
    const messages = document.getElementById('messages');
    const form = document.getElementById('chat-form');
    const prompt = document.getElementById('prompt');
    const send = document.getElementById('send');
    const keyInput = document.getElementById('api-key');
    keyInput.value = localStorage.getItem('jarvis-api-key') || '';
    let conversationHistory = [];

    function headers() {
      const key = localStorage.getItem('jarvis-api-key') || '';
      return key
        ? {'Authorization': 'Bearer ' + key, 'Content-Type': 'application/json'}
        : {'Content-Type': 'application/json'};
    }

    function setPill(id, cls, label, value) {
      const el = document.getElementById(id);
      el.className = 'pill ' + (cls || '');
      el.replaceChildren(document.createTextNode(label + ' '));
      const strong = document.createElement('strong');
      strong.textContent = String(value);
      el.append(strong);
    }

    async function refreshStatus() {
      try {
        const health = await fetch('/health');
        setPill(
          'health-pill',
          health.ok ? 'ok' : 'warn',
          'Health:',
          health.ok ? 'פעיל' : 'בעיה'
        );
      } catch (_) {
        setPill('health-pill', 'warn', 'Health:', 'לא נגיש');
      }

      try {
        const info = await fetch('/v1/info', {headers: headers()});
        if (info.ok) {
          const data = await info.json();
          setPill('model-pill', 'ok', 'מודל:', data.model || '--');
        } else {
          setPill('model-pill', 'warn', 'מודל:', 'נדרש key');
        }
      } catch (_) {
        setPill('model-pill', 'warn', 'מודל:', 'לא נגיש');
      }

      try {
        const channels = await fetch('/v1/channels/status', {headers: headers()});
        if (channels.ok) {
          const data = await channels.json();
          const text = data.status === 'not_configured' ? 'כבוי' : data.status;
          setPill(
            'channel-pill',
            text === 'כבוי' ? 'warn' : 'ok',
            'WhatsApp:',
            text
          );
        } else {
          setPill('channel-pill', 'warn', 'WhatsApp:', 'נדרש key');
        }
      } catch (_) {
        setPill('channel-pill', 'warn', 'WhatsApp:', 'לא נגיש');
      }
    }

    document.getElementById('save-key').addEventListener('click', () => {
      const key = keyInput.value.trim();
      if (!key) {
        localStorage.removeItem('jarvis-api-key');
        alert('מפתח נמחק מהדפדפן.');
      } else {
        localStorage.setItem('jarvis-api-key', key);
        alert('המפתח נשמר בדפדפן המקומי.');
      }
      refreshStatus();
    });

    function addMessage(role, text, isError) {
      const el = document.createElement('div');
      el.className = 'message ' + role + (isError ? ' error' : '');
      el.textContent = text;
      messages.appendChild(el);
      messages.scrollTop = messages.scrollHeight;
      return el;
    }

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const text = prompt.value.trim();
      if (!text) return;
      if (!localStorage.getItem('jarvis-api-key')) {
        addMessage(
          'assistant',
          'נדרש להכניס ולהשמור את Jarvis API key בפאנל בצד שמאל.',
          true
        );
        keyInput.focus();
        return;
      }

      addMessage('user', text);
      conversationHistory.push({role: 'user', content: text});
      if (conversationHistory.length > 20) {
        conversationHistory = conversationHistory.slice(-20);
      }
      prompt.value = '';
      send.disabled = true;
      const waiting = addMessage('assistant', 'Jarvis חושב...');
      try {
        const response = await fetch('/v1/chat/completions', {
          method: 'POST',
          headers: headers(),
          body: JSON.stringify({
            model: 'qwen3.5:4b',
            messages: conversationHistory.slice(),
            stream: false,
            temperature: 0.2,
            max_tokens: 256
          })
        });
        let data = {};
        try {
          data = await response.json();
        } catch (_) {}
        waiting.remove();
        if (!response.ok) {
          addMessage(
            'assistant',
            'שגיאה (' + response.status + '): '
              + (data.detail || 'הבקשה נדחתה'),
            true
          );
          return;
        }
        const reply = data.choices?.[0]?.message?.content || 'לא התקבלה תשובה.';
        addMessage('assistant', reply);
        conversationHistory.push({role: 'assistant', content: reply});
        if (conversationHistory.length > 20) {
          conversationHistory = conversationHistory.slice(-20);
        }
      } catch (error) {
        waiting.remove();
        addMessage('assistant', 'שגיאת חיבור: ' + (error.message || error), true);
      } finally {
        send.disabled = false;
        prompt.focus();
      }
    });

    refreshStatus();
  </script>
</body>
</html>"""


@chat_ui_router.get("/", include_in_schema=False)
@chat_ui_router.get("/chat", include_in_schema=False)
async def chat_ui() -> HTMLResponse:
    """Serve the local browser chat interface."""
    return HTMLResponse(content=CHAT_UI_HTML)


__all__ = ["chat_ui_router"]
