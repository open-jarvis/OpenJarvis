import { useEffect, useState } from 'react';
import { RefreshCw, Radio, Send } from 'lucide-react';
import { authHeaders, getBase } from '../lib/api';

interface TelegramMessage {
  role: string;
  content: string;
  correlation_id?: string;
  action_outcome?: string;
}

interface TelegramSession {
  sender_id: string;
  channel_type: string;
  conversation_history: TelegramMessage[];
  notification_recipient?: string;
  requester_id?: string;
  owner_id?: string;
  pending_response?: string;
  created_at?: string;
  updated_at?: string;
}

interface TelegramActivityResponse {
  channel: string;
  sessions: TelegramSession[];
  error?: string;
}

function formatTimestamp(value?: string): string {
  if (!value) return '';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString('en-US', {
    hour12: false,
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function senderLabel(senderId: string): string {
  if (!senderId) return 'Unknown sender';
  if (senderId.length > 24) return `${senderId.slice(0, 12)}…`;
  return senderId;
}

export function TelegramPage() {
  const [sessions, setSessions] = useState<TelegramSession[]>([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);
  const [lastUpdated, setLastUpdated] = useState<Date | null>(null);

  const refresh = async () => {
    setLoading(true);
    try {
      const base = getBase();
      const response = await fetch(
        `${base}/v1/channels/telegram/activity?limit=50`,
        { headers: authHeaders() },
      );
      if (!response.ok) {
        throw new Error(`Activity unavailable (${response.status})`);
      }
      const data = (await response.json()) as TelegramActivityResponse;
      setSessions(data.sessions || []);
      setError(data.error || '');
      setLastUpdated(new Date());
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Activity unavailable');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refresh();
    const interval = window.setInterval(() => void refresh(), 5000);
    return () => window.clearInterval(interval);
  }, []);

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="max-w-5xl mx-auto">
        <header className="mb-6 flex items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-2">
              <Radio size={18} style={{ color: 'var(--color-accent)' }} />
              <h1 className="text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
                Telegram Activity
              </h1>
            </div>
            <p className="text-sm mt-2" style={{ color: 'var(--color-text-secondary)' }}>
              Incoming and outgoing Telegram conversation messages. Refreshes every 5 seconds.
            </p>
          </div>
          <div className="flex items-center gap-3">
            {lastUpdated && (
              <span className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
                Updated {formatTimestamp(lastUpdated.toISOString())}
              </span>
            )}
            <button
              onClick={() => void refresh()}
              disabled={loading}
              className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium cursor-pointer disabled:cursor-not-allowed"
              style={{
                background: 'var(--color-bg-secondary)',
                color: 'var(--color-text-secondary)',
                border: '1px solid var(--color-border)',
              }}
            >
              <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
              Refresh
            </button>
          </div>
        </header>

        {error && (
          <div
            className="mb-4 rounded-lg px-4 py-3 text-sm"
            style={{
              background: 'color-mix(in srgb, var(--color-error) 8%, transparent)',
              border: '1px solid color-mix(in srgb, var(--color-error) 18%, transparent)',
              color: 'var(--color-text)',
            }}
          >
            {error}
          </div>
        )}

        {sessions.length === 0 && !loading ? (
          <div
            className="rounded-xl p-10 text-center text-sm"
            style={{
              background: 'var(--color-surface)',
              border: '1px solid var(--color-border)',
              color: 'var(--color-text-tertiary)',
            }}
          >
            No Telegram conversation activity yet.
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {sessions.map((session, sessionIndex) => (
              <section
                key={`${session.sender_id}-${session.updated_at || sessionIndex}`}
                className="rounded-xl overflow-hidden"
                style={{
                  background: 'var(--color-surface)',
                  border: '1px solid var(--color-border)',
                }}
              >
                <div
                  className="px-4 py-3 flex items-center justify-between gap-3"
                  style={{ borderBottom: '1px solid var(--color-border)' }}
                >
                  <div>
                    <div className="text-sm font-medium" style={{ color: 'var(--color-text)' }}>
                      Telegram · {senderLabel(session.sender_id)}
                    </div>
                    {session.updated_at && (
                      <div className="text-xs mt-1" style={{ color: 'var(--color-text-tertiary)' }}>
                        Updated {formatTimestamp(session.updated_at)}
                      </div>
                    )}
                  </div>
                  {session.pending_response && (
                    <span
                      className="text-xs rounded-full px-2 py-1"
                      style={{
                        background: 'color-mix(in srgb, var(--color-warning) 12%, transparent)',
                        color: 'var(--color-warning)',
                      }}
                    >
                      pending
                    </span>
                  )}
                </div>

                <div className="px-4 py-3 flex flex-col gap-2 max-h-[480px] overflow-y-auto">
                  {(session.conversation_history || []).length === 0 ? (
                    <div className="text-xs py-4" style={{ color: 'var(--color-text-tertiary)' }}>
                      No stored messages.
                    </div>
                  ) : (
                    session.conversation_history.map((message, messageIndex) => {
                      const incoming = message.role === 'user';
                      return (
                        <div
                          key={`${message.correlation_id || session.updated_at || sessionIndex}-${messageIndex}`}
                          className={`max-w-[82%] rounded-lg px-3 py-2 ${
                            incoming ? 'self-start' : 'self-end'
                          }`}
                          style={{
                            background: incoming
                              ? 'var(--color-bg-secondary)'
                              : 'color-mix(in srgb, var(--color-accent) 10%, var(--color-surface))',
                            border: '1px solid var(--color-border)',
                          }}
                        >
                          <div
                            className="flex items-center gap-1.5 text-[11px] mb-1"
                            style={{ color: incoming ? 'var(--color-text-tertiary)' : 'var(--color-accent)' }}
                          >
                            {incoming ? <Radio size={10} /> : <Send size={10} />}
                            {incoming ? 'Incoming' : 'Outgoing'}
                          </div>
                          <div className="text-sm whitespace-pre-wrap" style={{ color: 'var(--color-text)' }}>
                            {message.content}
                          </div>
                        </div>
                      );
                    })
                  )}
                </div>
              </section>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
