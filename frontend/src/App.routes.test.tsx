import { renderToStaticMarkup } from 'react-dom/server';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';

const storeState = vi.hoisted(() => ({
  setModels: vi.fn(),
  setModelsLoading: vi.fn(),
  selectedModel: '',
  setServerInfo: vi.fn(),
  setSavings: vi.fn(),
  settings: { theme: 'system' },
  commandPaletteOpen: false,
  setCommandPaletteOpen: vi.fn(),
  optInEnabled: false,
  optInDisplayName: '',
  optInEmail: '',
  optInAnonId: '',
  optInModalSeen: true,
  optInModalOpen: false,
  setOptInModalOpen: vi.fn(),
  markOptInModalSeen: vi.fn(),
  savings: null,
  importOverlayConversation: vi.fn(),
  toggleSystemPanel: vi.fn(),
}));

vi.mock('./lib/store', () => ({
  useAppStore: (selector: (state: Record<string, unknown>) => unknown) => selector(storeState),
}));
vi.mock('./lib/api', () => ({
  fetchModels: vi.fn(),
  fetchServerInfo: vi.fn(),
  fetchSavings: vi.fn(),
  submitSavings: vi.fn(),
  isTauri: () => false,
}));
vi.mock('./lib/analytics', () => ({
  track: vi.fn(),
  hashId: vi.fn(async () => 'hashed-id'),
}));
vi.mock('./lib/analytics-invitation', () => ({
  offerAnalyticsChoice: vi.fn(),
}));

vi.mock('./components/Layout', async () => {
  const { Outlet } = await import('react-router');
  return {
    Layout: () => <Outlet />,
  };
});
vi.mock('./components/CommandPalette', () => ({
  CommandPalette: () => null,
}));
vi.mock('./components/SetupScreen', () => ({
  SetupScreen: () => null,
}));
vi.mock('./components/ui/sonner', () => ({
  Toaster: () => null,
}));
vi.mock('./components/OptInModal', () => ({
  OptInModal: () => null,
}));
vi.mock('./components/Desktop/UpdateChecker', () => ({
  UpdateChecker: () => null,
}));

vi.mock('./pages/ChatPage', () => ({
  ChatPage: () => <div>chat-page</div>,
}));
vi.mock('./pages/DashboardPage', () => ({
  DashboardPage: () => <div>dashboard-page</div>,
}));
vi.mock('./pages/SettingsPage', () => ({
  SettingsPage: () => <div>settings-page</div>,
}));
vi.mock('./pages/GetStartedPage', () => ({
  GetStartedPage: () => <div>get-started-page</div>,
}));
vi.mock('./pages/AgentsPage', () => ({
  AgentsPage: () => <div>agents-page</div>,
}));
vi.mock('./pages/DataSourcesPage', () => ({
  DataSourcesPage: () => <div>data-sources-page</div>,
}));
vi.mock('./pages/LogsPage', () => ({
  LogsPage: () => <div>logs-page</div>,
}));
vi.mock('./pages/TelegramPage', () => ({
  TelegramPage: () => <div>telegram-page</div>,
}));

import App from './App';

function renderAt(path: string): string {
  return renderToStaticMarkup(
    <MemoryRouter initialEntries={[path]}>
      <App />
    </MemoryRouter>,
  );
}

describe('app chat routes', () => {
  it('keeps chat as the index route', () => {
    expect(renderAt('/')).toContain('chat-page');
  });

  it('serves chat at /chat as a direct-route alias', () => {
    expect(renderAt('/chat')).toContain('chat-page');
  });

  it('serves Telegram activity at /telegram', () => {
    expect(renderAt('/telegram')).toContain('telegram-page');
  });
});
