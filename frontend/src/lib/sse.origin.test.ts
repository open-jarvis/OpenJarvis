import { describe, expect, it } from 'vitest';
import { originHeaders } from './sse';

describe('originHeaders', () => {
  it('sends the identifiers only when both ids exist', () => {
    expect(originHeaders({ conversationId: 'c1', messageId: 'm1' })).toEqual({
      'X-OJ-Conversation': 'c1',
      'X-OJ-Message': 'm1',
      'X-OJ-Channel': 'texto',
    });
    expect(originHeaders({ conversationId: 'c1', messageId: 'm1', channel: 'voz' })['X-OJ-Channel']).toBe('voz');
    expect(originHeaders({ conversationId: '', messageId: 'm1' })).toEqual({});
    expect(originHeaders(undefined)).toEqual({});
  });
});
