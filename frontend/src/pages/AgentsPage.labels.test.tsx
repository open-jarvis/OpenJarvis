import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

vi.mock('../lib/store', () => ({
  useAppStore: (selector: (state: { models: { id: string }[] }) => unknown) =>
    selector({ models: [{ id: 'qwen3:8b' }] }),
}));

// The launch form is step 2 of the wizard; start there so it can be rendered statically.
vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useState: (initial: unknown) =>
      actual.useState(
        initial && typeof initial === 'object' && 'step' in initial && 'templateId' in initial
          ? { ...initial, step: 2, selectedTools: ['web_search'] }
          : initial,
      ),
  };
});

import { LaunchWizard, ToolsPicker } from './AgentsPage';

function controlFor(html: string, id: string): string | undefined {
  return html.match(new RegExp(`<(input|select|textarea)\\b[^>]*\\bid="${id}"`))?.[1];
}

function labelledControls(html: string): Record<string, string | undefined> {
  const result: Record<string, string | undefined> = {};
  for (const [, id, text] of html.matchAll(/<label\b[^>]*\bfor="([^"]+)"[^>]*>(.*?)<\/label>/g)) {
    result[text.replace(/<[^>]+>.*?<\/[^>]+>/g, '').trim()] = controlFor(html, id);
  }
  return result;
}

describe('agent launch wizard labels', () => {
  it('associates every label with its control', () => {
    const html = renderToStaticMarkup(
      <LaunchWizard templates={[]} onClose={vi.fn()} onLaunched={vi.fn()} />,
    );

    expect(html).not.toMatch(/<label(?![^>]*\bfor=)/);
    expect(labelledControls(html)).toEqual({
      'Agent Name': 'input',
      'What should this agent do?': 'textarea',
      Intelligence: 'select',
      Schedule: 'select',
      'Memory Extraction': 'select',
      'Observation Compression': 'select',
      'Retrieval Strategy': 'select',
      'Task Decomposition': 'select',
      'Max Turns': 'input',
      Temperature: 'input',
      'Budget ($)': 'input',
      'Schedule Type': 'select',
    });

    const toolsHeading = html.match(/<span id="([^"]+)"[^>]*>Tools <span/)?.[1];
    expect(toolsHeading).toBeTruthy();
    expect(html).toContain(`role="group" aria-labelledby="${toolsHeading}"`);
  });

  it('names the tool picker button group', () => {
    const html = renderToStaticMarkup(
      <ToolsPicker
        tools={[{
          name: 'web_search',
          description: 'Search the web',
          category: 'knowledge',
          source: 'tool',
          requires_credentials: false,
          credential_keys: [],
          configured: true,
        }]}
        selected={[]}
        onChange={vi.fn()}
      />,
    );

    const heading = html.match(/<span id="([^"]+)"[^>]*>Tools<\/span>/)?.[1];
    expect(heading).toBeTruthy();
    expect(html).toContain(`role="group" aria-labelledby="${heading}"`);
    expect(html).not.toContain('<label');
  });
});
