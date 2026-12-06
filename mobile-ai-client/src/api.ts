import {
  ConnectionTestResult,
  PendingApproval,
  ReasoningEffort,
  RequestMetrics,
  SavingsInfo,
  ServerInfo,
  ServerMode,
  ToolCallRecord,
} from './types';

export function normalizeBaseUrl(url: string): string {
  let cleaned = (url || '').trim().replace(/\/+$/, '');
  if (!cleaned.startsWith('http://') && !cleaned.startsWith('https://')) {
    cleaned = `http://${cleaned}`;
  }
  return cleaned;
}

export function buildHeaders(
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Record<string, string> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'application/json, text/event-stream',
  };
  if (apiKey && apiKey.trim().length > 0) {
    const key = apiKey.trim();
    headers['Authorization'] = key.startsWith('Bearer ') ? key : `Bearer ${key}`;
  }
  if (cfClientId && cfClientId.trim().length > 0) {
    headers['CF-Access-Client-Id'] = cfClientId.trim();
  }
  if (cfClientSecret && cfClientSecret.trim().length > 0) {
    headers['CF-Access-Client-Secret'] = cfClientSecret.trim();
  }
  return headers;
}

export async function fetchModels(
  serverUrl: string,
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Promise<string[]> {
  const base = normalizeBaseUrl(serverUrl);
  const endpoint = `${base}/v1/models`;

  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);

  try {
    const res = await fetch(endpoint, {
      method: 'GET',
      headers: buildHeaders(apiKey, cfClientId, cfClientSecret),
      signal: controller.signal,
    });
    clearTimeout(timer);

    if (!res.ok) {
      throw new Error(`HTTP ${res.status}: ${res.statusText}`);
    }

    const json = await res.json();
    if (Array.isArray(json.data)) {
      return json.data.map((m: any) => m.id || m.name).filter(Boolean);
    } else if (Array.isArray(json.models)) {
      return json.models.map((m: any) => m.name || m.model || m.id).filter(Boolean);
    }
    return [];
  } catch (err: any) {
    clearTimeout(timer);
    throw err;
  }
}

export async function fetchServerInfo(
  serverUrl: string,
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Promise<ServerInfo | null> {
  const base = normalizeBaseUrl(serverUrl);
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 3000);

  try {
    const res = await fetch(`${base}/v1/info`, {
      method: 'GET',
      headers: buildHeaders(apiKey, cfClientId, cfClientSecret),
      signal: controller.signal,
    });
    clearTimeout(timer);
    if (!res.ok) return null;
    const json = await res.json();
    if (json && typeof json === 'object' && ('engine' in json || 'agent' in json)) {
      return json as ServerInfo;
    }
    return null;
  } catch {
    clearTimeout(timer);
    return null;
  }
}

export async function fetchSavings(
  serverUrl: string,
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Promise<SavingsInfo | null> {
  const base = normalizeBaseUrl(serverUrl);
  try {
    const res = await fetch(`${base}/v1/savings`, {
      method: 'GET',
      headers: buildHeaders(apiKey, cfClientId, cfClientSecret),
    });
    if (!res.ok) return null;
    return (await res.json()) as SavingsInfo;
  } catch {
    return null;
  }
}

export async function fetchPendingApprovals(
  serverUrl: string,
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Promise<PendingApproval[]> {
  const base = normalizeBaseUrl(serverUrl);
  try {
    const res = await fetch(`${base}/v1/approvals/pending`, {
      method: 'GET',
      headers: buildHeaders(apiKey, cfClientId, cfClientSecret),
    });
    if (!res.ok) return [];
    const json = await res.json();
    return Array.isArray(json.actions) ? json.actions : [];
  } catch {
    return [];
  }
}

export async function respondToApproval(
  serverUrl: string,
  actionId: string,
  decision: 'approve' | 'deny',
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Promise<boolean> {
  const base = normalizeBaseUrl(serverUrl);
  try {
    const res = await fetch(`${base}/v1/approvals/${encodeURIComponent(actionId)}/${decision}`, {
      method: 'POST',
      headers: buildHeaders(apiKey, cfClientId, cfClientSecret),
    });
    return res.ok;
  } catch {
    return false;
  }
}

export async function searchWebForContext(
  query: string,
  tavilyApiKey?: string
): Promise<string | null> {
  const trimmed = query.trim();
  if (!trimmed) return null;

  try {
    // Use Tavily if user configured an API key
    if (tavilyApiKey && tavilyApiKey.trim()) {
      const res = await fetch('https://api.tavily.com/search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          api_key: tavilyApiKey.trim(),
          query: trimmed,
          max_results: 4,
          include_answer: true,
        }),
      });
      if (res.ok) {
        const data = await res.json();
        const snippets: string[] = [];
        if (data.answer) snippets.push(`Summary: ${data.answer}`);
        if (Array.isArray(data.results)) {
          for (const r of data.results.slice(0, 4)) {
            snippets.push(`- [${r.title}](${r.url}): ${r.content}`);
          }
        }
        if (snippets.length > 0) return snippets.join('\n');
      }
    }

    // Fallback: DuckDuckGo Instant Answer API (free, no key required)
    const ddgRes = await fetch(
      `https://api.duckduckgo.com/?q=${encodeURIComponent(trimmed)}&format=json&no_html=1&skip_disambig=1`
    );
    if (ddgRes.ok) {
      const ddg = await ddgRes.json();
      const parts: string[] = [];
      if (ddg.AbstractText) {
        parts.push(`Summary (${ddg.AbstractSource || 'Web'}): ${ddg.AbstractText}`);
      }
      if (ddg.Answer) {
        parts.push(`Direct Answer: ${ddg.Answer}`);
      }
      if (Array.isArray(ddg.RelatedTopics)) {
        for (const t of ddg.RelatedTopics.slice(0, 3)) {
          if (t.Text) parts.push(`- ${t.Text}`);
        }
      }
      if (parts.length > 0) return parts.join('\n');
    }
    return null;
  } catch {
    return null;
  }
}

export async function testConnection(
  serverUrl: string,
  apiKey?: string,
  cfClientId?: string,
  cfClientSecret?: string
): Promise<ConnectionTestResult> {
  const start = Date.now();
  try {
    const [models, info] = await Promise.all([
      fetchModels(serverUrl, apiKey, cfClientId, cfClientSecret),
      fetchServerInfo(serverUrl, apiKey, cfClientId, cfClientSecret),
    ]);
    const latency = Date.now() - start;
    const serverMode: ServerMode = info ? 'openjarvis' : 'ollama';
    return {
      success: true,
      latencyMs: latency,
      models,
      serverMode,
      serverInfo: info || undefined,
    };
  } catch (err: any) {
    const latency = Date.now() - start;
    return {
      success: false,
      latencyMs: latency,
      models: [],
      serverMode: 'unknown',
      error: err.message || 'Connection failed',
    };
  }
}

export interface StreamChatOptions {
  serverUrl: string;
  apiKey?: string;
  cfClientId?: string;
  cfClientSecret?: string;
  model: string;
  messages: { role: string; content: string }[];
  temperature?: number;
  reasoningEffort?: ReasoningEffort;
  onChunk: (
    contentChunk: string,
    reasoningChunk?: string,
    toolCallsSnapshot?: ToolCallRecord[]
  ) => void;
  onDone: (
    fullContent: string,
    fullReasoning: string,
    metrics: RequestMetrics,
    toolCalls?: ToolCallRecord[]
  ) => void;
  onError: (error: Error) => void;
}

export function streamChatCompletion(options: StreamChatOptions): () => void {
  const {
    serverUrl,
    apiKey,
    cfClientId,
    cfClientSecret,
    model,
    messages,
    temperature = 0.7,
    reasoningEffort = 'none',
    onChunk,
    onDone,
    onError,
  } = options;

  const base = normalizeBaseUrl(serverUrl);
  const endpoint = `${base}/v1/chat/completions`;

  const xhr = new XMLHttpRequest();
  const requestStartTime = Date.now();
  let firstTokenTime: number | null = null;
  let seenIndex = 0;
  let lineBuffer = '';
  let fullContent = '';
  let fullReasoning = '';
  const toolCallsMap = new Map<number, ToolCallRecord>();
  let isCompleted = false;

  const buildMetrics = (): RequestMetrics => ({
    totalMs: Date.now() - requestStartTime,
    ttftMs: firstTokenTime !== null ? firstTokenTime - requestStartTime : undefined,
  });

  const getToolCallsSnapshot = (): ToolCallRecord[] | undefined => {
    if (toolCallsMap.size === 0) return undefined;
    return Array.from(toolCallsMap.values());
  };

  const payload = JSON.stringify({
    model,
    messages,
    temperature,
    ...(reasoningEffort ? { reasoning_effort: reasoningEffort } : {}),
    stream: true,
  });

  const finishStream = () => {
    if (isCompleted) return;
    isCompleted = true;
    const finalizedTools = getToolCallsSnapshot()?.map((t) => ({
      ...t,
      status: 'completed' as const,
    }));
    onDone(fullContent, fullReasoning, buildMetrics(), finalizedTools);
  };

  const processChunk = (chunk: string, flush = false) => {
    lineBuffer += chunk;
    const lines = lineBuffer.split('\n');
    lineBuffer = flush ? '' : (lines.pop() || '');

    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith(':')) continue;

      if (trimmed === 'data: [DONE]') {
        finishStream();
        return;
      }

      if (trimmed.startsWith('data: ')) {
        const jsonStr = trimmed.slice(6).trim();
        try {
          const parsed = JSON.parse(jsonStr);
          const choice = parsed.choices?.[0];
          const delta = choice?.delta;

          if (delta) {
            const content = delta.content || '';
            const reasoning = delta.reasoning || '';

            if (content) fullContent += content;
            if (reasoning) fullReasoning += reasoning;

            if (Array.isArray(delta.tool_calls)) {
              for (const tc of delta.tool_calls) {
                const idx = typeof tc.index === 'number' ? tc.index : 0;
                const existing = toolCallsMap.get(idx) || {
                  id: tc.id || `tc_${idx}`,
                  name: tc.function?.name || 'tool',
                  arguments: '',
                  status: 'running' as const,
                };
                if (tc.id) existing.id = tc.id;
                if (tc.function?.name) existing.name = tc.function.name;
                if (tc.function?.arguments) existing.arguments += tc.function.arguments;
                toolCallsMap.set(idx, existing);
              }
            }

            if (content || reasoning || delta.tool_calls) {
              if (firstTokenTime === null) {
                firstTokenTime = Date.now();
              }
              onChunk(content, reasoning, getToolCallsSnapshot());
            }
          }

          if (choice?.finish_reason && choice.finish_reason !== null) {
            finishStream();
          }
        } catch {
          // Ignore malformed partial JSON lines
        }
      }
    }
  };

  xhr.open('POST', endpoint, true);

  const headers = buildHeaders(apiKey, cfClientId, cfClientSecret);
  for (const [key, value] of Object.entries(headers)) {
    xhr.setRequestHeader(key, value);
  }

  xhr.onprogress = () => {
    const text = xhr.responseText;
    const newText = text.slice(seenIndex);
    seenIndex = text.length;
    processChunk(newText);
  };

  xhr.onreadystatechange = () => {
    if (xhr.readyState === XMLHttpRequest.DONE) {
      if (xhr.status >= 200 && xhr.status < 300) {
        const text = xhr.responseText;
        if (text.length > seenIndex) {
          processChunk(text.slice(seenIndex), true);
        } else if (lineBuffer.length > 0) {
          processChunk('', true);
        }
        finishStream();
      } else if (xhr.status !== 0) {
        if (!isCompleted) {
          onError(new Error(`Server returned HTTP ${xhr.status}: ${xhr.statusText || 'Error'}`));
        }
      }
    }
  };

  xhr.onerror = () => {
    if (!isCompleted) {
      onError(new Error('Network error or server unreachable. Please check Tailscale IP/URL.'));
    }
  };

  xhr.ontimeout = () => {
    if (!isCompleted) {
      onError(new Error('Request timed out.'));
    }
  };

  xhr.send(payload);

  return () => {
    isCompleted = true;
    try {
      xhr.abort();
    } catch (_) {}
  };
}
