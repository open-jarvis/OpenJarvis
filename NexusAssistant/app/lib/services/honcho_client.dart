import 'dart:convert';
import 'package:http/http.dart' as http;
import '../models/chat_message.dart';

class HonchoClient {
  final String baseUrl;
  final String workspaceId;
  String? jwt;

  HonchoClient({
    this.baseUrl = 'http://100.73.71.29:8000',
    this.workspaceId = 'hermes',
    this.jwt,
  });

  Map<String, String> _headers() {
    final headers = {
      'Content-Type': 'application/json',
    };
    if (jwt != null) {
      headers['Authorization'] = 'Bearer $jwt';
    }
    return headers;
  }

  Future<Map<String, dynamic>> createSession(String name) async {
    final url = '$baseUrl/v3/workspaces/$workspaceId/sessions';
    final body = jsonEncode({'name': name});
    final response = await http.post(
      Uri.parse(url),
      headers: _headers(),
      body: body,
    );
    if (response.statusCode != 200 && response.statusCode != 201) {
      throw Exception('Failed to create session: ${response.body}');
    }
    return jsonDecode(response.body);
  }

  Future<List<Map<String, dynamic>>> listSessions() async {
    final url = '$baseUrl/v3/workspaces/$workspaceId/sessions/list';
    final response = await http.post(
      Uri.parse(url),
      headers: _headers(),
      body: jsonEncode({}),
    );
    if (response.statusCode != 200) {
      throw Exception('Failed to list sessions: ${response.body}');
    }
    final body = jsonDecode(response.body);
    return List<Map<String, dynamic>>.from(body['items'] ?? []);
  }

  Future<Map<String, dynamic>> sendMessage(
    String sessionId,
    String content, {
    String sender = 'user',
  }) async {
    final url = '$baseUrl/v3/workspaces/$workspaceId/sessions/$sessionId/messages';
    final body = jsonEncode({
      'sender': sender,
      'content': content,
    });
    final response = await http.post(
      Uri.parse(url),
      headers: _headers(),
      body: body,
    );
    if (response.statusCode != 200 && response.statusCode != 201) {
      throw Exception('Failed to send message: ${response.body}');
    }
    return jsonDecode(response.body);
  }

  Future<List<ChatMessage>> listMessages(String sessionId) async {
    final url =
        '$baseUrl/v3/workspaces/$workspaceId/sessions/$sessionId/messages/list';
    final response = await http.post(
      Uri.parse(url),
      headers: _headers(),
      body: jsonEncode({}),
    );
    if (response.statusCode != 200) {
      throw Exception('Failed to list messages: ${response.body}');
    }
    final body = jsonDecode(response.body);
    final items = List<Map<String, dynamic>>.from(body['items'] ?? []);
    return items.map((m) {
      return ChatMessage.fromJson({
        'id': m['id'],
        'role': m['sender'] == 'user' ? 'user' : 'assistant',
        'content': m['content'],
        'timestamp': m['created_at'],
      });
    }).toList();
  }
}
