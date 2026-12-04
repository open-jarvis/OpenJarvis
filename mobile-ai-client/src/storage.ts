import AsyncStorage from '@react-native-async-storage/async-storage';
import { AppSettings, ChatMessage, Conversation } from './types';

const SETTINGS_KEY = '@openjarvis_app_settings';
const CONVERSATIONS_KEY = '@openjarvis_conversations';
const MESSAGES_PREFIX = '@openjarvis_messages_';

// In-memory fallback in case native AsyncStorage module is unavailable
const memoryCache: Record<string, string> = {};

async function safeGetItem(key: string): Promise<string | null> {
  try {
    const val = await AsyncStorage.getItem(key);
    if (val !== null) return val;
    return memoryCache[key] ?? null;
  } catch (e) {
    console.warn(`AsyncStorage read fallback for ${key}:`, e);
    return memoryCache[key] ?? null;
  }
}

async function safeSetItem(key: string, value: string): Promise<void> {
  memoryCache[key] = value;
  try {
    await AsyncStorage.setItem(key, value);
  } catch (e) {
    console.warn(`AsyncStorage write fallback for ${key}:`, e);
  }
}

async function safeRemoveItem(key: string): Promise<void> {
  delete memoryCache[key];
  try {
    await AsyncStorage.removeItem(key);
  } catch (e) {
    console.warn(`AsyncStorage remove fallback for ${key}:`, e);
  }
}

export const DEFAULT_SETTINGS: AppSettings = {
  serverUrl: 'http://100.67.169.45:11434',
  apiKey: '',
  cfClientId: '',
  cfClientSecret: '',
  tavilyApiKey: '',
  selectedModel: 'qwen3.5:4b',
  systemPrompt: 'You are Jarvis, a fast, capable personal AI assistant running locally on Apple Silicon.',
  temperature: 0.7,
  contextWindowSize: 15,
  reasoningEffort: 'none',
  webSearchEnabled: false,
};

export async function loadSettings(): Promise<AppSettings> {
  try {
    const raw = await safeGetItem(SETTINGS_KEY);
    if (!raw) return DEFAULT_SETTINGS;
    return { ...DEFAULT_SETTINGS, ...JSON.parse(raw) };
  } catch (e) {
    console.error('Failed to load settings:', e);
    return DEFAULT_SETTINGS;
  }
}

export async function saveSettings(settings: AppSettings): Promise<void> {
  try {
    await safeSetItem(SETTINGS_KEY, JSON.stringify(settings));
  } catch (e) {
    console.error('Failed to save settings:', e);
  }
}

export async function loadConversations(): Promise<Conversation[]> {
  try {
    const raw = await safeGetItem(CONVERSATIONS_KEY);
    if (!raw) return [];
    const list: Conversation[] = JSON.parse(raw);
    return list.sort((a, b) => b.updatedAt - a.updatedAt);
  } catch (e) {
    console.error('Failed to load conversations:', e);
    return [];
  }
}

export async function saveConversations(conversations: Conversation[]): Promise<void> {
  try {
    await safeSetItem(CONVERSATIONS_KEY, JSON.stringify(conversations));
  } catch (e) {
    console.error('Failed to save conversations:', e);
  }
}

export async function loadMessages(conversationId: string): Promise<ChatMessage[]> {
  try {
    const raw = await safeGetItem(`${MESSAGES_PREFIX}${conversationId}`);
    if (!raw) return [];
    return JSON.parse(raw);
  } catch (e) {
    console.error(`Failed to load messages for ${conversationId}:`, e);
    return [];
  }
}

export async function saveMessages(conversationId: string, messages: ChatMessage[]): Promise<void> {
  try {
    await safeSetItem(`${MESSAGES_PREFIX}${conversationId}`, JSON.stringify(messages));
  } catch (e) {
    console.error(`Failed to save messages for ${conversationId}:`, e);
  }
}

export async function deleteConversationData(conversationId: string): Promise<void> {
  try {
    await safeRemoveItem(`${MESSAGES_PREFIX}${conversationId}`);
    const convs = await loadConversations();
    const filtered = convs.filter((c) => c.id !== conversationId);
    await saveConversations(filtered);
  } catch (e) {
    console.error(`Failed to delete conversation ${conversationId}:`, e);
  }
}

export async function clearAllData(): Promise<void> {
  try {
    const convs = await loadConversations();
    for (const c of convs) {
      await safeRemoveItem(`${MESSAGES_PREFIX}${c.id}`);
    }
    await safeRemoveItem(CONVERSATIONS_KEY);
  } catch (e) {
    console.error('Failed to clear all data:', e);
  }
}
