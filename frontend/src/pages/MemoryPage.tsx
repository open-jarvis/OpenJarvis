import { useCallback, useEffect, useState } from 'react';
import { Brain, Check, Pencil, Plus, Search, Trash2, X } from 'lucide-react';
import {
  deleteMemoryEntry,
  listMemoryEntries,
  storeMemory,
  updateMemoryEntry,
  type MemoryEntry,
} from '../lib/api';

function formatDate(unixSeconds: number): string {
  if (!unixSeconds) return '';
  return new Date(unixSeconds * 1000).toLocaleString(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  });
}

const buttonStyle = {
  color: 'var(--color-text-secondary)',
  border: '1px solid var(--color-border)',
  background: 'var(--color-bg-secondary)',
};

const inputStyle = {
  background: 'var(--color-input-bg)',
  border: '1px solid var(--color-input-border)',
  color: 'var(--color-text)',
};

export interface MemoryEntryRowProps {
  entry: MemoryEntry;
  mode: 'view' | 'edit' | 'confirm-delete';
  draft?: string;
  busy?: boolean;
  onEdit: () => void;
  onDraftChange: (text: string) => void;
  onSave: () => void;
  onCancel: () => void;
  onAskDelete: () => void;
  onDelete: () => void;
}

/** One memory: its text, when it was saved, and edit / delete controls. */
export function MemoryEntryRow({
  entry,
  mode,
  draft = '',
  busy = false,
  onEdit,
  onDraftChange,
  onSave,
  onCancel,
  onAskDelete,
  onDelete,
}: MemoryEntryRowProps) {
  const meta = [formatDate(entry.created_at), entry.source && `from ${entry.source}`]
    .filter(Boolean)
    .join(' · ');
  return (
    <li
      className="rounded-xl p-4"
      style={{ background: 'var(--color-surface)', border: '1px solid var(--color-border)' }}
    >
      {mode === 'edit' ? (
        <textarea
          aria-label="Memory text"
          className="w-full rounded-lg p-2 text-sm"
          rows={3}
          style={inputStyle}
          value={draft}
          onChange={(e) => onDraftChange(e.target.value)}
          autoFocus
        />
      ) : (
        <p className="text-sm whitespace-pre-wrap" style={{ color: 'var(--color-text)' }}>
          {entry.content}
        </p>
      )}
      <div className="mt-3 flex items-center justify-between gap-3">
        <span className="text-xs" style={{ color: 'var(--color-text-tertiary)' }}>
          {meta}
        </span>
        <div className="flex items-center gap-2">
          {mode === 'view' && (
            <>
              <button type="button" onClick={onEdit} className="flex items-center gap-1 px-2 py-1 rounded-md text-xs cursor-pointer" style={buttonStyle}>
                <Pencil size={12} /> Edit
              </button>
              <button type="button" onClick={onAskDelete} className="flex items-center gap-1 px-2 py-1 rounded-md text-xs cursor-pointer" style={{ ...buttonStyle, color: 'var(--color-error)' }}>
                <Trash2 size={12} /> Delete
              </button>
            </>
          )}
          {mode === 'edit' && (
            <>
              <button type="button" onClick={onSave} disabled={busy || !draft.trim()} className="flex items-center gap-1 px-2 py-1 rounded-md text-xs cursor-pointer disabled:opacity-50" style={{ ...buttonStyle, color: 'var(--color-accent)' }}>
                <Check size={12} /> Save
              </button>
              <button type="button" onClick={onCancel} disabled={busy} className="flex items-center gap-1 px-2 py-1 rounded-md text-xs cursor-pointer" style={buttonStyle}>
                <X size={12} /> Cancel
              </button>
            </>
          )}
          {mode === 'confirm-delete' && (
            <>
              <span className="text-xs" style={{ color: 'var(--color-error)' }}>
                Forget this memory?
              </span>
              <button type="button" onClick={onDelete} disabled={busy} className="flex items-center gap-1 px-2 py-1 rounded-md text-xs cursor-pointer" style={{ ...buttonStyle, color: 'var(--color-error)' }}>
                <Trash2 size={12} /> Delete
              </button>
              <button type="button" onClick={onCancel} disabled={busy} className="flex items-center gap-1 px-2 py-1 rounded-md text-xs cursor-pointer" style={buttonStyle}>
                Keep
              </button>
            </>
          )}
        </div>
      </div>
    </li>
  );
}

type RowState = { id: string; mode: 'edit' | 'confirm-delete'; draft: string } | null;

export function MemoryPage() {
  const [entries, setEntries] = useState<MemoryEntry[]>([]);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [row, setRow] = useState<RowState>(null);
  const [busy, setBusy] = useState(false);
  const [newText, setNewText] = useState('');

  const load = useCallback(async (q: string) => {
    try {
      setEntries(await listMemoryEntries(q));
      setError('');
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => load(query), 200);
    return () => clearTimeout(timer);
  }, [query, load]);

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    try {
      await action();
      setRow(null);
      await load(query);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const add = () =>
    run(async () => {
      await storeMemory(newText.trim());
      setNewText('');
    });

  return (
    <div className="flex-1 overflow-y-auto px-6 py-10">
      <div className="max-w-3xl mx-auto w-full">
        <header className="mb-6">
          <h1 className="flex items-center gap-2 text-lg font-semibold" style={{ color: 'var(--color-text)' }}>
            <Brain size={18} /> Memory
          </h1>
          <p className="mt-1 text-sm" style={{ color: 'var(--color-text-secondary)' }}>
            What Jarvis remembers about you. Edit a memory to override it, or delete it so he
            forgets it.
          </p>
        </header>

        <div className="mb-4 flex gap-2">
          <textarea
            aria-label="New memory"
            className="flex-1 rounded-lg p-2 text-sm"
            rows={2}
            placeholder='Add a memory, e.g. "favorite song = E.T"'
            style={inputStyle}
            value={newText}
            onChange={(e) => setNewText(e.target.value)}
          />
          <button type="button" onClick={add} disabled={busy || !newText.trim()} className="flex items-center gap-1 self-start px-3 py-2 rounded-lg text-sm cursor-pointer disabled:opacity-50" style={{ ...buttonStyle, color: 'var(--color-accent)' }}>
            <Plus size={14} /> Add
          </button>
        </div>

        <label className="mb-4 flex items-center gap-2 rounded-lg px-3 py-2" style={inputStyle}>
          <Search size={14} style={{ color: 'var(--color-text-tertiary)' }} />
          <input
            aria-label="Search memories"
            className="flex-1 bg-transparent text-sm outline-none"
            placeholder="Search memories"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>

        {error && (
          <p role="alert" className="mb-4 text-sm" style={{ color: 'var(--color-error)' }}>
            {error}
          </p>
        )}

        {loading ? (
          <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>Loading…</p>
        ) : entries.length === 0 ? (
          <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
            {query ? 'No memories match that search.' : 'Jarvis has no memories yet.'}
          </p>
        ) : (
          <ul className="flex flex-col gap-3">
            {entries.map((entry) => (
              <MemoryEntryRow
                key={entry.id}
                entry={entry}
                mode={row?.id === entry.id ? row.mode : 'view'}
                draft={row?.id === entry.id ? row.draft : ''}
                busy={busy}
                onEdit={() => setRow({ id: entry.id, mode: 'edit', draft: entry.content })}
                onDraftChange={(draft) => setRow({ id: entry.id, mode: 'edit', draft })}
                onSave={() => run(async () => { await updateMemoryEntry(entry.id, row?.draft ?? ''); })}
                onCancel={() => setRow(null)}
                onAskDelete={() => setRow({ id: entry.id, mode: 'confirm-delete', draft: '' })}
                onDelete={() => run(() => deleteMemoryEntry(entry.id))}
              />
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
