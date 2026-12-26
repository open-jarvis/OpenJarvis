import { afterEach, describe, expect, it, vi } from 'vitest';
import { streamChat } from './sse';

vi.mock('./api', () => ({ getBase: () => '', authHeaders: (headers: unknown) => headers }));
vi.mock('./timezone', () => ({ timeZoneHeaders: () => ({}) }));

afterEach(() => vi.unstubAllGlobals());

describe('live chat SSE', () => {
  it('preserves custom event names across network chunks and CRLF', async () => {
    const fragments = [
      'event: agent_pre',
      'view\r\n',
      'data: {"delta":"hello"}\r\n\r\n',
      'event: tool_call_start\n',
      'data: {"tool":"retrieval"}\n\n',
      'data: [DONE]\r\n\r\n',
    ];
    const encoder = new TextEncoder();
    const fetchMock = vi.fn(async (_url: string, _init: RequestInit) => new Response(new ReadableStream({
      start(controller) {
        for (const fragment of fragments) controller.enqueue(encoder.encode(fragment));
        controller.close();
      },
    })));
    vi.stubGlobal('fetch', fetchMock);
    const events = [];
    for await (const event of streamChat({ model: 'qwen3.5:27b', messages: [], stream: true })) {
      events.push(event);
    }
    expect(JSON.parse(String(fetchMock.mock.calls[0][1].body)).jarvis_live).toBe(true);
    expect(events).toEqual([
      { event: 'agent_preview', data: '{"delta":"hello"}' },
      { event: 'tool_call_start', data: '{"tool":"retrieval"}' },
    ]);
  });
});
