import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

describe('desktop cloud provider settings', () => {
  it('offers Atlas Cloud key storage alongside its provider status', async () => {
    vi.stubGlobal('localStorage', { getItem: () => null });
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { SettingsPage } = await import('./SettingsPage');
    const html = renderToStaticMarkup(<SettingsPage />);

    expect(html).toContain('Atlas Cloud');
    const atlasKeyInput = html.match(/<input[^>]*placeholder="Atlas Cloud API key"[^>]*>/)?.[0];
    expect(atlasKeyInput).toBeDefined();
    expect(atlasKeyInput).not.toContain('disabled');
    vi.unstubAllGlobals();
  });

  it('renders pending provider state with its warning message', async () => {
    vi.stubGlobal('localStorage', { getItem: () => null });
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { CloudProviderStatusView } = await import('./SettingsPage');
    const html = renderToStaticMarkup(
      <CloudProviderStatusView
        label="OpenAI"
        status={{ state: 'pending', message: 'API server is still starting' }}
      />,
    );

    expect(html).toContain('OpenAI');
    expect(html).toContain('API server is still starting');
    expect(html).toContain('var(--color-warning)');
    expect(html).not.toContain('var(--color-success)');
    vi.unstubAllGlobals();
  });

  it('renders failed provider state without a success indicator', async () => {
    vi.stubGlobal('localStorage', { getItem: () => null });
    vi.stubGlobal('window', { __TAURI_INTERNALS__: {} });
    const { CloudProviderStatusView } = await import('./SettingsPage');
    const html = renderToStaticMarkup(
      <CloudProviderStatusView
        label="OpenAI"
        status={{ state: 'failed', message: 'No cloud models available' }}
      />,
    );

    expect(html).toContain('OpenAI');
    expect(html).toContain('No cloud models available');
    expect(html).toContain('var(--color-error)');
    expect(html).not.toContain('var(--color-success)');
    vi.unstubAllGlobals();
  });
});
