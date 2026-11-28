import React, { useState } from 'react';
import {
  ActivityIndicator,
  ScrollView,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import * as Haptics from 'expo-haptics';
import { useRouter } from 'expo-router';
import { useApp } from '../../src/context/AppContext';

const TOOL_CATEGORIES = [
  {
    title: 'Live Web & Real-Time',
    icon: 'globe-outline' as const,
    tools: ['web_search', 'weather', 'fx_macro', 'http_request', 'browser', 'browser_axtree'],
    samplePrompt: 'Search the web for the latest AI news today',
  },
  {
    title: 'Memory & Knowledge',
    icon: 'library-outline' as const,
    tools: [
      'memory_manage',
      'user_profile_manage',
      'retrieval',
      'knowledge_tools',
      'knowledge_search',
      'knowledge_sql',
      'scan_chunks',
      'storage_tools',
      'digest_collect',
    ],
    samplePrompt: 'Remember that I prefer concise TypeScript examples',
  },
  {
    title: 'Code, Files & System',
    icon: 'code-slash-outline' as const,
    tools: [
      'code_interpreter',
      'code_interpreter_docker',
      'repl',
      'shell_exec',
      'docker_shell_exec',
      'file_read',
      'file_write',
      'apply_patch',
      'git_tool',
      'db_query',
    ],
    samplePrompt: 'Check git status in the current workspace',
  },
  {
    title: 'Media, Voice & Docs',
    icon: 'mic-outline' as const,
    tools: ['pdf_tool', 'image_tool', 'audio_tool', 'text_to_speech'],
  },
  {
    title: 'Apple, Proactive & Extensibility',
    icon: 'apps-outline' as const,
    tools: [
      'apple_calendar',
      'proactive_tools',
      'channel_tools',
      'calculator',
      'think',
      'llm_tool',
      'skill_manage',
      'mcp_adapter',
      'agent_tools',
    ],
  },
];

export default function JarvisHubScreen() {
  const router = useRouter();
  const {
    serverMode,
    serverInfo,
    savings,
    pendingApprovals,
    refreshJarvisState,
    handleApproval,
    sendMessage,
    createNewConversation,
  } = useApp();

  const [refreshing, setRefreshing] = useState(false);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);

  const onRefresh = async () => {
    setRefreshing(true);
    await refreshJarvisState();
    setRefreshing(false);
  };

  const onDecision = async (actionId: string, decision: 'approve' | 'deny') => {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Medium).catch(() => {});
    setBusyActionId(actionId);
    await handleApproval(actionId, decision);
    setBusyActionId(null);
  };

  const handleTryPrompt = async (prompt: string) => {
    Haptics.impactAsync(Haptics.ImpactFeedbackStyle.Light).catch(() => {});
    await createNewConversation();
    router.push('/(tabs)');
    sendMessage(prompt);
  };

  const isOpenJarvis = serverMode === 'openjarvis';

  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      {/* Server Runtime Card */}
      <View style={styles.card}>
        <View style={styles.cardHeaderRow}>
          <View style={styles.cardHeader}>
            <Ionicons name="flash" size={18} color="#38bdf8" />
            <Text style={styles.cardTitle}>OpenJarvis Runtime</Text>
          </View>
          <TouchableOpacity onPress={onRefresh} disabled={refreshing} style={styles.refreshBtn}>
            {refreshing ? (
              <ActivityIndicator size="small" color="#38bdf8" />
            ) : (
              <Ionicons name="refresh" size={16} color="#38bdf8" />
            )}
          </TouchableOpacity>
        </View>

        <View style={styles.modeRow}>
          <View
            style={[
              styles.modeBadge,
              isOpenJarvis ? styles.modeBadgeJarvis : styles.modeBadgeOllama,
            ]}
          >
            <Text style={styles.modeBadgeText}>
              {isOpenJarvis
                ? 'OpenJarvis Server Active'
                : serverMode === 'ollama'
                ? 'Raw Ollama Mode (:11434)'
                : 'Server Offline'}
            </Text>
          </View>
        </View>

        {isOpenJarvis && serverInfo ? (
          <View style={styles.infoGrid}>
            <Text style={styles.infoItem}>Agent: {serverInfo.agent || 'default'}</Text>
            <Text style={styles.infoItem}>Engine: {serverInfo.engine || 'ollama'}</Text>
            <Text style={styles.infoItem}>Model: {serverInfo.model || 'auto'}</Text>
          </View>
        ) : (
          <Text style={styles.helperText}>
            Run <Text style={styles.codeText}>openjarvis serve --host 0.0.0.0 --port 8000</Text> on
            your Mac mini and switch Server URL in Settings to enable server-side agent tools &
            approvals.
          </Text>
        )}
      </View>

      {/* Pending Tool Approvals */}
      <View style={styles.card}>
        <View style={styles.cardHeader}>
          <Ionicons name="shield-checkmark-outline" size={18} color="#eab308" />
          <Text style={styles.cardTitle}>
            Pending Approvals ({pendingApprovals.length})
          </Text>
        </View>

        {pendingApprovals.length === 0 ? (
          <Text style={styles.emptyText}>No pending tool approvals right now.</Text>
        ) : (
          pendingApprovals.map((action) => (
            <View key={action.id} style={styles.approvalBox}>
              <View style={styles.approvalTop}>
                <Text style={styles.approvalType}>{action.action_type}</Text>
                <Text style={styles.approvalTier}>{action.tier}</Text>
              </View>
              <Text style={styles.approvalDesc}>{action.description}</Text>
              <View style={styles.approvalActions}>
                <TouchableOpacity
                  style={styles.approveBtn}
                  onPress={() => onDecision(action.id, 'approve')}
                  disabled={busyActionId === action.id}
                >
                  <Ionicons name="checkmark" size={15} color="#fff" />
                  <Text style={styles.approvalBtnText}>Approve</Text>
                </TouchableOpacity>
                <TouchableOpacity
                  style={styles.denyBtn}
                  onPress={() => onDecision(action.id, 'deny')}
                  disabled={busyActionId === action.id}
                >
                  <Ionicons name="close" size={15} color="#fff" />
                  <Text style={styles.approvalBtnText}>Deny</Text>
                </TouchableOpacity>
              </View>
            </View>
          ))
        )}
      </View>

      {/* Local Savings Telemetry */}
      {isOpenJarvis && savings && (
        <View style={styles.card}>
          <View style={styles.cardHeader}>
            <Ionicons name="trending-up-outline" size={18} color="#22c55e" />
            <Text style={styles.cardTitle}>Session Telemetry & Savings</Text>
          </View>
          <View style={styles.statsRow}>
            <View style={styles.statBox}>
              <Text style={styles.statValue}>{savings.total_calls ?? 0}</Text>
              <Text style={styles.statLabel}>Local Calls</Text>
            </View>
            <View style={styles.statBox}>
              <Text style={styles.statValue}>
                {((savings.prompt_tokens ?? 0) + (savings.completion_tokens ?? 0)).toLocaleString()}
              </Text>
              <Text style={styles.statLabel}>Tokens</Text>
            </View>
            <View style={styles.statBox}>
              <Text style={[styles.statValue, { color: '#22c55e' }]}>
                ${(savings.estimated_savings_usd ?? 0).toFixed(2)}
              </Text>
              <Text style={styles.statLabel}>Saved</Text>
            </View>
          </View>
        </View>
      )}

      {/* 37 Built-in Tools Catalog */}
      <View style={styles.card}>
        <View style={styles.cardHeader}>
          <Ionicons name="construct-outline" size={18} color="#58a6ff" />
          <Text style={styles.cardTitle}>OpenJarvis Toolkit (37 Modules)</Text>
        </View>

        {TOOL_CATEGORIES.map((cat) => (
          <View key={cat.title} style={styles.categoryBlock}>
            <View style={styles.categoryHeader}>
              <Ionicons name={cat.icon} size={15} color="#c9d1d9" />
              <Text style={styles.categoryTitle}>{cat.title}</Text>
            </View>
            <View style={styles.toolChipsWrap}>
              {cat.tools.map((toolName) => (
                <View key={toolName} style={styles.toolChip}>
                  <View
                    style={[
                      styles.toolDot,
                      {
                        backgroundColor:
                          isOpenJarvis || toolName === 'web_search' ? '#22c55e' : '#6e7681',
                      },
                    ]}
                  />
                  <Text style={styles.toolChipText}>{toolName}</Text>
                </View>
              ))}
            </View>
            {cat.samplePrompt && (
              <TouchableOpacity
                style={styles.tryBtn}
                onPress={() => handleTryPrompt(cat.samplePrompt!)}
              >
                <Text style={styles.tryBtnText}>Try: "{cat.samplePrompt}"</Text>
                <Ionicons name="arrow-forward" size={13} color="#38bdf8" />
              </TouchableOpacity>
            )}
          </View>
        ))}
      </View>
    </ScrollView>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0d1117',
  },
  content: {
    padding: 16,
    gap: 14,
    paddingBottom: 40,
  },
  card: {
    backgroundColor: '#161b22',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 12,
    padding: 16,
  },
  cardHeaderRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 10,
  },
  cardHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginBottom: 10,
  },
  cardTitle: {
    color: '#f0f6fc',
    fontSize: 16,
    fontWeight: '600',
  },
  refreshBtn: {
    padding: 4,
  },
  modeRow: {
    flexDirection: 'row',
    marginBottom: 10,
  },
  modeBadge: {
    paddingHorizontal: 10,
    paddingVertical: 4,
    borderRadius: 6,
    borderWidth: 1,
  },
  modeBadgeJarvis: {
    backgroundColor: '#162b20',
    borderColor: '#22c55e',
  },
  modeBadgeOllama: {
    backgroundColor: '#1c2d42',
    borderColor: '#38bdf8',
  },
  modeBadgeText: {
    color: '#e6edf3',
    fontSize: 12,
    fontWeight: '600',
  },
  infoGrid: {
    gap: 4,
  },
  infoItem: {
    color: '#c9d1d9',
    fontSize: 13,
  },
  helperText: {
    color: '#8b949e',
    fontSize: 12,
    lineHeight: 18,
  },
  codeText: {
    color: '#58a6ff',
    fontWeight: '600',
  },
  emptyText: {
    color: '#8b949e',
    fontSize: 13,
  },
  approvalBox: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 10,
    padding: 12,
    marginTop: 8,
  },
  approvalTop: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    marginBottom: 6,
  },
  approvalType: {
    color: '#eab308',
    fontSize: 13,
    fontWeight: '700',
  },
  approvalTier: {
    color: '#8b949e',
    fontSize: 11,
  },
  approvalDesc: {
    color: '#e6edf3',
    fontSize: 13,
    lineHeight: 18,
    marginBottom: 10,
  },
  approvalActions: {
    flexDirection: 'row',
    gap: 10,
  },
  approveBtn: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#238636',
    borderRadius: 8,
    paddingVertical: 8,
    gap: 4,
  },
  denyBtn: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#da3633',
    borderRadius: 8,
    paddingVertical: 8,
    gap: 4,
  },
  approvalBtnText: {
    color: '#ffffff',
    fontSize: 13,
    fontWeight: '600',
  },
  statsRow: {
    flexDirection: 'row',
    gap: 10,
  },
  statBox: {
    flex: 1,
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    padding: 10,
    alignItems: 'center',
  },
  statValue: {
    color: '#f0f6fc',
    fontSize: 16,
    fontWeight: '700',
  },
  statLabel: {
    color: '#8b949e',
    fontSize: 11,
    marginTop: 2,
  },
  categoryBlock: {
    marginTop: 12,
    paddingTop: 12,
    borderTopWidth: 1,
    borderTopColor: '#21262d',
  },
  categoryHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 6,
    marginBottom: 8,
  },
  categoryTitle: {
    color: '#e6edf3',
    fontSize: 13,
    fontWeight: '600',
  },
  toolChipsWrap: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 6,
  },
  toolChip: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 6,
    paddingHorizontal: 8,
    paddingVertical: 4,
    gap: 5,
  },
  toolDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
  },
  toolChipText: {
    color: '#c9d1d9',
    fontSize: 11,
    fontWeight: '500',
  },
  tryBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'space-between',
    backgroundColor: '#1c2d42',
    borderColor: '#38bdf8',
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 10,
    paddingVertical: 7,
    marginTop: 8,
  },
  tryBtnText: {
    color: '#38bdf8',
    fontSize: 12,
    fontWeight: '500',
    flex: 1,
    marginRight: 6,
  },
});
