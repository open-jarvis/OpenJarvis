import 'package:flutter/material.dart';

ThemeData buildTheme() {
  return ThemeData(
    useMaterial3: true,
    colorScheme: ColorScheme.fromSeed(
      seedColor: const Color(0xFF8BE9FD), // Catppuccin cyan
      brightness: Brightness.dark,
    ),
    scaffoldBackgroundColor: const Color(0xFF1E1E2E), // Catppuccin mocha base
    textTheme: const TextTheme(
      bodyMedium: TextStyle(fontSize: 15),
    ),
  );
}
