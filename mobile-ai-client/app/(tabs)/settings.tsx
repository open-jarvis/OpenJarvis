import React, { useEffect, useState } from 'react';
import {
  ActivityIndicator,
  Alert,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useApp } from '../../src/context/AppContext';
import { testConnection } from '../../src/api';
import { ReasoningEffort } from '../../src/types';

export default function SettingsScreen() {
  const {
    settings,
    updateSettings,
    resetSettings,
    availableModels,
    refreshModels,
    connectionStatus,
    serverLatency,
  } = useApp();

  const [serverUrl, setServerUrl] = useState(settings.serverUrl);
  const [apiKey, setApiKey] = useState(settings.apiKey);
  const [cfClientId, setCfClientId] = useState(settings.cfClientId || '');
  const [cfClientSecret, setCfClientSecret] = useState(settings.cfClientSecret || '');
  const [tavilyApiKey, setTavilyApiKey] = useState(settings.tavilyApiKey || '');
  const [selectedModel, setSelectedModel] = useState(settings.selectedModel);
  const [systemPrompt, setSystemPrompt] = useState(settings.systemPrompt);
  const [temperature, setTemperature] = useState(settings.temperature.toString());
  const [reasoningEffort, setReasoningEffort] = useState<ReasoningEffort>(
    settings.reasoningEffort ?? 'none'
  );
  const [contextWindowSize, setContextWindowSize] = useState(
    settings.contextWindowSize.toString()
  );

  const [isTesting, setIsTesting] = useState(false);
  const [testResult, setTestResult] = useState<{
    success: boolean;
    latencyMs: number;
    models: string[];
    error?: string;
  } | null>(null);

  const [isRefreshingModels, setIsRefreshingModels] = useState(false);
  const [saveSuccess, setSaveSuccess] = useState(false);

  // Keep form synced with persisted settings once loaded
  useEffect(() => {
    setServerUrl(settings.serverUrl);
    setApiKey(settings.apiKey);
    setCfClientId(settings.cfClientId || '');
    setCfClientSecret(settings.cfClientSecret || '');
    setTavilyApiKey(settings.tavilyApiKey || '');
    setSelectedModel(settings.selectedModel);
    setSystemPrompt(settings.systemPrompt);
    setTemperature(settings.temperature.toString());
    setReasoningEffort(settings.reasoningEffort ?? 'none');
    setContextWindowSize(settings.contextWindowSize.toString());
  }, [settings]);

  const handleTestConnection = async () => {
    setIsTesting(true);
    setTestResult(null);
    const result = await testConnection(serverUrl, apiKey, cfClientId, cfClientSecret);
    setIsTesting(false);
    setTestResult(result);
  };

  const handleRefreshModels = async () => {
    setIsRefreshingModels(true);
    const models = await refreshModels();
    setIsRefreshingModels(false);
    if (models.length > 0) {
      Alert.alert('Models Refreshed', `Found ${models.length} models on server.`);
    } else {
      Alert.alert('No Models Found', 'Could not retrieve models from the specified endpoint.');
    }
  };

  const handleSave = async () => {
    const windowSize = parseInt(contextWindowSize, 10) || 15;
    const parsedTemp = parseFloat(temperature);
    const clampedTemp = Number.isNaN(parsedTemp)
      ? 0.7
      : Math.max(0, Math.min(2, parsedTemp));

    await updateSettings({
      serverUrl,
      apiKey,
      cfClientId,
      cfClientSecret,
      tavilyApiKey,
      selectedModel,
      systemPrompt,
      temperature: clampedTemp,
      reasoningEffort,
      contextWindowSize: windowSize,
    });
    setSaveSuccess(true);
    setTimeout(() => setSaveSuccess(false), 2500);
  };

  const handleReset = () => {
    Alert.alert(
      'Reset Settings',
      'Are you sure you want to restore default Tailscale configuration?',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Reset',
          style: 'destructive',
          onPress: async () => {
            await resetSettings();
            setTestResult(null);
          },
        },
      ]
    );
  };

  const displayModels =
    availableModels.length > 0
      ? availableModels
      : ['qwen3.5:4b', 'qwen3.5:9b', 'qwen2.5:14b', 'tev1:0.8b', 'gemma3:12b'];

  const tempPresets = [
    { label: 'Precise (0.2)', val: '0.2' },
    { label: 'Balanced (0.7)', val: '0.7' },
    { label: 'Creative (1.1)', val: '1.1' },
  ];

  const reasoningPresets: { label: string; val: ReasoningEffort }[] = [
    { label: 'Off (Fast)', val: 'none' },
    { label: 'Low', val: 'low' },
    { label: 'Deep', val: 'medium' },
  ];

  return (
    <ScrollView style={styles.container} contentContainerStyle={styles.content}>
      {saveSuccess && (
        <View style={styles.savedBanner}>
          <Ionicons name="checkmark-circle" size={18} color="#22c55e" />
          <Text style={styles.savedBannerText}>Settings saved successfully!</Text>
        </View>
      )}

      {/* Connection Status Card */}
      <View style={styles.sectionCard}>
        <View style={styles.cardHeader}>
          <Ionicons name="pulse-outline" size={18} color="#58a6ff" />
          <Text style={styles.cardTitle}>Backend Status</Text>
        </View>

        <View style={styles.statusRow}>
          <View
            style={[
              styles.statusDot,
              {
                backgroundColor:
                  connectionStatus === 'connected'
                    ? '#22c55e'
                    : connectionStatus === 'connecting'
                    ? '#eab308'
                    : '#ef4444',
              },
            ]}
          />
          <Text style={styles.statusLabel}>
            {connectionStatus === 'connected'
              ? `Connected (${serverLatency || 0} ms roundtrip)`
              : connectionStatus === 'connecting'
              ? 'Connecting to Ollama host...'
              : 'Host Unreachable'}
          </Text>
        </View>

        <Text style={styles.statusDescription}>
          Works over private Tailscale mesh (Phase 1) or Cloudflare HTTPS Tunnel (Phase 2).
        </Text>
      </View>

      {/* Server URL Section */}
      <View style={styles.sectionCard}>
        <View style={styles.cardHeader}>
          <Ionicons name="server-outline" size={18} color="#58a6ff" />
          <Text style={styles.cardTitle}>Server Endpoint</Text>
        </View>

        <Text style={styles.inputLabel}>Ollama / OpenJarvis Host URL</Text>
        <TextInput
          style={styles.input}
          value={serverUrl}
          onChangeText={setServerUrl}
          placeholder="http://100.67.169.45:11434"
          placeholderTextColor="#8b949e"
          autoCapitalize="none"
          autoCorrect={false}
        />

        <View style={[styles.modelChipsWrap, { marginTop: 8 }]}>
          <TouchableOpacity
            style={styles.presetChip}
            onPress={() => setServerUrl('http://100.67.169.45:8000')}
          >
            <Text style={styles.presetChipText}>OpenJarvis (:8000)</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={styles.presetChip}
            onPress={() => setServerUrl('http://100.67.169.45:11434')}
          >
            <Text style={styles.presetChipText}>Ollama (:11434)</Text>
          </TouchableOpacity>
          <TouchableOpacity
            style={styles.presetChip}
            onPress={() => setServerUrl('http://localhost:11434')}
          >
            <Text style={styles.presetChipText}>Localhost</Text>
          </TouchableOpacity>
        </View>

        <TouchableOpacity
          style={styles.testBtn}
          onPress={handleTestConnection}
          disabled={isTesting}
        >
          {isTesting ? (
            <ActivityIndicator size="small" color="#38bdf8" />
          ) : (
            <>
              <Ionicons name="wifi-outline" size={16} color="#38bdf8" />
              <Text style={styles.testBtnText}>Test Server Connection</Text>
            </>
          )}
        </TouchableOpacity>

        {testResult && (
          <View
            style={[
              styles.testResultBox,
              testResult.success ? styles.testSuccessBox : styles.testErrorBox,
            ]}
          >
            <Ionicons
              name={testResult.success ? 'checkmark-circle' : 'alert-circle'}
              size={18}
              color={testResult.success ? '#22c55e' : '#ef4444'}
            />
            <View style={{ flex: 1 }}>
              <Text
                style={[
                  styles.testResultTitle,
                  { color: testResult.success ? '#22c55e' : '#ef4444' },
                ]}
              >
                {testResult.success
                  ? `Reachable! Latency: ${testResult.latencyMs}ms`
                  : 'Connection Failed'}
              </Text>
              <Text style={styles.testResultDetail}>
                {testResult.success
                  ? `Discovered ${testResult.models.length} models: ${testResult.models.join(
                      ', '
                    )}`
                  : testResult.error}
              </Text>
            </View>
          </View>
        )}
      </View>

      {/* Model Selection Section */}
      <View style={styles.sectionCard}>
        <View style={styles.cardHeaderRow}>
          <View style={styles.cardHeader}>
            <Ionicons name="hardware-chip-outline" size={18} color="#58a6ff" />
            <Text style={styles.cardTitle}>Inference Model</Text>
          </View>
          <TouchableOpacity
            style={styles.refreshBtn}
            onPress={handleRefreshModels}
            disabled={isRefreshingModels}
          >
            {isRefreshingModels ? (
              <ActivityIndicator size="small" color="#58a6ff" />
            ) : (
              <Ionicons name="refresh" size={16} color="#58a6ff" />
            )}
          </TouchableOpacity>
        </View>

        <Text style={styles.inputLabel}>Available on Mac mini:</Text>
        <View style={styles.modelChipsWrap}>
          {displayModels.map((m) => {
            const isSelected = selectedModel === m;
            return (
              <TouchableOpacity
                key={m}
                style={[styles.modelChip, isSelected && styles.activeModelChip]}
                onPress={() => setSelectedModel(m)}
              >
                {isSelected && (
                  <Ionicons name="checkmark" size={14} color="#38bdf8" style={{ marginRight: 4 }} />
                )}
                <Text
                  style={[styles.modelChipText, isSelected && styles.activeModelChipText]}
                >
                  {m}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>Custom / Manual Model Name</Text>
        <TextInput
          style={styles.input}
          value={selectedModel}
          onChangeText={setSelectedModel}
          placeholder="qwen3.5:4b"
          placeholderTextColor="#8b949e"
          autoCapitalize="none"
          autoCorrect={false}
        />
      </View>

      {/* System Prompt, Temperature & Sliding Window */}
      <View style={styles.sectionCard}>
        <View style={styles.cardHeader}>
          <Ionicons name="options-outline" size={18} color="#58a6ff" />
          <Text style={styles.cardTitle}>Context & Generation</Text>
        </View>

        <Text style={styles.inputLabel}>System Prompt</Text>
        <TextInput
          style={[styles.input, styles.textArea]}
          value={systemPrompt}
          onChangeText={setSystemPrompt}
          placeholder="System instructions..."
          placeholderTextColor="#8b949e"
          multiline
          numberOfLines={3}
        />

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>Temperature</Text>
        <View style={styles.modelChipsWrap}>
          {tempPresets.map((preset) => {
            const active = temperature === preset.val;
            return (
              <TouchableOpacity
                key={preset.val}
                style={[styles.modelChip, active && styles.activeModelChip]}
                onPress={() => setTemperature(preset.val)}
              >
                <Text
                  style={[styles.modelChipText, active && styles.activeModelChipText]}
                >
                  {preset.label}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>Thinking Mode (Qwen 3.5)</Text>
        <View style={styles.modelChipsWrap}>
          {reasoningPresets.map((preset) => {
            const active = reasoningEffort === preset.val;
            return (
              <TouchableOpacity
                key={preset.val}
                style={[styles.modelChip, active && styles.activeModelChip]}
                onPress={() => setReasoningEffort(preset.val)}
              >
                <Text
                  style={[styles.modelChipText, active && styles.activeModelChipText]}
                >
                  {preset.label}
                </Text>
              </TouchableOpacity>
            );
          })}
        </View>
        <Text style={styles.helperText}>
          Off gives instant ~0.4s replies; Low/Deep enables step-by-step reasoning.
        </Text>

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>
          Sliding Context Window (Turn limit)
        </Text>
        <TextInput
          style={styles.input}
          value={contextWindowSize}
          onChangeText={setContextWindowSize}
          keyboardType="numeric"
          placeholder="15"
          placeholderTextColor="#8b949e"
        />
        <Text style={styles.helperText}>
          Keeps the last N messages to avoid model memory exhaustion.
        </Text>
      </View>

      {/* Authentication */}
      <View style={styles.sectionCard}>
        <View style={styles.cardHeader}>
          <Ionicons name="key-outline" size={18} color="#58a6ff" />
          <Text style={styles.cardTitle}>Security & Access Tokens</Text>
        </View>

        <Text style={styles.inputLabel}>API Bearer Token (Optional)</Text>
        <TextInput
          style={styles.input}
          value={apiKey}
          onChangeText={setApiKey}
          placeholder="Optional Bearer token"
          placeholderTextColor="#8b949e"
          secureTextEntry
          autoCapitalize="none"
        />

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>
          Cloudflare Access Client ID (Optional)
        </Text>
        <TextInput
          style={styles.input}
          value={cfClientId}
          onChangeText={setCfClientId}
          placeholder="CF-Access-Client-Id"
          placeholderTextColor="#8b949e"
          autoCapitalize="none"
          autoCorrect={false}
        />

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>
          Cloudflare Access Client Secret (Optional)
        </Text>
        <TextInput
          style={styles.input}
          value={cfClientSecret}
          onChangeText={setCfClientSecret}
          placeholder="CF-Access-Client-Secret"
          placeholderTextColor="#8b949e"
          secureTextEntry
          autoCapitalize="none"
        />

        <Text style={[styles.inputLabel, { marginTop: 12 }]}>
          Tavily Web Search API Key (Optional)
        </Text>
        <TextInput
          style={styles.input}
          value={tavilyApiKey}
          onChangeText={setTavilyApiKey}
          placeholder="tvly-... (optional for raw Ollama web search)"
          placeholderTextColor="#8b949e"
          secureTextEntry
          autoCapitalize="none"
        />
        <Text style={styles.helperText}>
          Leave blank for unauthenticated local Tailscale testing or when using OpenJarvis Server (:8000).
        </Text>
      </View>

      {/* Action Buttons */}
      <View style={styles.actionRow}>
        <TouchableOpacity style={styles.saveButton} onPress={handleSave}>
          <Ionicons name="save-outline" size={18} color="#fff" />
          <Text style={styles.saveButtonText}>Save Settings</Text>
        </TouchableOpacity>

        <TouchableOpacity style={styles.resetButton} onPress={handleReset}>
          <Text style={styles.resetButtonText}>Reset Defaults</Text>
        </TouchableOpacity>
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
    gap: 16,
    paddingBottom: 40,
  },
  savedBanner: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#1c3326',
    borderColor: '#22c55e',
    borderWidth: 1,
    borderRadius: 8,
    padding: 12,
    gap: 8,
  },
  savedBannerText: {
    color: '#22c55e',
    fontSize: 14,
    fontWeight: '600',
  },
  sectionCard: {
    backgroundColor: '#161b22',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 12,
    padding: 16,
  },
  cardHeader: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginBottom: 12,
  },
  cardHeaderRow: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
  },
  cardTitle: {
    color: '#f0f6fc',
    fontSize: 16,
    fontWeight: '600',
  },
  refreshBtn: {
    padding: 4,
  },
  statusRow: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 8,
    marginBottom: 6,
  },
  statusDot: {
    width: 10,
    height: 10,
    borderRadius: 5,
  },
  statusLabel: {
    color: '#e6edf3',
    fontSize: 14,
    fontWeight: '600',
  },
  statusDescription: {
    color: '#8b949e',
    fontSize: 12,
    lineHeight: 16,
  },
  inputLabel: {
    color: '#8b949e',
    fontSize: 12,
    fontWeight: '600',
    marginBottom: 6,
    textTransform: 'uppercase',
    letterSpacing: 0.5,
  },
  input: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: '#f0f6fc',
    fontSize: 14,
  },
  textArea: {
    minHeight: 80,
    textAlignVertical: 'top',
  },
  helperText: {
    color: '#6e7681',
    fontSize: 11,
    marginTop: 4,
  },
  presetChip: {
    backgroundColor: '#21262d',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 6,
    paddingHorizontal: 10,
    paddingVertical: 5,
  },
  presetChipText: {
    color: '#8b949e',
    fontSize: 11,
    fontWeight: '500',
  },
  testBtn: {
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#21262d',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    paddingVertical: 10,
    marginTop: 10,
    gap: 6,
  },
  testBtnText: {
    color: '#38bdf8',
    fontSize: 13,
    fontWeight: '600',
  },
  testResultBox: {
    flexDirection: 'row',
    alignItems: 'flex-start',
    gap: 10,
    borderRadius: 8,
    borderWidth: 1,
    padding: 10,
    marginTop: 10,
  },
  testSuccessBox: {
    backgroundColor: '#162b20',
    borderColor: '#22c55e',
  },
  testErrorBox: {
    backgroundColor: '#2b1616',
    borderColor: '#ef4444',
  },
  testResultTitle: {
    fontSize: 13,
    fontWeight: '600',
    marginBottom: 2,
  },
  testResultDetail: {
    color: '#c9d1d9',
    fontSize: 11,
    lineHeight: 16,
  },
  modelChipsWrap: {
    flexDirection: 'row',
    flexWrap: 'wrap',
    gap: 8,
    marginBottom: 4,
  },
  modelChip: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#21262d',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 7,
  },
  activeModelChip: {
    backgroundColor: '#1c2d42',
    borderColor: '#38bdf8',
  },
  modelChipText: {
    color: '#c9d1d9',
    fontSize: 12,
    fontWeight: '500',
  },
  activeModelChipText: {
    color: '#38bdf8',
    fontWeight: '600',
  },
  actionRow: {
    flexDirection: 'row',
    gap: 12,
    marginTop: 4,
  },
  saveButton: {
    flex: 1,
    flexDirection: 'row',
    alignItems: 'center',
    justifyContent: 'center',
    backgroundColor: '#1f6feb',
    borderRadius: 8,
    paddingVertical: 12,
    gap: 8,
  },
  saveButtonText: {
    color: '#ffffff',
    fontSize: 15,
    fontWeight: '600',
  },
  resetButton: {
    paddingHorizontal: 16,
    justifyContent: 'center',
    alignItems: 'center',
    backgroundColor: '#21262d',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
  },
  resetButtonText: {
    color: '#8b949e',
    fontSize: 13,
    fontWeight: '600',
  },
});
