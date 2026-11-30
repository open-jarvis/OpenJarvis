import { useCallback, useEffect, useState } from 'react';

const SEEN_KEY = 'oj-image-interface-seen';

/** Animated full-screen interface layer backed by the user-provided image. */
export function ImageInterface() {
  const [visible, setVisible] = useState(() => {
    try {
      return sessionStorage.getItem(SEEN_KEY) !== '1';
    } catch {
      return true;
    }
  });
  const [leaving, setLeaving] = useState(false);

  const dismiss = useCallback(() => {
    setLeaving(true);
    try {
      sessionStorage.setItem(SEEN_KEY, '1');
    } catch {
      // Storage can be unavailable in hardened browser contexts; the intro
      // will simply show again on the next load.
    }
    window.setTimeout(() => setVisible(false), 620);
  }, []);

  useEffect(() => {
    if (!visible) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') dismiss();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [visible, dismiss]);

  if (!visible) return null;

  return (
    <div
      className={`oj-interface${leaving ? ' oj-interface--leaving' : ''}`}
      role="dialog"
      aria-label="OpenJarvis visual interface"
    >
      <div className="oj-interface__image" aria-hidden="true" />
      <div className="oj-interface__veil" aria-hidden="true" />
      <div className="oj-interface__grid" aria-hidden="true" />
      <div className="oj-interface__orb oj-interface__orb--one" aria-hidden="true" />
      <div className="oj-interface__orb oj-interface__orb--two" aria-hidden="true" />
      <div className="oj-interface__sweep" aria-hidden="true" />

      <div className="oj-interface__content">
        <div className="oj-interface__eyebrow">
          <span className="oj-interface__pulse" aria-hidden="true" />
          OpenJarvis · interface online
        </div>
        <h1 className="oj-interface__title">
          <span>Open</span>
          <span>Jarvis</span>
        </h1>
        <p className="oj-interface__subtitle">
          Modular intelligence, composed for this machine.
        </p>
        <button type="button" className="oj-interface__enter" onClick={dismiss}>
          Enter OpenJarvis
          <span aria-hidden="true">→</span>
        </button>
        <button type="button" className="oj-interface__skip" onClick={dismiss}>
          Skip intro
        </button>
      </div>

      <div className="oj-interface__status" aria-hidden="true">
        <span>SYS/READY</span>
        <span className="oj-interface__status-line" />
        <span>NATIVE WINDOWS</span>
      </div>
    </div>
  );
}
