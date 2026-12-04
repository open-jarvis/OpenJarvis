// Keeps a copy of the conversation list on the local server, so clearing the
// browser's site data (or opening the UI at another address) does not lose it.
// The server writes it to ~/.openjarvis/discussions/ (latest + daily history).
import { apiFetch } from './api';
import type { ConversationStore } from '../types';

const BACKUP_PATH = '/v1/conversations/backup';
// Set by "Clear all data": the user emptied the list on purpose, so an empty
// list must not be refilled from the backup (the daily history keeps a copy).
export const CLEARED_FLAG_KEY = 'openjarvis-conversations-cleared';
const DELAY_MS = 2000;

let timer: ReturnType<typeof setTimeout> | null = null;
let pending: string | null = null;

async function flush(): Promise<void> {
  timer = null;
  const body = pending;
  pending = null;
  if (body === null) return;
  try {
    await apiFetch(BACKUP_PATH, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      keepalive: body.length < 60_000,
    });
  } catch {
    // Server down: the next change retries. Never block the chat on a backup.
  }
}

/** Send the list to the server shortly after the last change. */
export function scheduleConversationBackup(store: ConversationStore): void {
  if (Object.keys(store.conversations ?? {}).length > 0) {
    try {
      localStorage.removeItem(CLEARED_FLAG_KEY);
    } catch {}
  }
  pending = JSON.stringify(store);
  if (timer) clearTimeout(timer);
  timer = setTimeout(() => void flush(), DELAY_MS);
}

/** Send any waiting backup now (page is closing). */
export function flushConversationBackup(): void {
  if (timer) {
    clearTimeout(timer);
    void flush();
  }
}

/** The server's copy, or null when there is none or it is unreachable. */
export async function fetchConversationBackup(): Promise<ConversationStore | null> {
  try {
    const res = await apiFetch(BACKUP_PATH);
    if (!res.ok) return null;
    const data = await res.json();
    if (data?.version === 1 && data.conversations && typeof data.conversations === 'object') {
      return data as ConversationStore;
    }
  } catch {}
  return null;
}

/** True when the user emptied the list on purpose ("Clear all data"). */
export function wasClearedOnPurpose(): boolean {
  try {
    return localStorage.getItem(CLEARED_FLAG_KEY) === '1';
  } catch {
    return false;
  }
}

export function markClearedOnPurpose(): void {
  try {
    localStorage.setItem(CLEARED_FLAG_KEY, '1');
  } catch {}
}
