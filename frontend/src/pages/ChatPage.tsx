import { ChatArea } from '../components/Chat/ChatArea';
import { SystemPanel } from '../components/Chat/SystemPanel';
import { useAppStore } from '../lib/store';

export function ChatPage() {
  const systemPanelOpen = useAppStore((s) => s.systemPanelOpen);
  const toggleSystemPanel = useAppStore((s) => s.toggleSystemPanel);

  return (
    <div className="assistant-chat-page relative flex h-full overflow-hidden">
      <div className="flex-1 min-w-0">
        <ChatArea />
      </div>
      {systemPanelOpen && (
        <>
          <button
            type="button"
            className="assistant-system-panel-backdrop"
            onClick={toggleSystemPanel}
            aria-label="Close system panel"
          />
          <div className="assistant-system-panel">
            <SystemPanel />
          </div>
        </>
      )}
    </div>
  );
}
