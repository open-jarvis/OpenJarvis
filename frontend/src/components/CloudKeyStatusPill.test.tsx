import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import { CloudKeyStatusPill } from './CloudKeyStatusPill';

describe('CloudKeyStatusPill', () => {
  it('shows Connected only for an applied key', () => {
    const html = renderToStaticMarkup(
      <CloudKeyStatusPill status={{ state: 'applied', message: null }} />,
    );

    expect(html).toContain('Connected');
    expect(html).toContain('var(--color-success)');
  });

  it('shows Pending with the detail message for a key awaiting application', () => {
    const html = renderToStaticMarkup(
      <CloudKeyStatusPill
        status={{ state: 'pending', message: 'API server is still starting' }}
      />,
    );

    expect(html).toContain('Pending');
    expect(html).toContain('API server is still starting');
    expect(html).toContain('var(--color-warning)');
    expect(html).not.toContain('Connected');
  });

  it('shows Failed with the detail message for a rejected reload', () => {
    const html = renderToStaticMarkup(
      <CloudKeyStatusPill
        status={{ state: 'failed', message: 'No cloud models available' }}
      />,
    );

    expect(html).toContain('Failed');
    expect(html).toContain('No cloud models available');
    expect(html).toContain('var(--color-error)');
    expect(html).not.toContain('Connected');
  });

  it('renders nothing when no key is configured', () => {
    const html = renderToStaticMarkup(
      <CloudKeyStatusPill status={{ state: 'unconfigured', message: null }} />,
    );

    expect(html).toBe('');
  });
});
