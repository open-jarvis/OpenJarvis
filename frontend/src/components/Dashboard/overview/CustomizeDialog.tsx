import { useEffect, useState } from 'react';
import { RotateCcw, X } from 'lucide-react';
import { resetLayout, saveLayout, type DashboardLayout, type LayoutResponse } from '../../../lib/dashboard';
import { ICONS } from './parts';

const EXAMPLE = `{ "label": "Lights off", "subtitle": "Home", "icon": "zap",
  "action": { "type": "run", "target": "Turn off the living room lights" } }`;

/** Edit dashboard.json from the browser; the same file can be edited by hand. */
export function CustomizeDialog({
  current,
  onClose,
  onSaved,
}: {
  current: LayoutResponse;
  onClose: () => void;
  onSaved: (res: LayoutResponse) => void;
}) {
  const [text, setText] = useState(() => {
    const { _help: _ignored, ...rest } = current.layout as DashboardLayout & { _help?: string };
    return JSON.stringify(rest, null, 2);
  });
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const save = async () => {
    let parsed: DashboardLayout;
    try {
      parsed = JSON.parse(text);
    } catch (e) {
      setError(`Not valid JSON: ${(e as Error).message}`);
      return;
    }
    setBusy(true);
    try {
      onSaved(await saveLayout(parsed));
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const reset = async () => {
    if (!window.confirm('Replace your dashboard layout with the defaults?')) return;
    setBusy(true);
    try {
      const res = await resetLayout();
      onSaved(res);
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/60" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Customize dashboard"
        className="oj-panel w-full max-w-3xl max-h-[90vh] flex flex-col"
        style={{ background: 'rgb(10, 12, 24)' }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-5 py-3" style={{ borderBottom: '1px solid var(--color-border)' }}>
          <span className="oj-label oj-label--accent text-[12px]">Customize dashboard</span>
          <button onClick={onClose} aria-label="Close" className="cursor-pointer" style={{ color: 'var(--color-text-secondary)' }}>
            <X size={16} />
          </button>
        </div>
        <div className="px-5 py-3 text-xs leading-relaxed flex flex-col gap-2" style={{ color: 'var(--color-text-secondary)' }}>
          <p>
            Saved to <code style={{ color: 'var(--color-text)' }}>{current.path}</code>. You can also edit that file in any editor;
            the page picks up changes on its next refresh.
          </p>
          <p>
            Lists: <b>connected_tools</b>, <b>quick_launch</b>, <b>environments</b> (up to 12 each). An action is{' '}
            <code>navigate</code> (app page such as <code>/agents</code>), <code>url</code> (web link), <code>run</code> (sent to Jarvis in
            Chat) or <code>prefill</code> (typed into the command deck for you to finish). <code>requires</code> lists tool names that must
            be enabled in config.toml for the green dot.
          </p>
          <p>Icons: {Object.keys(ICONS).join(', ')}.</p>
          <details>
            <summary className="cursor-pointer" style={{ color: 'var(--color-text)' }}>Example button</summary>
            <pre className="mt-1 p-2 text-[11px] overflow-x-auto" style={{ background: 'var(--color-input-bg)' }}>{EXAMPLE}</pre>
          </details>
        </div>
        <textarea
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setError(null);
          }}
          spellCheck={false}
          aria-label="Dashboard layout JSON"
          className="mx-5 flex-1 min-h-[320px] p-3 font-mono text-[12px] leading-relaxed outline-none resize-none"
          style={{ background: 'var(--color-input-bg)', border: '1px solid var(--color-input-border)', color: 'var(--color-text)', borderRadius: 4 }}
        />
        <div className="flex items-center gap-3 px-5 py-3">
          <span className="text-xs flex-1" style={{ color: 'var(--color-error)' }}>
            {error}
          </span>
          <button
            onClick={reset}
            disabled={busy}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs rounded-sm cursor-pointer disabled:opacity-50"
            style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
          >
            <RotateCcw size={12} /> Defaults
          </button>
          <button
            onClick={onClose}
            className="px-3 py-1.5 text-xs rounded-sm cursor-pointer"
            style={{ border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
          >
            Cancel
          </button>
          <button
            onClick={save}
            disabled={busy}
            className="px-4 py-1.5 text-[11px] font-bold tracking-[0.15em] rounded-sm cursor-pointer disabled:opacity-50"
            style={{ background: 'var(--color-accent)', color: '#1a0c02' }}
          >
            SAVE
          </button>
        </div>
      </div>
    </div>
  );
}
