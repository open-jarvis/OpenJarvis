import 'package:flutter/foundation.dart';
import '../models/chat_message.dart';
import 'ollama_client.dart';
import 'chat_history.dart';
import 'settings_service.dart';

class ChatSession extends ChangeNotifier {
  final ChatHistory _history = ChatHistory();
  final String chatId;

  List<ChatMessage> _messages = [];
  String? _model;
  bool _isLoading = false;

  ChatSession({String? chatId})
      : chatId = chatId ?? 'chat_${DateTime.now().millisecondsSinceEpoch}';

  List<ChatMessage> get messages => List.unmodifiable(_messages);
  String? get model => _model;
  bool get isLoading => _isLoading;
  String get id => chatId;

  set model(String? m) {
    _model = m;
    notifyListeners();
  }

  Future<void> load() async {
    try {
      _messages = await _history.loadMessages(chatId);
      notifyListeners();
    } catch (e) {
      debugPrint('Error loading chat: $e');
    }
  }

  Future<void> save() async {
    try {
      if (_messages.isEmpty) return;
      await _history.saveChat(chatId, _model ?? 'qwen3.5:9b',
          title: _generateTitle());
      for (var msg in _messages) {
        await _history.saveMessage(chatId, msg);
      }
    } catch (e) {
      debugPrint('Error saving chat: $e');
    }
  }

  String _generateTitle() {
    for (var msg in _messages) {
      if (msg.role == MessageRole.user) {
        final content = msg.content.length > 30
            ? '${msg.content.substring(0, 30)}...'
            : msg.content;
        return content;
      }
    }
    return 'New Chat';
  }

  Future<void> send(String text, OllamaClient client) async {
    // Refresh client URL from settings in case it changed
    try {
      final settings = SettingsService();
      final url = await settings.ollamaUrl;
      client.baseUrl = url;
    } catch (e) {
      debugPrint('Error refreshing Ollama URL: $e');
    }
    final userMsg = ChatMessage(
      id: DateTime.now().millisecondsSinceEpoch.toString(),
      role: MessageRole.user,
      content: text,
    );
    _messages.add(userMsg);
    notifyListeners();

    try {
      await _history.saveMessage(chatId, userMsg);
    } catch (e) {
      debugPrint('Error saving user message: $e');
    }

    _isLoading = true;
    notifyListeners();

    final assistantMsg = ChatMessage(
      id: DateTime.now().millisecondsSinceEpoch.toString(),
      role: MessageRole.assistant,
      content: '',
      isStreaming: true,
    );
    _messages.add(assistantMsg);
    notifyListeners();

    try {
      final ollamaMessages = _messages
          .where((m) => m.content.isNotEmpty)
          .map((m) => m.toOllamaFormat())
          .toList();

      await for (final chunk in client.streamChat(
          _model ?? 'qwen3.5:9b', ollamaMessages)) {
        final last = _messages.last;
        _messages[_messages.length - 1] = ChatMessage(
          id: last.id,
          role: last.role,
          content: last.content + chunk,
          isStreaming: true,
          timestamp: last.timestamp,
        );
        notifyListeners();
      }

      final last = _messages.last;
      _messages[_messages.length - 1] = ChatMessage(
        id: last.id,
        role: last.role,
        content: last.content,
        isStreaming: false,
        timestamp: last.timestamp,
      );
      notifyListeners();

      try {
        await _history.saveMessage(chatId, _messages.last);
      } catch (e) {
        debugPrint('Error saving assistant message: $e');
      }
    } catch (e) {
      final last = _messages.last;
      _messages[_messages.length - 1] = ChatMessage(
        id: last.id,
        role: last.role,
        content: 'Error: $e',
        isStreaming: false,
        timestamp: last.timestamp,
      );
      notifyListeners();
    }

    _isLoading = false;
    notifyListeners();
  }

  Future<void> clear() async {
    await save();
    _messages.clear();
    notifyListeners();
  }

  @override
  void dispose() {
    save();
    super.dispose();
  }
}