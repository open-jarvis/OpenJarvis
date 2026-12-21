import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import 'services/ollama_client.dart';
import 'services/chat_session.dart';
import 'services/settings_service.dart';
import 'screens/chat_list_screen.dart';
import 'theme/theme.dart';

void main() {
  runApp(
    MultiProvider(
      providers: [
        Provider(create: (_) => OllamaClient('http://100.73.71.29:11434')),
        ChangeNotifierProvider(create: (_) => SettingsService()),
      ],
      child: const NexusApp(),
    ),
  );
}

class NexusApp extends StatelessWidget {
  const NexusApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'Nexus',
      theme: buildTheme(),
      home: const ChatListScreen(),
    );
  }
}
