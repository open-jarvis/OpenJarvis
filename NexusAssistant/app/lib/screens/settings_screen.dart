import 'package:flutter/material.dart';
import 'package:provider/provider.dart';
import '../services/settings_service.dart';

class SettingsScreen extends StatefulWidget {
  const SettingsScreen({super.key});

  @override
  State<SettingsScreen> createState() => _SettingsScreenState();
}

class _SettingsScreenState extends State<SettingsScreen> {
  final _jwtController = TextEditingController();
  final _ollamaUrlController = TextEditingController();
  bool _isSaving = false;

  @override
  void initState() {
    super.initState();
    _loadSettings();
  }

  Future<void> _loadSettings() async {
    final settings = context.read<SettingsService>();
    final jwt = await settings.honchoJwt;
    final ollamaUrl = await settings.ollamaUrl;
    if (mounted) {
      _jwtController.text = jwt ?? '';
      _ollamaUrlController.text = ollamaUrl;
    }
  }

  Future<void> _saveSettings() async {
    setState(() => _isSaving = true);
    final settings = context.read<SettingsService>();
    await settings.setHonchoJwt(_jwtController.text.trim());
    await settings.setOllamaUrl(_ollamaUrlController.text.trim());
    setState(() => _isSaving = false);
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Settings saved')),
    );
  }

  Future<void> _clearHistory() async {
    final settings = context.read<SettingsService>();
    await settings.clearAllHistory();
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Chat history cleared')),
    );
  }

  @override
  void dispose() {
    _jwtController.dispose();
    _ollamaUrlController.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(title: const Text('Settings')),
      body: SingleChildScrollView(
        padding: const EdgeInsets.all(16),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text('Honcho Sync', style: Theme.of(context).textTheme.titleLarge),
            const SizedBox(height: 8),
            const Text(
              'Enable cross-device chat history with Honcho. Requires a workspace admin JWT.',
            ),
            const SizedBox(height: 16),
            TextField(
              controller: _jwtController,
              decoration: InputDecoration(
                labelText: 'JWT Token',
                border: const OutlineInputBorder(),
                hintText: 'eyJhbGciOiJIUzI1NiIs...',
              ),
              maxLines: 2,
            ),
            const SizedBox(height: 24),
            Text('Ollama Server', style: Theme.of(context).textTheme.titleLarge),
            const SizedBox(height: 8),
            TextField(
              controller: _ollamaUrlController,
              decoration: const InputDecoration(
                labelText: 'Server URL',
                border: OutlineInputBorder(),
                hintText: 'http://100.73.71.29:11434',
              ),
            ),
            const SizedBox(height: 12),
            ElevatedButton(
              onPressed: _isSaving ? null : _saveSettings,
              child: _isSaving
                  ? const CircularProgressIndicator()
                  : const Text('Save Settings'),
            ),
            const SizedBox(height: 32),
            Text('Data', style: Theme.of(context).textTheme.titleLarge),
            const SizedBox(height: 16),
            ElevatedButton.icon(
              icon: const Icon(Icons.delete),
              label: const Text('Clear Chat History'),
              onPressed: _clearHistory,
            ),
          ],
        ),
      ),
    );
  }
}
