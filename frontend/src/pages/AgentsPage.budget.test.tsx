import { isValidElement, type ReactElement, type ReactNode } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

const { createManagedAgent } = vi.hoisted(() => ({ createManagedAgent: vi.fn() }));

vi.mock('../lib/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/api')>()),
  createManagedAgent,
}));

vi.mock('../lib/store', () => ({
  useAppStore: (selector: (state: { models: { id: string }[] }) => unknown) =>
    selector({ models: [{ id: 'qwen3:8b' }] }),
}));

// Start on the launch form with the budget already typed in.
vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useState: (initial: unknown) =>
      actual.useState(
        initial && typeof initial === 'object' && 'step' in initial && 'templateId' in initial
          ? { ...initial, step: 2, name: 'Researcher', budget: '0.5' }
          : initial,
      ),
  };
});

import { LaunchWizard } from './AgentsPage';

function findButton(node: ReactNode, label: string): ReactElement<any> | undefined {
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findButton(child, label);
      if (found) return found;
    }
    return undefined;
  }
  if (!isValidElement<any>(node)) return undefined;
  if (node.type === 'button' && renderToStaticMarkup(node).includes(label)) return node;
  return findButton((node as ReactElement<any>).props.children, label);
}

describe('agent launch wizard budget', () => {
  it('saves the budget as the max_cost limit the server enforces', async () => {
    let tree: ReactNode;
    function Probe() {
      tree = LaunchWizard({ templates: [], onClose: vi.fn(), onLaunched: vi.fn() });
      return <>{tree}</>;
    }
    renderToStaticMarkup(<Probe />);

    await findButton(tree, 'Launch')!.props.onClick();

    expect(createManagedAgent).toHaveBeenCalledOnce();
    const { config } = createManagedAgent.mock.calls[0][0];
    expect(config.max_cost).toBe(0.5);
    expect(config).not.toHaveProperty('budget');
  });
});
