import React from 'react';
import { Tabs } from 'expo-router';
import { Ionicons } from '@expo/vector-icons';
import { StyleSheet, Text, View } from 'react-native';
import { useSafeAreaInsets } from 'react-native-safe-area-context';
import { useApp } from '../../src/context/AppContext';

function ConnectionBadge() {
  const { connectionStatus, serverLatency, serverMode, settings } = useApp();

  let dotColor = '#ef4444'; // red
  let statusText = 'Offline';

  if (connectionStatus === 'connected') {
    dotColor = '#22c55e'; // green
    const modeLabel = serverMode === 'openjarvis' ? 'Jarvis' : 'Ollama';
    statusText = serverLatency !== null ? `${modeLabel} · ${serverLatency}ms` : modeLabel;
  } else if (connectionStatus === 'connecting') {
    dotColor = '#eab308'; // yellow
    statusText = 'Connecting...';
  }

  return (
    <View style={styles.badgeContainer}>
      <View style={[styles.dot, { backgroundColor: dotColor }]} />
      <Text style={styles.badgeText}>{statusText}</Text>
      <View style={styles.modelPill}>
        <Text style={styles.modelPillText} numberOfLines={1}>
          {settings.selectedModel}
        </Text>
      </View>
    </View>
  );
}

export default function TabLayout() {
  const insets = useSafeAreaInsets();
  const { pendingApprovals } = useApp();

  return (
    <Tabs
      screenOptions={{
        headerStyle: {
          backgroundColor: '#161b22',
          borderBottomWidth: 1,
          borderBottomColor: '#30363d',
        },
        headerTitleAlign: 'left',
        headerTitle: () => (
          <View style={styles.headerTitleWrap}>
            <Text style={styles.appTitle}>OpenJarvis</Text>
            <ConnectionBadge />
          </View>
        ),
        tabBarStyle: {
          backgroundColor: '#161b22',
          borderTopWidth: 1,
          borderTopColor: '#30363d',
          height: 60 + insets.bottom,
          paddingBottom: insets.bottom > 0 ? insets.bottom : 8,
          paddingTop: 6,
        },
        tabBarActiveTintColor: '#38bdf8',
        tabBarInactiveTintColor: '#8b949e',
        tabBarLabelStyle: {
          fontSize: 12,
          fontWeight: '600',
        },
      }}
    >
      <Tabs.Screen
        name="index"
        options={{
          title: 'Chat',
          tabBarIcon: ({ color, size }) => (
            <Ionicons name="chatbubbles" size={size} color={color ? String(color) : '#8b949e'} />
          ),
        }}
      />
      <Tabs.Screen
        name="history"
        options={{
          title: 'History',
          tabBarIcon: ({ color, size }) => (
            <Ionicons name="time-outline" size={size} color={color ? String(color) : '#8b949e'} />
          ),
        }}
      />
      <Tabs.Screen
        name="jarvis"
        options={{
          title: 'Jarvis',
          tabBarBadge: pendingApprovals.length > 0 ? pendingApprovals.length : undefined,
          tabBarIcon: ({ color, size }) => (
            <Ionicons name="flash-outline" size={size} color={color ? String(color) : '#8b949e'} />
          ),
        }}
      />
      <Tabs.Screen
        name="settings"
        options={{
          title: 'Settings',
          tabBarIcon: ({ color, size }) => (
            <Ionicons name="settings-outline" size={size} color={color ? String(color) : '#8b949e'} />
          ),
        }}
      />
    </Tabs>
  );
}

const styles = StyleSheet.create({
  headerTitleWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
  },
  appTitle: {
    color: '#f0f6fc',
    fontSize: 18,
    fontWeight: '700',
    letterSpacing: 0.5,
  },
  badgeContainer: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#21262d',
    paddingHorizontal: 8,
    paddingVertical: 3,
    borderRadius: 12,
    borderWidth: 1,
    borderColor: '#30363d',
    gap: 6,
  },
  dot: {
    width: 7,
    height: 7,
    borderRadius: 3.5,
  },
  badgeText: {
    color: '#c9d1d9',
    fontSize: 11,
    fontWeight: '500',
  },
  modelPill: {
    backgroundColor: '#30363d',
    paddingHorizontal: 6,
    paddingVertical: 1,
    borderRadius: 6,
    maxWidth: 120,
  },
  modelPillText: {
    color: '#58a6ff',
    fontSize: 10,
    fontWeight: '600',
  },
});
