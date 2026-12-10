import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

import { MemoryEntryRow, type MemoryEntryRowProps } from './MemoryPage';

const entry = {
  id: 'a1',
  content: 'favorite song = "E.T"',
  source: 'chat',
  metadata: {},
  created_at: 1796900000,
};

function render(mode: MemoryEntryRowProps['mode'], draft = '') {
  return renderToStaticMarkup(
    <MemoryEntryRow
      entry={entry}
      mode={mode}
      draft={draft}
      onEdit={vi.fn()}
      onDraftChange={vi.fn()}
      onSave={vi.fn()}
      onCancel={vi.fn()}
      onAskDelete={vi.fn()}
      onDelete={vi.fn()}
    />,
  );
}

describe('Memory entry row', () => {
  it('shows the memory with Edit and Delete', () => {
    const html = render('view');
    expect(html).toContain('favorite song = &quot;E.T&quot;');
    expect(html).toContain('from chat');
    expect(html).toContain('Edit');
    expect(html).toContain('Delete');
  });

  it('edits in a text box with Save and Cancel', () => {
    const html = render('edit', 'favorite song = Roar');
    expect(html).toContain('<textarea');
    expect(html).toContain('favorite song = Roar');
    expect(html).toContain('Save');
    expect(html).toContain('Cancel');
    expect(html).not.toContain('Edit');
  });

  it('asks before deleting', () => {
    const html = render('confirm-delete');
    expect(html).toContain('Forget this memory?');
    expect(html).toContain('Keep');
  });
});

import { MemoryFileCard, type MemoryFileCardProps } from './MemoryPage';

const file = {
  name: 'user' as const,
  label: 'About you',
  path: '/home/u/.openjarvis/USER.md',
  max_chars: 20,
  exists: true,
  content: 'Name: Nikos',
};

function renderFile(mode: MemoryFileCardProps['mode'], draft = '', content = file.content) {
  return renderToStaticMarkup(
    <MemoryFileCard
      file={{ ...file, content }}
      mode={mode}
      draft={draft}
      onEdit={vi.fn()}
      onDraftChange={vi.fn()}
      onSave={vi.fn()}
      onCancel={vi.fn()}
      onAskClear={vi.fn()}
      onClear={vi.fn()}
    />,
  );
}

describe('Memory file card', () => {
  it('shows the file with its size, Edit and Clear', () => {
    const html = renderFile('view');
    expect(html).toContain('About you');
    expect(html).toContain('USER.md');
    expect(html).toContain('Name: Nikos');
    expect(html).toContain('11 / 20 chars');
    expect(html).toContain('Edit');
    expect(html).toContain('Clear');
  });

  it('marks an empty file and offers no Clear', () => {
    const html = renderFile('view', '', '');
    expect(html).toContain('Empty');
    expect(html).not.toContain('Clear');
  });

  it('warns when the draft is longer than Jarvis reads', () => {
    const html = renderFile('edit', 'x'.repeat(25));
    expect(html).toContain('<textarea');
    expect(html).toContain('Longer than 20 characters');
  });

  it('asks before clearing', () => {
    expect(renderFile('confirm-clear')).toContain('Erase everything in About you?');
  });
});
