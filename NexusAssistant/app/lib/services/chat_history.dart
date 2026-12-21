import 'package:sqflite/sqflite.dart';
import 'package:path/path.dart';
import '../models/chat_message.dart';

class ChatHistory {
  static final ChatHistory _instance = ChatHistory._internal();
  factory ChatHistory() => _instance;
  ChatHistory._internal();

  Database? _db;

  Future<Database> get database async {
    if (_db != null) return _db!;
    _db = await _initDb();
    return _db!;
  }

  Future<Database> _initDb() async {
    final dbPath = join(await getDatabasesPath(), 'nexus_chats.db');
    return openDatabase(
      dbPath,
      version: 1,
      onCreate: (db, version) async {
        await db.execute('''
          CREATE TABLE chats (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL DEFAULT 'New Chat',
            model TEXT NOT NULL DEFAULT 'qwen3.5:9b',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
          )
        ''');
        await db.execute('''
          CREATE TABLE messages (
            id TEXT PRIMARY KEY,
            chat_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            timestamp TEXT NOT NULL,
            images TEXT,
            FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
          )
        ''');
        await db.execute('CREATE INDEX idx_messages_chat ON messages(chat_id)');
      },
    );
  }

  Future<void> saveChat(String chatId, String model, {String? title}) async {
    final db = await database;
    final now = DateTime.now().toIso8601String();
    await db.insert('chats', {
      'id': chatId,
      'title': title ?? 'New Chat',
      'model': model,
      'created_at': now,
      'updated_at': now,
    }, conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<void> updateChatTitle(String chatId, String title) async {
    final db = await database;
    await db.update('chats', {'title': title}, where: 'id = ?', whereArgs: [chatId]);
  }

  Future<void> clearAll() async {
    final db = await database;
    await db.delete('messages');
    await db.delete('chats');
  }

  Future<void> saveMessage(String chatId, ChatMessage message) async {
    final db = await database;
    final json = message.toJson();
    await db.insert('messages', json,
        conflictAlgorithm: ConflictAlgorithm.replace);
  }

  Future<List<ChatMessage>> loadMessages(String chatId) async {
    final db = await database;
    final rows = await db.query('messages',
        where: 'chat_id = ?',
        whereArgs: [chatId],
        orderBy: 'timestamp ASC');
    return rows.map((row) => ChatMessage.fromJson(row)).toList();
  }

  Future<List<Map<String, dynamic>>> listChats() async {
    final db = await database;
    return db.query('chats', orderBy: 'updated_at DESC');
  }

  Future<void> deleteChat(String chatId) async {
    final db = await database;
    await db.delete('chats', where: 'id = ?', whereArgs: [chatId]);
  }

  Future<void> close() async {
    if (_db != null) {
      await _db!.close();
      _db = null;
    }
  }
}