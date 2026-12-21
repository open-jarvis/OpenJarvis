import 'package:flutter/foundation.dart';
import 'package:shared_preferences/shared_preferences.dart';
import 'chat_history.dart';

class SettingsService extends ChangeNotifier {
  static const _jwtKey = 'honcho_jwt';
  static const _ollamaUrlKey = 'ollama_url';
  static const _defaultOllamaUrl = 'http://100.73.71.29:11434';

  Future<String?> get honchoJwt async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString(_jwtKey);
  }

  Future<void> setHonchoJwt(String? jwt) async {
    final prefs = await SharedPreferences.getInstance();
    if (jwt == null || jwt.trim().isEmpty) {
      await prefs.remove(_jwtKey);
    } else {
      await prefs.setString(_jwtKey, jwt.trim());
    }
    notifyListeners();
  }

  Future<String> get ollamaUrl async {
    final prefs = await SharedPreferences.getInstance();
    return prefs.getString(_ollamaUrlKey) ?? _defaultOllamaUrl;
  }

  Future<void> setOllamaUrl(String url) async {
    final prefs = await SharedPreferences.getInstance();
    if (url.trim().isEmpty) {
      await prefs.remove(_ollamaUrlKey);
    } else {
      await prefs.setString(_ollamaUrlKey, url.trim());
    }
    notifyListeners();
  }

  Future<void> clearAllHistory() async {
    final history = ChatHistory();
    await history.clearAll();
    notifyListeners();
  }
}
