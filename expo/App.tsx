import React, { useRef, useState } from 'react';
import { Alert, Pressable, SafeAreaView, ScrollView, StyleSheet, Text, TextInput, View } from 'react-native';
import * as SecureStore from 'expo-secure-store';
import * as FileSystem from 'expo-file-system/legacy';
import { createAudioPlayer, type AudioPlayer } from 'expo-audio';
import { encode } from 'base64-arraybuffer';
import { StatusBar } from 'expo-status-bar';

const ELEVENLABS_VOICE_ID = '7b9mYhmnp0y2qSH1FnBL';
const ELEVENLABS_MODEL_ID = 'eleven_multilingual_v2';

type Message = { id: string; role: 'assistant' | 'user'; text: string };

export default function App() {
  const [messages, setMessages] = useState<Message[]>([
    { id: 'welcome', role: 'assistant', text: 'Namaskar! Mi OpenJarvis aahe. Type a message to get started.' }
  ]);
  const [draft, setDraft] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [openAiKey, setOpenAiKey] = useState('');
  const [geminiKey, setGeminiKey] = useState('');
  const [elevenLabsKey, setElevenLabsKey] = useState('');
  const [speaking, setSpeaking] = useState(false);
  const playerRef = useRef<AudioPlayer | null>(null);

  const speakWithJarvisVoice = async (text: string) => {
    const apiKey = await SecureStore.getItemAsync('elevenlabs_api_key');
    if (!apiKey) {
      Alert.alert('ElevenLabs key required', 'Open Settings and save your ElevenLabs API key to test Jarvis voice.');
      return;
    }
    try {
      setSpeaking(true);
      const response = await fetch(
        `https://api.elevenlabs.io/v1/text-to-speech/${ELEVENLABS_VOICE_ID}?output_format=mp3_44100_128`,
        {
          method: 'POST',
          headers: { 'xi-api-key': apiKey, 'Content-Type': 'application/json' },
          body: JSON.stringify({ text, model_id: ELEVENLABS_MODEL_ID })
        }
      );
      if (!response.ok) {
        const detail = await response.text();
        throw new Error(`ElevenLabs error (${response.status}): ${detail.slice(0, 220)}`);
      }
      const audioBuffer = await response.arrayBuffer();
      const base64Audio = encode(audioBuffer);
      const fileUri = `${FileSystem.cacheDirectory}jarvis-voice-${Date.now()}.mp3`;
      await FileSystem.writeAsStringAsync(fileUri, base64Audio, { encoding: FileSystem.EncodingType.Base64 });
      playerRef.current?.remove();
      playerRef.current?.release();
      playerRef.current = createAudioPlayer({ uri: fileUri });
      playerRef.current.play();
    } catch (error) {
      Alert.alert('Voice playback failed', error instanceof Error ? error.message : 'Could not generate speech.');
    } finally {
      setSpeaking(false);
    }
  };

  const sendMessage = () => {
    const text = draft.trim();
    if (!text) return;
    const now = Date.now().toString();
    setMessages((old) => [...old,
      { id: now + 'u', role: 'user', text },
      { id: now + 'a', role: 'assistant', text: 'Message received. AI provider integration is the next development step.' }
    ]);
    setDraft('');
  };

  const saveKeys = async () => {
    try {
      if (openAiKey.trim()) await SecureStore.setItemAsync('openai_api_key', openAiKey.trim());
      if (geminiKey.trim()) await SecureStore.setItemAsync('gemini_api_key', geminiKey.trim());
      if (elevenLabsKey.trim()) await SecureStore.setItemAsync('elevenlabs_api_key', elevenLabsKey.trim());
      setOpenAiKey('');
      setGeminiKey('');
      setElevenLabsKey('');
      setSettingsOpen(false);
      Alert.alert('Saved', 'Provider keys stored securely on this device.');
    } catch {
      Alert.alert('Error', 'Secure storage was unavailable. Try again on your Android device.');
    }
  };

  return (
    <SafeAreaView style={s.safe}>
      <StatusBar style="light" />
      <View style={s.page}>
        <View style={s.header}>
          <View><Text style={s.kicker}>PERSONAL AI ASSISTANT</Text><Text style={s.title}>OpenJarvis</Text></View>
          <Pressable accessibilityRole="button" style={s.outline} onPress={() => setSettingsOpen((v) => !v)}><Text style={s.light}>Settings</Text></Pressable>
        </View>
        {settingsOpen ? (
          <View style={s.panel}>
            <Text style={s.panelTitle}>AI & voice provider keys</Text>
            <Text style={s.muted}>Keys are stored in Android secure storage. Never commit API keys to GitHub.</Text>
            <TextInput style={s.input} placeholder="OpenAI API key" placeholderTextColor="#8290a5" value={openAiKey} onChangeText={setOpenAiKey} secureTextEntry autoCapitalize="none" />
            <TextInput style={s.input} placeholder="Gemini API key" placeholderTextColor="#8290a5" value={geminiKey} onChangeText={setGeminiKey} secureTextEntry autoCapitalize="none" />
            <TextInput style={s.input} placeholder="ElevenLabs API key" placeholderTextColor="#8290a5" value={elevenLabsKey} onChangeText={setElevenLabsKey} secureTextEntry autoCapitalize="none" />
            <Text style={s.muted}>Selected ElevenLabs voice: {ELEVENLABS_VOICE_ID}</Text>
            <View style={s.actions}>
              <Pressable accessibilityRole="button" style={s.outline} onPress={() => speakWithJarvisVoice('Hello! I am Jarvis. Namaskar, mi tumcha AI assistant aahe.')}><Text style={s.light}>{speaking ? 'Generating...' : 'Test Jarvis voice'}</Text></Pressable>
              <Pressable accessibilityRole="button" style={s.send} onPress={saveKeys}><Text style={s.sendText}>Save securely</Text></Pressable>
            </View>
          </View>
        ) : (
          <>
            <View style={s.status}><View style={s.dot}/><View style={{flex:1}}><Text style={s.light}>App scaffold ready</Text><Text style={s.muted}>ElevenLabs voice configured · API key pending</Text></View><Text style={s.tag}>SETUP</Text></View>
            <ScrollView style={s.chat} contentContainerStyle={{gap:12,paddingVertical:8}}>
              {messages.map((m) => <View key={m.id} style={[s.bubble, m.role === 'user' ? s.user : s.assistant]}>
                <Text style={s.role}>{m.role === 'user' ? 'YOU' : 'JARVIS'}</Text><Text style={s.message}>{m.text}</Text>
              </View>)}
            </ScrollView>
            <View style={s.composer}>
              <TextInput style={s.textbox} placeholder="Message Jarvis..." placeholderTextColor="#8290a5" value={draft} onChangeText={setDraft} multiline maxLength={4000} />
              <Pressable accessibilityRole="button" style={s.send} onPress={sendMessage}><Text style={s.sendText}>Send</Text></Pressable>
            </View>
            <Text style={s.foot}>ElevenLabs voice test is wired. AI replies, live speech input, wake word, Qwen offline mode and phone controls are still pending.</Text>
          </>
        )}
      </View>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  safe:{flex:1,backgroundColor:'#080d18'}, page:{flex:1,padding:18,paddingTop:14},
  header:{flexDirection:'row',alignItems:'center',justifyContent:'space-between',marginBottom:20},
  kicker:{color:'#7c8da8',fontSize:10,letterSpacing:2,fontWeight:'700'},title:{color:'#f4f7ff',fontSize:29,fontWeight:'800',marginTop:3},
  outline:{minHeight:44,justifyContent:'center',borderWidth:1,borderColor:'#33435e',borderRadius:12,paddingHorizontal:14},
  light:{color:'#edf4ff',fontWeight:'700'},muted:{color:'#9aaac0',fontSize:12,lineHeight:18},
  status:{flexDirection:'row',alignItems:'center',backgroundColor:'#111c2d',borderColor:'#263852',borderWidth:1,borderRadius:16,padding:14,marginBottom:12},
  dot:{width:9,height:9,borderRadius:5,backgroundColor:'#e5b75d',marginRight:11},tag:{color:'#e5b75d',fontSize:9,fontWeight:'800'},
  chat:{flex:1},bubble:{maxWidth:'90%',padding:14,borderRadius:16},assistant:{alignSelf:'flex-start',backgroundColor:'#142238',borderBottomLeftRadius:5},
  user:{alignSelf:'flex-end',backgroundColor:'#2455a6',borderBottomRightRadius:5},role:{color:'#91b9f5',fontSize:9,fontWeight:'800',letterSpacing:1,marginBottom:6},
  message:{color:'#eef4ff',fontSize:14,lineHeight:21},composer:{flexDirection:'row',alignItems:'flex-end',gap:8,backgroundColor:'#111c2d',borderColor:'#2a3b56',borderWidth:1,borderRadius:16,padding:8,marginTop:12},
  textbox:{flex:1,color:'#f4f7ff',fontSize:14,maxHeight:110,minHeight:42,paddingHorizontal:8,paddingVertical:10},
  send:{minHeight:44,borderRadius:12,backgroundColor:'#3978df',paddingHorizontal:16,alignItems:'center',justifyContent:'center'},sendText:{color:'#fff',fontWeight:'700'},
  foot:{color:'#77869c',fontSize:10,textAlign:'center',marginTop:10,lineHeight:15},panel:{backgroundColor:'#111c2d',borderWidth:1,borderColor:'#2a3b56',borderRadius:18,padding:16,gap:12},
  panelTitle:{color:'#f4f7ff',fontSize:18,fontWeight:'700'},input:{minHeight:48,borderRadius:12,borderWidth:1,borderColor:'#344761',backgroundColor:'#0b1422',color:'#fff',paddingHorizontal:13},
  actions:{flexDirection:'row',justifyContent:'space-between',alignItems:'center',gap:8}
});
