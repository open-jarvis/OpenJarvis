import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

describe('internet diagnostics setting', () => {
  it('offers an on-demand connectivity check', async () => {
    vi.stubGlobal('localStorage', { getItem: () => null });
    vi.stubGlobal('window', {});
    const { SettingsPage } = await import('./SettingsPage');
    const html = renderToStaticMarkup(<SettingsPage />);

    expect(html).toContain('Internet connectivity');
    expect(html).toContain('Check connection');
    vi.unstubAllGlobals();
  });
});
