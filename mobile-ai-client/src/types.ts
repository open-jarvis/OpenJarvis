export type MessageRole = 'user' | 'assistant' | 'system';

export interface RequestMetrics {
  totalMs: number;
  ttftMs?: number;
}

export interface ToolCallRecord {
  id: string;
  name: string;
  arguments: string;
  status: 'running' | 'completed' | 'error';
  result?: string;
}

export interface ChatMessage {
  id: string;
  conversationId: string;
  role: MessageRole;
  content: string;
  reasoning?: string;
  toolCalls?: ToolCallRecord[];
  webSearchUsed?: boolean;
  timestamp: number;
  metrics?: RequestMetrics;
}

export interface Conversation {
  id: string;
  title: string;
  createdAt: number;
  updatedAt: number;
  modelUsed: string;
  preview?: string;
}

export type ReasoningEffort = 'none' | 'low' | 'medium' | 'high';

export type ServerMode = 'openjarvis' | 'ollama' | 'unknown';

export interface ServerInfo {
  model?: string;
  agent?: string;
  engine?: string;
}

export interface SavingsInfo {
  total_calls?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  estimated_savings_usd?: number;
}

export interface PendingApproval {
  id: string;
  action_type: string;
  description: string;
  payload: Record<string, any>;
  permission_key: string;
  tier: string;
  status: string;
  created_at: number;
  expires_at?: number;
}

export interface AppSettings {
  serverUrl: string;
  apiKey: string;
  cfClientId?: string;
  cfClientSecret?: string;
  tavilyApiKey?: string;
  selectedModel: string;
  systemPrompt: string;
  temperature: number;
  contextWindowSize: number;
  reasoningEffort?: ReasoningEffort;
  webSearchEnabled?: boolean;
}

export type ConnectionStatus = 'connected' | 'disconnected' | 'connecting' | 'error';

export interface ConnectionTestResult {
  success: boolean;
  latencyMs: number;
  models: string[];
  serverMode: ServerMode;
  serverInfo?: ServerInfo;
  error?: string;
}
