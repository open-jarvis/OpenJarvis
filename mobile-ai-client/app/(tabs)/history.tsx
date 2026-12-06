import React, { useMemo, useState } from 'react';
import {
  Alert,
  FlatList,
  Modal,
  Pressable,
  StyleSheet,
  Text,
  TextInput,
  TouchableOpacity,
  View,
} from 'react-native';
import { Ionicons } from '@expo/vector-icons';
import { useRouter } from 'expo-router';
import { useApp } from '../../src/context/AppContext';
import { Conversation } from '../../src/types';

export default function HistoryScreen() {
  const router = useRouter();
  const {
    conversations,
    currentConversationId,
    selectConversation,
    createNewConversation,
    renameConversation,
    deleteConversation,
    clearAll,
  } = useApp();

  const [searchQuery, setSearchQuery] = useState('');
  const [renamingItem, setRenamingItem] = useState<Conversation | null>(null);
  const [renameText, setRenameText] = useState('');

  const filteredConversations = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return conversations;
    return conversations.filter(
      (c) =>
        (c.title || '').toLowerCase().includes(q) ||
        (c.preview || '').toLowerCase().includes(q)
    );
  }, [conversations, searchQuery]);

  const handleSelect = (id: string) => {
    selectConversation(id);
    router.push('/(tabs)');
  };

  const handleNewChat = async () => {
    await createNewConversation();
    router.push('/(tabs)');
  };

  const openRenameModal = (item: Conversation) => {
    setRenamingItem(item);
    setRenameText(item.title || '');
  };

  const submitRename = async () => {
    if (renamingItem && renameText.trim()) {
      await renameConversation(renamingItem.id, renameText.trim());
    }
    setRenamingItem(null);
    setRenameText('');
  };

  const handleDelete = (id: string, title: string) => {
    Alert.alert('Delete Chat', `Are you sure you want to delete "${title}"?`, [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Delete',
        style: 'destructive',
        onPress: () => deleteConversation(id),
      },
    ]);
  };

  const handleClearAll = () => {
    Alert.alert('Clear History', 'Are you sure you want to delete all chat history?', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Clear All',
        style: 'destructive',
        onPress: () => clearAll(),
      },
    ]);
  };

  const formatDate = (ts: number) => {
    const d = new Date(ts);
    return d.toLocaleDateString(undefined, {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    });
  };

  const renderItem = ({ item }: { item: Conversation }) => {
    const isActive = item.id === currentConversationId;

    return (
      <TouchableOpacity
        style={[styles.convCard, isActive && styles.activeConvCard]}
        onPress={() => handleSelect(item.id)}
      >
        <View style={styles.cardHeader}>
          <View style={styles.titleWrap}>
            {isActive && <View style={styles.activeDot} />}
            <Text style={[styles.convTitle, isActive && styles.activeTitle]} numberOfLines={1}>
              {item.title || 'Untitled Chat'}
            </Text>
          </View>
          <View style={styles.cardActions}>
            <TouchableOpacity
              style={styles.iconActionBtn}
              onPress={() => openRenameModal(item)}
              hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
            >
              <Ionicons name="pencil-outline" size={15} color="#8b949e" />
            </TouchableOpacity>
            <TouchableOpacity
              style={styles.iconActionBtn}
              onPress={() => handleDelete(item.id, item.title)}
              hitSlop={{ top: 10, bottom: 10, left: 10, right: 10 }}
            >
              <Ionicons name="trash-outline" size={16} color="#8b949e" />
            </TouchableOpacity>
          </View>
        </View>

        {item.preview ? (
          <Text style={styles.convPreview} numberOfLines={2}>
            {item.preview}
          </Text>
        ) : null}

        <View style={styles.cardFooter}>
          <Text style={styles.convDate}>{formatDate(item.updatedAt)}</Text>
          <View style={styles.modelTag}>
            <Text style={styles.modelTagText}>{item.modelUsed}</Text>
          </View>
        </View>
      </TouchableOpacity>
    );
  };

  return (
    <View style={styles.container}>
      <View style={styles.topActions}>
        <TouchableOpacity style={styles.newChatButton} onPress={handleNewChat}>
          <Ionicons name="add" size={18} color="#fff" />
          <Text style={styles.newChatButtonText}>New Conversation</Text>
        </TouchableOpacity>

        {conversations.length > 0 && (
          <TouchableOpacity style={styles.clearAllBtn} onPress={handleClearAll}>
            <Text style={styles.clearAllText}>Clear All</Text>
          </TouchableOpacity>
        )}
      </View>

      {conversations.length > 0 && (
        <View style={styles.searchWrap}>
          <Ionicons name="search" size={16} color="#8b949e" />
          <TextInput
            style={styles.searchInput}
            placeholder="Search conversations..."
            placeholderTextColor="#8b949e"
            value={searchQuery}
            onChangeText={setSearchQuery}
            autoCapitalize="none"
          />
          {searchQuery.length > 0 && (
            <TouchableOpacity onPress={() => setSearchQuery('')}>
              <Ionicons name="close-circle" size={16} color="#8b949e" />
            </TouchableOpacity>
          )}
        </View>
      )}

      {filteredConversations.length === 0 ? (
        <View style={styles.emptyWrap}>
          <Ionicons name="chatbubbles-outline" size={40} color="#30363d" />
          <Text style={styles.emptyTitle}>
            {searchQuery ? 'No matching chats' : 'No past conversations'}
          </Text>
          <Text style={styles.emptySubtitle}>
            {searchQuery
              ? 'Try a different search term.'
              : 'Start a new chat to build your history.'}
          </Text>
        </View>
      ) : (
        <FlatList
          data={filteredConversations}
          keyExtractor={(item) => item.id}
          renderItem={renderItem}
          contentContainerStyle={styles.listContent}
        />
      )}

      {/* Rename Modal */}
      <Modal
        visible={renamingItem !== null}
        transparent
        animationType="fade"
        onRequestClose={() => setRenamingItem(null)}
      >
        <Pressable
          style={styles.modalBackdrop}
          onPress={() => setRenamingItem(null)}
        >
          <Pressable style={styles.modalBox} onPress={() => {}}>
            <Text style={styles.modalTitle}>Rename Conversation</Text>
            <TextInput
              style={styles.modalInput}
              value={renameText}
              onChangeText={setRenameText}
              placeholder="Conversation title"
              placeholderTextColor="#8b949e"
              autoFocus
            />
            <View style={styles.modalActions}>
              <TouchableOpacity
                style={styles.modalCancelBtn}
                onPress={() => setRenamingItem(null)}
              >
                <Text style={styles.modalCancelText}>Cancel</Text>
              </TouchableOpacity>
              <TouchableOpacity style={styles.modalSaveBtn} onPress={submitRename}>
                <Text style={styles.modalSaveText}>Save</Text>
              </TouchableOpacity>
            </View>
          </Pressable>
        </Pressable>
      </Modal>
    </View>
  );
}

const styles = StyleSheet.create({
  container: {
    flex: 1,
    backgroundColor: '#0d1117',
  },
  topActions: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    paddingHorizontal: 16,
    paddingVertical: 12,
    borderBottomWidth: 1,
    borderBottomColor: '#21262d',
    backgroundColor: '#161b22',
  },
  newChatButton: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#1f6feb',
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 8,
    gap: 6,
  },
  newChatButtonText: {
    color: '#ffffff',
    fontSize: 13,
    fontWeight: '600',
  },
  clearAllBtn: {
    paddingHorizontal: 10,
    paddingVertical: 6,
  },
  clearAllText: {
    color: '#f85149',
    fontSize: 12,
    fontWeight: '600',
  },
  searchWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    backgroundColor: '#161b22',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 10,
    marginHorizontal: 16,
    marginTop: 12,
    paddingHorizontal: 12,
    paddingVertical: 8,
    gap: 8,
  },
  searchInput: {
    flex: 1,
    color: '#f0f6fc',
    fontSize: 14,
  },
  listContent: {
    padding: 16,
    gap: 12,
  },
  convCard: {
    backgroundColor: '#161b22',
    borderWidth: 1,
    borderColor: '#30363d',
    borderRadius: 12,
    padding: 14,
  },
  activeConvCard: {
    borderColor: '#38bdf8',
    backgroundColor: '#1c2333',
  },
  cardHeader: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 6,
  },
  titleWrap: {
    flexDirection: 'row',
    alignItems: 'center',
    flex: 1,
    marginRight: 8,
  },
  activeDot: {
    width: 6,
    height: 6,
    borderRadius: 3,
    backgroundColor: '#38bdf8',
    marginRight: 6,
  },
  convTitle: {
    color: '#e6edf3',
    fontSize: 15,
    fontWeight: '600',
    flex: 1,
  },
  activeTitle: {
    color: '#38bdf8',
  },
  cardActions: {
    flexDirection: 'row',
    alignItems: 'center',
    gap: 12,
  },
  iconActionBtn: {
    padding: 4,
  },
  convPreview: {
    color: '#8b949e',
    fontSize: 13,
    lineHeight: 18,
    marginBottom: 10,
  },
  cardFooter: {
    flexDirection: 'row',
    justifyContent: 'space-between',
    alignItems: 'center',
  },
  convDate: {
    color: '#6e7681',
    fontSize: 11,
  },
  modelTag: {
    backgroundColor: '#21262d',
    paddingHorizontal: 6,
    paddingVertical: 2,
    borderRadius: 4,
  },
  modelTagText: {
    color: '#58a6ff',
    fontSize: 11,
    fontWeight: '500',
  },
  emptyWrap: {
    flex: 1,
    justifyContent: 'center',
    alignItems: 'center',
    padding: 24,
  },
  emptyTitle: {
    color: '#f0f6fc',
    fontSize: 16,
    fontWeight: '600',
    marginTop: 12,
  },
  emptySubtitle: {
    color: '#8b949e',
    fontSize: 13,
    marginTop: 4,
  },
  modalBackdrop: {
    flex: 1,
    backgroundColor: 'rgba(0,0,0,0.65)',
    justifyContent: 'center',
    padding: 24,
  },
  modalBox: {
    backgroundColor: '#161b22',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 14,
    padding: 18,
  },
  modalTitle: {
    color: '#f0f6fc',
    fontSize: 16,
    fontWeight: '700',
    marginBottom: 12,
  },
  modalInput: {
    backgroundColor: '#0d1117',
    borderColor: '#30363d',
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 10,
    color: '#f0f6fc',
    fontSize: 14,
    marginBottom: 14,
  },
  modalActions: {
    flexDirection: 'row',
    justifyContent: 'flex-end',
    gap: 10,
  },
  modalCancelBtn: {
    paddingHorizontal: 14,
    paddingVertical: 8,
    borderRadius: 8,
    backgroundColor: '#21262d',
  },
  modalCancelText: {
    color: '#c9d1d9',
    fontSize: 13,
    fontWeight: '600',
  },
  modalSaveBtn: {
    paddingHorizontal: 16,
    paddingVertical: 8,
    borderRadius: 8,
    backgroundColor: '#1f6feb',
  },
  modalSaveText: {
    color: '#ffffff',
    fontSize: 13,
    fontWeight: '600',
  },
});
