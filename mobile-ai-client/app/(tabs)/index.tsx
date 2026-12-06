import React, { useEffect, useRef, useState } from 'react';
import {
  ActivityIndicator,
  FlatList,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import * as Clipboard from 'expo-clipboard';
import * as Haptics from 'expo-haptics';
import Markdown from 'react-native-markdown-display';
import { useApp } from '../../src/context/AppContext';
import { ChatMessage, ToolCallRecord } from '../../src/types';

function formatDuration(ms: number): string {
  if (ms < 1000) {
    return `${ms}ms`;
  }
  return `${(ms / 1000).toFixed(1)}s`;
}

function ToolCallsList({ toolCalls }: { toolCalls?: ToolCallRecord[] }) {
  const [expandedId, setExpandedId] = useState<string | null>(null);
  if (!toolCalls || toolCalls.length === 0) return null;

  return (
    <View style={styles.toolsWrap}>
      {toolCalls.map((tc) => {
        const isExpanded = expandedId === tc.id;
        return (
          <TouchableOpacity
            key={tc.id}
            style={styles.toolCard}
            onPress={() => setExpandedId(isExpanded ? null : tc.id)}
          >
            <View style={styles.toolCardHeader}>
              <Ionicons
                name={
                  tc.status === 'running'
                    ? 'sync'
                    : tc.status === 'error'
                    ? 'alert-circle-outline'
                    : 'construct-outline'
                }
                size={13}
                color={
                  tc.status === 'running'
                    ? '#eab308'
                    : tc.status === 'error'
                    ? '#ef4444'
                    : '#22c55e'
                }
              />
              <Text style={styles.toolCardName} numberOfLines={1}>
                {tc.name}
              </Text>
              <Ionicons
                name={isExpanded ? 'chevron-down' : 'chevron-forward'}
                size={12}
                color="#8b949e"
              />
            </View>
            {isExpanded && (
              <View style={styles.toolCardBody}>
                {tc.arguments ? (
                  <Text style={styles.toolCardDetail} numberOfLines={4}>
                    Args: {tc.arguments}
                  </Text>
                ) : null}
                {tc.result ? (
                  <Text style={styles.toolCardDetail} numberOfLines={6}>
                    {tc.result}
                  </Text>
                ) : null}
              </View>
            )}
          </TouchableOpacity>
        );
      })}
    </View>
  );
}

function MessageBubble({
  item,
  isLastAssistant,
  isStreaming,
  onRegenerate,
}: {
  item: ChatMessage;
  isLastAssistant: boolean;
  isStreaming: boolean;
  onRegenerate: () => void;
}) {
  const isUser = item.role === 'user';
  const [showReasoning, setShowReasoning] = useState(false);
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    await Clipboard.setStringAsync(item.content);
    Haptics.notificationAsync(Haptics.NotificationFeedbackType.Success).catch(() => {});
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <View style={[styles.bubbleWrapper, isUser ? styles.userWrapper : styles.assistantWrapper]}>
      <View style={[styles.bubble, isUser ? styles.userBubble : styles.assistantBubble]}>
        {!isUser && <ToolCallsList toolCalls={item.toolCalls} />}
        {item.reasoning && (
          <View style={styles.reasoningBox}>
            <TouchableOpacity
              style={styles.reasoningHeader}
              onPress={() => setShowReasoning(!showReasoning)}
            >
              <Ionicons
                name={showReasoning ? 'chevron-down' : 'chevron-forward'}
                size={14}
                color="#8b949e"
              />
              <Text style={styles.reasoningTitle}>Thinking Process</Text>
            </TouchableOpacity>
            {showReasoning && (
              <Text style={styles.reasoningContent}>{item.reasoning.trim()}</Text>
            )}
          </View>
        )}

        {isUser ? (
          <Text style={styles.userText}>{item.content}</Text>
        ) : (
          <Markdown style={markdownStyles}>{item.content}</Markdown>
        )}

        {!isUser && (
          <View style={styles.assistantFooter}>
            <View style={styles.metricsGroup}>
              {item.metrics && (
                <>
                  <Ionicons name="time-outline" size={11} color="#6e7681" />
                  <Text style={styles.metricsText}>
                    {formatDuration(item.metrics.totalMs)}
                    {item.metrics.ttftMs !== undefined
                      ? ` · first token ${formatDuration(item.metrics.ttftMs)}`
                      : ''}
                  </Text>
                </>
              )}
            </View>

            <View style={styles.bubbleActions}>
              <TouchableOpacity
                style={styles.actionIconBtn}
                onPress={handleCopy}
                hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
              >
                <Ionicons
                  name={copied ? 'checkmark' : 'copy-outline'}
                  size={13}
                  color={copied ? '#22c55e' : '#8b949e'}
                />
                {copied && <Text style={styles.copiedText}>Copied</Text>}
              </TouchableOpacity>

              {isLastAssistant && !isStreaming && (
                <TouchableOpacity
                  style={styles.actionIconBtn}
                  onPress={() => {
                    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => {});
                    onRegenerate();
                  }}
                  hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
                >
                  <Ionicons name="refresh-outline" size={14} color="#8b949e" />
                </TouchableOpacity>
              )}
            </View>
          </View>
        )}
      </View>
    </View>
  );
}

export default function ChatScreen() {
  const {
    messages,
    sendMessage,
    regenerateLastResponse,
    isStreaming,
    streamingStartTime,
    streamingContent,
    streamingReasoning,
    streamingToolCalls,
    stopStreaming,
    createNewConversation,
    settings,
    updateSettings,
    availableModels,
    refreshModels,
  } = useApp();

  const [input, setInput] = useState('');
  const [showStreamingReasoning, setShowStreamingReasoning] = useState(false);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [modelPickerVisible, setModelPickerVisible] = useState(false);
  const [isRefreshingModels, setIsRefreshingModels] = useState(false);
  const flatListRef = useRef<FlatList>(null);

  useEffect(() => {
    if (!isStreaming || !streamingStartTime) {
      setElapsedMs(0);
      return;
    }
    setElapsedMs(Date.now() - streamingStartTime);
    const interval = setInterval(() => {
      setElapsedMs(Date.now() - streamingStartTime);
    }, 100);
    return () => clearInterval(interval);
  }, [isStreaming, streamingStartTime]);

  useEffect(() => {
    if (isStreaming && (streamingContent || streamingReasoning)) {
      flatListRef.current?.scrollToEnd({ animated: false });
    }
  }, [streamingContent, streamingReasoning, isStreaming]);

  const handleSend = () => {
    if (!input.trim() || isStreaming) return;
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => {});
    const text = input;
    setInput('');
    sendMessage(text);
  };

  const handleSelectModel = async (modelId: string) => {
    Haptics.selectionAsync().catch(() => {});
    await updateSettings({ selectedModel: modelId });
    setModelPickerVisible(false);
  };

  const handleRefreshModels = async () => {
    setIsRefreshingModels(true);
    await refreshModels();
    setIsRefreshingModels(false);
  };

  const modelChoices =
    availableModels.length > 0
      ? availableModels
      : ['qwen3.5:4b', 'qwen3.5:9b', 'qwen2.5:14b', 'tev1:0.8b', 'gemma3:12b'];

  const lastAssistantId = [...messages]
    .reverse()
    .find((m) => m.role === 'assistant')?.id;

  const starterPrompts = [
    'Explain how Apple Silicon runs local LLMs',
    'Write a TypeScript function to debounce API calls',
    'How does WireGuard in Tailscale route packets?',
    'Write an architecture summary for a mobile AI client',
  ];

  return (
    <KeyboardAvoidingView
      style={styles.container}
      behavior={Platform.OS === 'ios' ? 'padding' : undefined}
      keyboardVerticalOffset={Platform.OS === 'ios' ? 90 : 0}
    >
      {/* Top action bar */}
      <View style={styles.topBar}>
        <TouchableOpacity
          style={styles.modelInfo}
          onPress={() => setModelPickerVisible(true)}
        >
          <Ionicons name="hardware-chip-outline" size={16} color="#58a6ff" />
          <Text style={styles.modelName} numberOfLines={1}>
            {settings.selectedModel}
          </Text>
          <Ionicons name="chevron-down" size={14} color="#8b949e" />
        </TouchableOpacity>

        <View style={styles.topRightActions}>
          <TouchableOpacity
            style={[
              styles.webToggleBtn,
              settings.webSearchEnabled && styles.webToggleBtnActive,
            ]}
            onPress={() => {
              Haptics.selectionAsync().catch(() => {});
              updateSettings({ webSearchEnabled: !settings.webSearchEnabled });
            }}
          >
            <Ionicons
              name="globe-outline"
              size={14}
              color={settings.webSearchEnabled ? '#22c55e' : '#8b949e'}
            />
            <Text
              style={[
                styles.webToggleText,
                settings.webSearchEnabled && styles.webToggleTextActive,
              ]}
            >
              Web
            </Text>
          </TouchableOpacity>

          <TouchableOpacity
            style={styles.newChatBtn}
            onPress={() => {
              Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => {});
              createNewConversation();
            }}
          >
            <Ionicons name="create-outline" size={16} color="#38bdf8" />
            <Text style={styles.newChatText}>New</Text>
          </TouchableOpacity>
        </View>
      </View>

      {/* Messages list */}
      {messages.length === 0 && !isStreaming ? (
        <ScrollView contentContainerStyle={styles.emptyContainer}>
          <View style={styles.emptyIconWrap}>
            <Ionicons name="sparkles" size={32} color="#38bdf8" />
          </View>
          <Text style={styles.emptyTitle}>OpenJarvis Assistant</Text>
          <Text style={styles.emptySubtitle}>
            Connected to your Mac mini inference host.{'\n'}Tap the model above to switch or start chatting below.
          </Text>

          <View style={styles.startersWrap}>
            <Text style={styles.startersHeader}>Suggested prompts:</Text>
            {starterPrompts.map((prompt, idx) => (
              <TouchableOpacity
                key={idx}
                style={styles.starterChip}
                onPress={() => {
                  Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => {});
                  sendMessage(prompt);
                }}
              >
                <Text style={styles.starterChipText}>{prompt}</Text>
                <Ionicons name="arrow-forward" size={14} color="#8b949e" />
              </TouchableOpacity>
            ))}
          </View>
        </ScrollView>
      ) : (
        <FlatList
          ref={flatListRef}
          data={messages}
          keyExtractor={(item) => item.id}
          renderItem={({ item }) => (
            <MessageBubble
              item={item}
              isLastAssistant={item.id === lastAssistantId}
              isStreaming={isStreaming}
              onRegenerate={regenerateLastResponse}
            />
          )}
          contentContainerStyle={styles.listContent}
          onContentSizeChange={() => flatListRef.current?.scrollToEnd({ animated: true })}
          ListFooterComponent={
            isStreaming ? (
              <View style={[styles.bubbleWrapper, styles.assistantWrapper]}>
                <View style={[styles.bubble, styles.assistantBubble]}>
                  <ToolCallsList toolCalls={streamingToolCalls} />
                  {streamingReasoning ? (
                    <View style={styles.reasoningBox}>
                      <TouchableOpacity
                        style={styles.reasoningHeader}
                        onPress={() => setShowStreamingReasoning(!showStreamingReasoning)}
                      >
                        <Ionicons
                          name={showStreamingReasoning ? 'chevron-down' : 'chevron-forward'}
                          size={14}
                          color="#8b949e"
                        />
                        <Text style={styles.reasoningTitle}>
                          Thinking... ({streamingReasoning.length} chars)
                        </Text>
                        <ActivityIndicator size="small" color="#eab308" style={{ marginLeft: 6 }} />
                      </TouchableOpacity>
                      {showStreamingReasoning && (
                        <Text style={styles.reasoningContent}>{streamingReasoning}</Text>
                      )}
                    </View>
                  ) : null}

                  {streamingContent ? (
                    <View>
                      <Markdown style={markdownStyles}>{streamingContent}</Markdown>
                      <View style={styles.assistantFooter}>
                        <View style={styles.metricsGroup}>
                          <Text style={styles.cursor}>▌</Text>
                          <Text style={styles.metricsText}>{formatDuration(elapsedMs)}</Text>
                        </View>
                      </View>
                    </View>
                  ) : (
                    <View style={styles.streamingIndicator}>
                      <ActivityIndicator size="small" color="#38bdf8" />
                      <Text style={styles.streamingText}>
                        Thinking... {formatDuration(elapsedMs)}
                      </Text>
                    </View>
                  )}
                </View>
              </View>
            ) : undefined
          }
        />
      )}

      {/* Input bar */}
      <View style={styles.inputContainer}>
        <TextInput
          style={styles.input}
          placeholder="Message Jarvis..."
          placeholderTextColor="#8b949e"
          value={input}
          onChangeText={setInput}
          multiline
          maxLength={4000}
        />
        {isStreaming ? (
          <TouchableOpacity
            style={styles.stopButton}
            onPress={() => {
              Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium).catch(() => {});
              stopStreaming();
            }}
          >
            <Ionicons name="stop" size={18} color="#fff" />
          </TouchableOpacity>
        ) : (
          <TouchableOpacity
            style={[styles.sendButton, !input.trim() && styles.sendButtonDisabled]}
            onPress={handleSend}
            disabled={!input.trim()}
          >
            <Ionicons name="arrow-up" size={18} color="#fff" />
          </TouchableOpacity>
        )}
      </View>

      {/* Model Quick-Picker Modal */}
      <Modal
        visible={modelPickerVisible}
        transparent
        animationType="slide"
        onRequestClose={() => setModelPickerVisible(false)}
      >
        <Pressable
          style={styles.modalBackdrop}
          onPress={() => setModelPickerVisible(false)}
        >
          <Pressable style={styles.modalSheet} onPress={() => {}}>
            <View style={styles.modalHandle} />
            <View style={styles.modalHeader}>
              <Text style={styles.modalTitle}>Select Model</Text>
              <TouchableOpacity
                onPress={handleRefreshModels}
                disabled={isRefreshingModels}
                style={styles.modalRefreshBtn}
              >
                {isRefreshingModels ? (
                  <ActivityIndicator size="small" color="#58a6ff" />
                ) : (
                  <Ionicons name="refresh" size={18} color="#58a6ff" />
                )}
              </TouchableOpacity>
            </View>

            <ScrollView style={styles.modalList}>
              {modelChoices.map((m) => {
                const active = m === settings.selectedModel;
                return (
                  <TouchableOpacity
                    key={m}
                    style={[styles.modalOption, active && styles.modalOptionActive]}
                    onPress={() => handleSelectModel(m)}
                  >
                    <View style={styles.modalOptionLeft}>
                      <Ionicons
                        name="hardware-chip-outline"
                        size={18}
                        color={active ? '#38bdf8' : '#8b949e'}
                      />
                      <Text
                        style={[
                          styles.modalOptionText,
                          active && styles.modalOptionTextActive,
                        ]}
                      >
                        {m}
                      </Text>
                    </View>
                    {active && <Ionicons name="checkmark-circle" size={18} color="#38bdf8" />}
                  </TouchableOpacity>
                );
              })}
            </ScrollView>
          </Pressable>
        </Pressable>
      </Modal>
    </KeyboardAvoidingView>
  );
}

const markdownStyles = {
  body: {
    color: '#e6edf3',
    fontSize: 15,
    lineHeight: 22,
  },
  code_inline: {
    backgroundColor: '#21262d',
    color: '#f0883e',
    borderRadius: 4,
    paddingHorizontal: 5,
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
    fontSize: 13,
  },
  code_block: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    padding: 10,
    marginVertical: 6,
    color: '#58a6ff',
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
    fontSize: 13,
  },
  fence: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    padding: 10,
    marginVertical: 6,
    color: '#58a6ff',
    fontFamily: Platform.OS === 'ios' ? 'Menlo' : 'monospace',
    fontSize: 13,
  },
  link: {
    color: '#58a6ff',
  },
  paragraph: {
    marginTop: 0,
    marginBottom: 8,
  },
};

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0d1117',
  },
  topRightActions: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
  },
  webToggleBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#21262d',
    paddingHorizontal: 9,
    paddingVertical: 5,
    borderRadius: 8,
    gap: 4,
    borderWidth: 1,
    borderColor: '#30363d',
  },
  webToggleBtnActive: {
    backgroundColor: '#162b20',
    borderColor: '#22c55e',
  },
  webToggleText: {
    color: '#8b949e',
    fontSize: 12,
    fontWeight: '600',
  },
  webToggleTextActive: {
    color: '#22c55e',
  },
  toolsWrap: {
    gap: 6,
    marginBottom: 8,
  },
  toolCard: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    padding: 8,
  },
  toolCardHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
  },
  toolCardName: {
    color: '#c9d1d9',
    fontSize: 12,
    fontWeight: '600',
    flex: 1,
  },
  toolCardBody: {
    marginTop: 6,
    paddingTop: 6,
    borderTopWidth: 1,
    borderTopColor: '#21262d',
    gap: 4,
  },
  toolCardDetail: {
    color: '#8b949e',
    fontSize: 11,
    lineHeight: 15,
  },
  topBar: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: 16,
    paddingVertical: 10,
    borderBottomWidth: 1,
    borderBottomColor: '#21262d',
    backgroundColor: '#161b22',
  },
  modelInfo: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    backgroundColor: '#21262d',
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 8,
    borderWidth: 1,
    borderColor: '#30363d',
    maxWidth: '62%',
  },
  modelName: {
    color: '#c9d1d9',
    fontSize: 13,
    fontWeight: '600',
    flexShrink: 1,
  },
  newChatBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#21262d',
    paddingHorizontal: 10,
    paddingVertical: 5,
    borderRadius: 8,
    gap: 4,
    borderWidth: 1,
    borderColor: '#30363d',
  },
  newChatText: {
    color: '#38bdf8',
    fontSize: 12,
    fontWeight: '600',
  },
  listContent: {
    paddingHorizontal: 14,
    paddingVertical: 12,
  },
  bubbleWrapper: {
    marginVertical: 6,
    flexDirection: 'row',
  },
  userWrapper: {
    justifyContent: 'flex-end',
  },
  assistantWrapper: {
    justifyContent: 'flex-start',
  },
  bubble: {
    maxWidth: '88%',
    borderRadius: 16,
    paddingHorizontal: 14,
    paddingVertical: 10,
  },
  userBubble: {
    backgroundColor: '#1f6feb',
    borderBottomRightRadius: 4,
  },
  assistantBubble: {
    backgroundColor: '#161b22',
    borderBottomLeftRadius: 4,
    borderWidth: 1,
    borderColor: '#30363d',
  },
  userText: {
    color: '#ffffff',
    fontSize: 15,
    lineHeight: 22,
  },
  reasoningBox: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    padding: 8,
    marginBottom: 8,
  },
  reasoningHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  reasoningTitle: {
    color: '#8b949e',
    fontSize: 12,
    fontWeight: '600',
  },
  reasoningContent: {
    color: '#8b949e',
    fontSize: 12,
    lineHeight: 18,
    marginTop: 6,
    fontStyle: 'italic',
  },
  cursor: {
    color: '#38bdf8',
    fontSize: 14,
    lineHeight: 18,
  },
  streamingIndicator: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    paddingVertical: 4,
  },
  streamingText: {
    color: '#8b949e',
    fontSize: 13,
  },
  assistantFooter: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginTop: 6,
    paddingTop: 6,
    borderTopWidth: 1,
    borderTopColor: '#21262d',
    gap: 12,
  },
  metricsGroup: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 5,
  },
  metricsText: {
    color: '#6e7681',
    fontSize: 11,
    fontWeight: '500',
  },
  bubbleActions: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
  },
  actionIconBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 4,
  },
  copiedText: {
    color: '#22c55e',
    fontSize: 11,
    fontWeight: '600',
  },
  emptyContainer: {
    flexGrow: 1,
    justifyContent: 'center',
    alignItems: 'center',
    paddingHorizontal: 24,
    paddingVertical: 24,
  },
  emptyIconWrap: {
    width: 60,
    height: 60,
    borderRadius: 30,
    backgroundColor: '#21262d',
    justifyContent: 'center',
    alignItems: 'center',
    marginBottom: 16,
    borderWidth: 1,
    borderColor: '#30363d',
  },
  emptyTitle: {
    color: '#f0f6fc',
    fontSize: 20,
    fontWeight: '700',
    marginBottom: 8,
  },
  emptySubtitle: {
    color: '#8b949e',
    fontSize: 14,
    textAlign: 'center',
    lineHeight: 20,
    marginBottom: 24,
  },
  startersWrap: {
    width: '100%',
    gap: 8,
  },
  startersHeader: {
    color: '#6e7681',
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 4,
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  starterChip: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    backgroundColor: '#161b22',
    borderWidth: 1,
    borderColor: '#30363d',
    paddingHorizontal: 14,
    paddingVertical: 10,
    borderRadius: 10,
  },
  starterChipText: {
    color: '#c9d1d9',
    fontSize: 13,
    flex: 1,
    marginRight: 8,
  },
  inputContainer: {
    flexDirection: 'row',
    alignItems: 'flex-end',
    paddingHorizontal: 12,
    paddingVertical: 10,
    backgroundColor: '#161b22',
    borderTopWidth: 1,
    borderTopColor: '#30363d',
    gap: 8,
  },
  input: {
    flex: 1,
    minHeight: 40,
    maxHeight: 120,
    backgroundColor: '#0d1117',
    borderWidth: 1,
    borderColor: '#30363d',
    borderRadius: 20,
    paddingHorizontal: 16,
    paddingTop: 10,
    paddingBottom: 10,
    color: '#f0f6fc',
    fontSize: 15,
  },
  sendButton: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: '#1f6feb',
    justifyContent: 'center',
    alignItems: 'center',
  },
  sendButtonDisabled: {
    backgroundColor: '#21262d',
    opacity: 0.6,
  },
  stopButton: {
    width: 38,
    height: 38,
    borderRadius: 19,
    backgroundColor: '#da3633',
    justifyContent: 'center',
    alignItems: 'center',
  },
  modalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.6)',
    justifyContent: 'flex-end',
  },
  modalSheet: {
    backgroundColor: '#161b22',
    borderTopLeftRadius: 20,
    borderTopRightRadius: 20,
    borderTopWidth: 1,
    borderColor: '#30363d',
    paddingHorizontal: 16,
    paddingBottom: 34,
    paddingTop: 10,
    maxHeight: '60%',
  },
  modalHandle: {
    width: 40,
    height: 4,
    borderRadius: 2,
    backgroundColor: '#30363d',
    alignSelf: 'center',
    marginBottom: 12,
  },
  modalHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
  },
  modalTitle: {
    color: '#f0f6fc',
    fontSize: 17,
    fontWeight: '700',
  },
  modalRefreshBtn: {
    padding: 4,
  },
  modalList: {
    gap: 8,
  },
  modalOption: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    padding: 14,
    borderRadius: 10,
    backgroundColor: '#0d1117',
    borderWidth: 1,
    borderColor: '#30363d',
    marginBottom: 8,
  },
  modalOptionActive: {
    borderColor: '#38bdf8',
    backgroundColor: '#1c2d42',
  },
  modalOptionLeft: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 10,
  },
  modalOptionText: {
    color: '#c9d1d9',
    fontSize: 14,
    fontWeight: '500',
  },
  modalOptionTextActive: {
    color: '#38bdf8',
    fontWeight: '700',
  },
});
