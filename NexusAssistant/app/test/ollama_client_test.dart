import 'package:flutter_test/flutter_test.dart';
import '../lib/services/ollama_client.dart';

void main() {
  test('OllamaClient can be created with valid URL', () {
    final client = OllamaClient('http://localhost:11434');
    expect(client.baseUrl, 'http://localhost:11434');
  });

  test('OllamaClient baseUrl is stored correctly', () {
    final client = OllamaClient('http://test.local:9000');
    expect(client.baseUrl, 'http://test.local:9000');
  });
}
