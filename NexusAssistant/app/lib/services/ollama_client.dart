import 'dart:async';
import 'dart:convert';
import 'package:http/http.dart' as http;

class OllamaClient {
  String baseUrl;

  OllamaClient(this.baseUrl);

  Future<List<String>> listModels() async {
    final response = await http.get(Uri.parse('$baseUrl/api/tags'));
    if (response.statusCode != 200) {
      throw Exception('Failed to list models: ${response.body}');
    }
    final data = jsonDecode(response.body);
    return (data['models'] as List)
        .map((m) => m['name'] as String)
        .toList();
  }

  Future<String> complete(String model, List<Map<String, dynamic>> messages) async {
    final body = {
      'model': model,
      'messages': messages,
      'stream': false,
    };

    final response = await http.post(
      Uri.parse('$baseUrl/api/chat'),
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );

    if (response.statusCode != 200) {
      throw Exception('API error: ${response.body}');
    }

    final data = jsonDecode(response.body);
    return data['message']['content'] ?? '';
  }

  Stream<String> streamChat(String model, List<Map<String, dynamic>> messages) async* {
    final body = {
      'model': model,
      'messages': messages,
      'stream': true,
    };

    final response = await http.post(
      Uri.parse('$baseUrl/api/chat'),
      headers: {'Content-Type': 'application/json'},
      body: jsonEncode(body),
    );

    if (response.statusCode != 200) {
      throw Exception('API error (${response.statusCode}): ${response.body}');
    }

    // For streaming, use the streamed response
    final lines = response.body.split('\n');
    for (final line in lines) {
      if (line.trim().isEmpty) continue;
      try {
        final data = jsonDecode(line);
        if (data['message'] != null) {
          final content = data['message']['content'];
          if (content != null) {
            yield content;
          }
        }
        if (data['done'] == true) {
          break;
        }
      } catch (e) {
        // Skip malformed lines
      }
    }
  }
}
