import React, { createContext, useContext, useEffect, useRef, useState } from 'react';
import {
  AppSettings,
  ChatMessage,
  ConnectionStatus,
  ConnectionTestResult,
  Conversation,
  PendingApproval,
  SavingsInfo,
  ServerInfo,
  ServerMode,
  ToolCallRecord,
} from '../types';
import {
  clearAllData,
  DEFAULT_SETTINGS,
  deleteConversationData,
  loadConversations,
  loadMessages,
  loadSettings,
  saveConversations,
  saveMessages,
  saveSettings,
} from '../storage';
import {
  fetchModels,
  fetchPendingApprovals,
  fetchSavings,
  respondToApproval,
  searchWebForContext,
  streamChatCompletion,
  testConnection,
} from '../api';

interface AppContextType {
  settings: AppSettings;
  updateSettings: (newSettings: Partial<AppSettings>) => Promise<void>;
  resetSettings: () => Promise<void>;

  conversations: Conversation[];
  currentConversationId: string | null;
  selectConversation: (id: string) => Promise<void>;
  createNewConversation: () => Promise<string>;
  renameConversation: (id: string, newTitle: string) => Promise<void>;
  deleteConversation: (id: string) => Promise<void>;
  clearAll: () => Promise<void>;

  messages: ChatMessage[];
  isStreaming: boolean;
  streamingStartTime: number | null;
  streamingContent: string;
  streamingReasoning: string;
  streamingToolCalls: ToolCallRecord[];
  sendMessage: (text: string) => Promise<void>;
  regenerateLastResponse: () => Promise<void>;
  stopStreaming: () => void;

  connectionStatus: ConnectionStatus;
  serverLatency: number | null;
  serverMode: ServerMode;
  serverInfo: ServerInfo | null;
  savings: SavingsInfo | null;
  pendingApprovals: PendingApproval[];
  availableModels: string[];
  checkConnection: () => Promise<ConnectionTestResult>;
  refreshModels: () => Promise<string[]>;
  refreshJarvisState: () => Promise<void>;
  handleApproval: (actionId: string, decision: 'approve' | 'deny') => Promise<boolean>;
}

const AppContext = createContext<AppContextType | null>(null);

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [settings, setSettingsState] = useState<AppSettings>(DEFAULT_SETTINGS);
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [currentConversationId, setCurrentConversationId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);

  const [isStreaming, setIsStreaming] = useState(false);
  const [streamingStartTime, setStreamingStartTime] = useState<number | null>(null);
  const [streamingContent, setStreamingContent] = useState('');
  const [streamingReasoning, setStreamingReasoning] = useState('');
  const [streamingToolCalls, setStreamingToolCalls] = useState<ToolCallRecord[]>([]);

  const [connectionStatus, setConnectionStatus] = useState<ConnectionStatus>('connecting');
  const [serverLatency, setServerLatency] = useState<number | null>(null);
  const [serverMode, setServerMode] = useState<ServerMode>('unknown');
  const [serverInfo, setServerInfo] = useState<ServerInfo | null>(null);
  const [savings, setSavings] = useState<SavingsInfo | null>(null);
  const [pendingApprovals, setPendingApprovals] = useState<PendingApproval[]>([]);
  const [availableModels, setAvailableModels] = useState<string[]>([]);

  const cancelStreamRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    (async () => {
      const loadedSettings = await loadSettings();
      setSettingsState(loadedSettings);

      const loadedConvs = await loadConversations();
      setConversations(loadedConvs);

      if (loadedConvs.length > 0) {
        const first = loadedConvs[0];
        setCurrentConversationId(first.id);
        const msgs = await loadMessages(first.id);
        setMessages(msgs);
      } else {
        const initialId = Date.now().toString();
        const initialConv: Conversation = {
          id: initialId,
          title: 'New Chat',
          createdAt: Date.now(),
          updatedAt: Date.now(),
          modelUsed: loadedSettings.selectedModel,
        };
        await saveConversations([initialConv]);
        setConversations([initialConv]);
        setCurrentConversationId(initialId);
        setMessages([]);
      }

      checkConnectionWithSettings(loadedSettings);
    })();
  }, []);

  const refreshJarvisDataWithSettings = async (cfg: AppSettings, mode: ServerMode) => {
    if (mode !== 'openjarvis') {
      setSavings(null);
      setPendingApprovals([]);
      return;
    }
    const [sav, approvals] = await Promise.all([
      fetchSavings(cfg.serverUrl, cfg.apiKey, cfg.cfClientId, cfg.cfClientSecret),
      fetchPendingApprovals(cfg.serverUrl, cfg.apiKey, cfg.cfClientId, cfg.cfClientSecret),
    ]);
    if (sav) setSavings(sav);
    setPendingApprovals(approvals);
  };

  const checkConnectionWithSettings = async (cfg: AppSettings): Promise<ConnectionTestResult> => {
    setConnectionStatus('connecting');
    const result = await testConnection(
      cfg.serverUrl,
      cfg.apiKey,
      cfg.cfClientId,
      cfg.cfClientSecret
    );
    if (result.success) {
      setConnectionStatus('connected');
      setServerLatency(result.latencyMs);
      setServerMode(result.serverMode);
      setServerInfo(result.serverInfo || null);
      setAvailableModels(result.models);
      if (result.models.length > 0 && !result.models.includes(cfg.selectedModel)) {
        const updated = { ...cfg, selectedModel: result.models[0] };
        setSettingsState(updated);
        await saveSettings(updated);
      }
      refreshJarvisDataWithSettings(cfg, result.serverMode);
    } else {
      setConnectionStatus('error');
      setServerLatency(null);
      setServerMode('unknown');
      setServerInfo(null);
    }
    return result;
  };

  const checkConnection = async (): Promise<ConnectionTestResult> => {
    return checkConnectionWithSettings(settings);
  };

  const refreshJarvisState = async () => {
    await checkConnectionWithSettings(settings);
  };

  const handleApproval = async (
    actionId: string,
    decision: 'approve' | 'deny'
  ): Promise<boolean> => {
    const ok = await respondToApproval(
      settings.serverUrl,
      actionId,
      decision,
      settings.apiKey,
      settings.cfClientId,
      settings.cfClientSecret
    );
    if (ok) {
      setPendingApprovals((prev) => prev.filter((a) => a.id !== actionId));
    }
    return ok;
  };

  const refreshModels = async (): Promise<string[]> => {
    try {
      const models = await fetchModels(
        settings.serverUrl,
        settings.apiKey,
        settings.cfClientId,
        settings.cfClientSecret
      );
      setAvailableModels(models);
      return models;
    } catch (e) {
      console.warn('Failed to refresh models:', e);
      return [];
    }
  };

  const updateSettings = async (newSettings: Partial<AppSettings>) => {
    const updated = { ...settings, ...newSettings };
    setSettingsState(updated);
    await saveSettings(updated);
    if (
      newSettings.serverUrl !== undefined ||
      newSettings.apiKey !== undefined ||
      newSettings.cfClientId !== undefined ||
      newSettings.cfClientSecret !== undefined
    ) {
      checkConnectionWithSettings(updated);
    }
  };

  const resetSettings = async () => {
    setSettingsState(DEFAULT_SETTINGS);
    await saveSettings(DEFAULT_SETTINGS);
    checkConnectionWithSettings(DEFAULT_SETTINGS);
  };

  const selectConversation = async (id: string) => {
    if (isStreaming) stopStreaming();
    setCurrentConversationId(id);
    const msgs = await loadMessages(id);
    setMessages(msgs);
  };

  const createNewConversation = async (): Promise<string> => {
    if (isStreaming) stopStreaming();
    const newId = Date.now().toString();
    const newConv: Conversation = {
      id: newId,
      title: 'New Chat',
      createdAt: Date.now(),
      updatedAt: Date.now(),
      modelUsed: settings.selectedModel,
    };
    const updated = [newConv, ...conversations];
    setConversations(updated);
    setCurrentConversationId(newId);
    setMessages([]);
    await saveConversations(updated);
    return newId;
  };

  const renameConversation = async (id: string, newTitle: string) => {
    const trimmed = newTitle.trim();
    if (!trimmed) return;
    const updated = conversations.map((c) => (c.id === id ? { ...c, title: trimmed } : c));
    setConversations(updated);
    await saveConversations(updated);
  };

  const deleteConversation = async (id: string) => {
    if (isStreaming && currentConversationId === id) stopStreaming();
    await deleteConversationData(id);
    const remaining = conversations.filter((c) => c.id !== id);
    setConversations(remaining);

    if (currentConversationId === id) {
      if (remaining.length > 0) {
        selectConversation(remaining[0].id);
      } else {
        createNewConversation();
      }
    }
  };

  const clearAll = async () => {
    if (isStreaming) stopStreaming();
    await clearAllData();
    setConversations([]);
    setMessages([]);
    createNewConversation();
  };

  const stopStreaming = () => {
    if (cancelStreamRef.current) {
      cancelStreamRef.current();
      cancelStreamRef.current = null;
    }
    setIsStreaming(false);
    setStreamingStartTime(null);
    setStreamingToolCalls([]);
  };

  const startAssistantStream = async (convId: string, historyMessages: ChatMessage[]) => {
    setIsStreaming(true);
    setStreamingStartTime(Date.now());
    setStreamingContent('');
    setStreamingReasoning('');
    setStreamingToolCalls([]);

    const nowStr = new Date().toLocaleString(undefined, {
      weekday: 'long',
      year: 'numeric',
      month: 'long',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });

    let systemContent = `${settings.systemPrompt}\n\nCurrent local date and time: ${nowStr}.`;
    let webSearchUsed = false;

    // Client-side web search augmentation when connected to raw Ollama and Web toggle is enabled
    if (settings.webSearchEnabled && serverMode !== 'openjarvis') {
      const lastUserMsg = [...historyMessages].reverse().find((m) => m.role === 'user');
      if (lastUserMsg) {
        setStreamingToolCalls([
          {
            id: 'web_search_client',
            name: 'web_search',
            arguments: JSON.stringify({ query: lastUserMsg.content }),
            status: 'running',
          },
        ]);
        const webContext = await searchWebForContext(lastUserMsg.content, settings.tavilyApiKey);
        if (webContext) {
          webSearchUsed = true;
          systemContent += `\n\nLive Web Search Results:\n${webContext}\n\nUse the live web results above when answering if relevant.`;
          setStreamingToolCalls([
            {
              id: 'web_search_client',
              name: 'web_search',
              arguments: JSON.stringify({ query: lastUserMsg.content }),
              status: 'completed',
              result: webContext,
            },
          ]);
        } else {
          setStreamingToolCalls([
            {
              id: 'web_search_client',
              name: 'web_search',
              arguments: JSON.stringify({ query: lastUserMsg.content }),
              status: 'error',
              result: 'No live results found (add a Tavily API key in Settings for richer web search).',
            },
          ]);
        }
      }
    }

    const recentMessages = historyMessages
      .slice(-settings.contextWindowSize)
      .map((m) => ({ role: m.role, content: m.content }));

    const chatPayload = [{ role: 'system', content: systemContent }, ...recentMessages];

    let streamAccContent = '';
    let streamAccReasoning = '';
    let streamAccTools: ToolCallRecord[] = [];

    cancelStreamRef.current = streamChatCompletion({
      serverUrl: settings.serverUrl,
      apiKey: settings.apiKey,
      cfClientId: settings.cfClientId,
      cfClientSecret: settings.cfClientSecret,
      model: settings.selectedModel,
      messages: chatPayload,
      temperature: settings.temperature,
      reasoningEffort: settings.reasoningEffort ?? 'none',
      onChunk: (contentChunk, reasoningChunk, toolCallsSnapshot) => {
        if (contentChunk) {
          streamAccContent += contentChunk;
          setStreamingContent(streamAccContent);
        }
        if (reasoningChunk) {
          streamAccReasoning += reasoningChunk;
          setStreamingReasoning(streamAccReasoning);
        }
        if (toolCallsSnapshot) {
          streamAccTools = toolCallsSnapshot;
          setStreamingToolCalls(toolCallsSnapshot);
        }
      },
      onDone: async (finalContent, finalReasoning, metrics, finalTools) => {
        setIsStreaming(false);
        setStreamingStartTime(null);
        setStreamingToolCalls([]);
        cancelStreamRef.current = null;

        const mergedTools = finalTools || (streamAccTools.length > 0 ? streamAccTools : undefined);

        const assistantMsg: ChatMessage = {
          id: `ast_${Date.now()}`,
          conversationId: convId,
          role: 'assistant',
          content: finalContent || streamAccContent || '(No response received)',
          reasoning: finalReasoning || streamAccReasoning || undefined,
          toolCalls: mergedTools,
          webSearchUsed,
          timestamp: Date.now(),
          metrics,
        };

        const finalMessages = [...historyMessages, assistantMsg];
        setMessages(finalMessages);
        await saveMessages(convId, finalMessages);

        setStreamingContent('');
        setStreamingReasoning('');

        if (serverMode === 'openjarvis') {
          refreshJarvisDataWithSettings(settings, 'openjarvis');
        }
      },
      onError: async (err) => {
        console.warn('Streaming error:', err.message);
        setIsStreaming(false);
        setStreamingStartTime(null);
        setStreamingToolCalls([]);
        cancelStreamRef.current = null;

        const errorMsg: ChatMessage = {
          id: `err_${Date.now()}`,
          conversationId: convId,
          role: 'assistant',
          content: `⚠️ **Connection Error**: ${err.message}\n\nPlease verify that your Mac mini is running Ollama or OpenJarvis and reachable at \`${settings.serverUrl}\`. You can check settings in the Settings tab.`,
          timestamp: Date.now(),
        };

        const finalMessages = [...historyMessages, errorMsg];
        setMessages(finalMessages);
        await saveMessages(convId, finalMessages);

        setStreamingContent('');
        setStreamingReasoning('');
      },
    });
  };

  const sendMessage = async (userText: string) => {
    const text = userText.trim();
    if (!text || isStreaming) return;

    let convId = currentConversationId;
    let currentConv = conversations.find((c) => c.id === convId);

    if (!convId || !currentConv) {
      convId = await createNewConversation();
      currentConv = {
        id: convId,
        title: text.slice(0, 30),
        createdAt: Date.now(),
        updatedAt: Date.now(),
        modelUsed: settings.selectedModel,
      };
    }

    const userMessage: ChatMessage = {
      id: `usr_${Date.now()}`,
      conversationId: convId,
      role: 'user',
      content: text,
      timestamp: Date.now(),
    };

    const newMessages = [...messages, userMessage];
    setMessages(newMessages);
    await saveMessages(convId, newMessages);

    const isFirstUserMessage = messages.filter((m) => m.role === 'user').length === 0;
    const updatedTitle = isFirstUserMessage
      ? text.length > 30
        ? `${text.slice(0, 28)}...`
        : text
      : currentConv.title;

    const updatedConvs = conversations
      .map((c) => {
        if (c.id === convId) {
          return {
            ...c,
            title: updatedTitle,
            updatedAt: Date.now(),
            preview: text.slice(0, 50),
            modelUsed: settings.selectedModel,
          };
        }
        return c;
      })
      .sort((a, b) => b.updatedAt - a.updatedAt);

    setConversations(updatedConvs);
    await saveConversations(updatedConvs);

    await startAssistantStream(convId, newMessages);
  };

  const regenerateLastResponse = async () => {
    if (isStreaming || !currentConversationId || messages.length === 0) return;
    const lastMsg = messages[messages.length - 1];
    const baseMessages = lastMsg.role === 'assistant' ? messages.slice(0, -1) : messages;
    if (baseMessages.length === 0) return;

    setMessages(baseMessages);
    await saveMessages(currentConversationId, baseMessages);
    await startAssistantStream(currentConversationId, baseMessages);
  };

  return (
    <AppContext.Provider
      value={{
        settings,
        updateSettings,
        resetSettings,
        conversations,
        currentConversationId,
        selectConversation,
        createNewConversation,
        renameConversation,
        deleteConversation,
        clearAll,
        messages,
        isStreaming,
        streamingStartTime,
        streamingContent,
        streamingReasoning,
        streamingToolCalls,
        sendMessage,
        regenerateLastResponse,
        stopStreaming,
        connectionStatus,
        serverLatency,
        serverMode,
        serverInfo,
        savings,
        pendingApprovals,
        availableModels,
        checkConnection,
        refreshModels,
        refreshJarvisState,
        handleApproval,
      }}
    >
      {children}
    </AppContext.Provider>
  );
}

export function useApp() {
  const context = useContext(AppContext);
  if (!context) {
    throw new Error('useApp must be used within an AppProvider');
  }
  return context;
}
