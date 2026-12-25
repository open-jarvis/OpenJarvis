/**
 * OpenJarvis WhatsApp Baileys Bridge
 *
 * JSON-line protocol on stdio:
 *
 * Input commands (stdin):
 *   {"type":"send","jid":"<jid>","text":"<message>"}
 *   {"type":"disconnect"}
 *   {"type":"download_audio","ref":"<ref>"}   (nur wenn WA_AUDIO_DIR gesetzt ist)
 *
 * Output events (stdout):
 *   {"type":"message","jid":"<jid>","sender":"<sender>","text":"<text>","message_id":"<id>"}
 *   {"type":"audio_offer","ref":"<uuid>","jid":"<jid>","sender":"<sender>","seconds":<n>}
 *   {"type":"audio","ref":"<uuid>","jid":"<jid>","sender":"<sender>","path":"<file>","seconds":<n>}
 *   {"type":"audio_error","ref":"<uuid>","code":"busy|timeout|too_large|failed"}
 *   {"type":"status","status":"connected"|"disconnected"}
 *   {"type":"qr","data":"<qr-string>"}
 *   {"type":"error","message":"<description>"}
 */

import makeWASocket, {
  DisconnectReason,
  downloadContentFromMessage,
  useMultiFileAuthState,
  WASocket,
} from "@whiskeysockets/baileys";
import { randomUUID } from "crypto";
import * as fs from "fs";
import * as path from "path";
import * as readline from "readline";
import * as qrcodeTerminal from "qrcode-terminal";

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function emit(event: Record<string, unknown>): void {
  process.stdout.write(JSON.stringify(event) + "\n");
}


// ---------------------------------------------------------------------------
// Sprachnachrichten (optional, nur wenn WA_AUDIO_DIR gesetzt ist)
//
// Zweistufig: Die Bridge meldet zuerst nur ein Angebot (audio_offer). Heruntergeladen
// wird erst, wenn der Host-Prozess per {"type":"download_audio"} zustimmt (z. B. nach
// einer Absender-Prüfung). Heruntergeladen wird ausschließlich vom Standard-Medienhost
// (mmg.whatsapp.net) mit validiertem directPath; die url aus der (vom Absender kontrollierten)
// Nachricht wird nie verwendet.
// ---------------------------------------------------------------------------

const AUDIO_DIR = process.env.WA_AUDIO_DIR || "";
const AUDIO_MAX_SECONDS = 180;
const AUDIO_MAX_BYTES = 1_500_000;
const DOWNLOAD_TIMEOUT_MS = 30_000;
const MAX_ACTIVE_DOWNLOADS = 2;
const MAX_PENDING = 50;
const PENDING_TTL_MS = 120_000;
const SAFE_DIRECT_PATH = /^\/[A-Za-z0-9\/._\-?=&%]+$/;

interface PendingAudio {
  jid: string;
  sender: string;
  mediaKey: Uint8Array;
  directPath: string;
  seconds: number;
  ts: number;
}

const pendingAudio = new Map<string, PendingAudio>();
let activeDownloads = 0;

function withTimeout<T>(p: Promise<T>, ms: number): Promise<T> {
  let timer: NodeJS.Timeout;
  const t = new Promise<never>((_, reject) => {
    timer = setTimeout(() => reject(new Error("timeout")), ms);
  });
  return Promise.race([p, t]).finally(() => clearTimeout(timer));
}

function toNumber(v: unknown): number {
  if (typeof v === "number") return v;
  const anyV = v as { toNumber?: () => number } | null | undefined;
  return anyV && typeof anyV.toNumber === "function" ? anyV.toNumber() : 0;
}

function offerAudio(msg: any, audio: any): void {
  if (!AUDIO_DIR) return;
  const jid: string = msg.key.remoteJid || "";
  const isDm = jid.endsWith("@s.whatsapp.net") || jid.endsWith("@lid");
  if (!isDm || msg.key.participant) return; // nur Einzelchats
  // Nur echte, direkt aufgenommene Sprachnachrichten.
  if (!audio.ptt || audio.viewOnce || audio.contextInfo?.isForwarded) return;
  const seconds = Number(audio.seconds || 0);
  if (!(seconds > 0 && seconds <= AUDIO_MAX_SECONDS)) return;
  const declared = toNumber(audio.fileLength);
  if (declared > AUDIO_MAX_BYTES) return;
  const directPath: string = audio.directPath || "";
  if (!SAFE_DIRECT_PATH.test(directPath) || directPath.startsWith("//")) return;
  if (!audio.mediaKey) return;

  const now = Date.now();
  for (const [k, v] of pendingAudio) {
    if (now - v.ts > PENDING_TTL_MS) pendingAudio.delete(k);
  }
  while (pendingAudio.size >= MAX_PENDING) {
    pendingAudio.delete(pendingAudio.keys().next().value as string);
  }
  const ref = randomUUID();
  const sender: string = msg.key.participant || jid;
  pendingAudio.set(ref, {
    jid,
    sender,
    mediaKey: audio.mediaKey,
    directPath,
    seconds,
    ts: now,
  });
  emit({ type: "audio_offer", ref, jid, sender, seconds });
}

async function downloadAudio(ref: string): Promise<void> {
  const p = pendingAudio.get(ref);
  pendingAudio.delete(ref);
  if (!AUDIO_DIR || !p || Date.now() - p.ts > PENDING_TTL_MS) return;
  if (activeDownloads >= MAX_ACTIVE_DOWNLOADS) {
    emit({ type: "audio_error", ref, code: "busy" });
    return;
  }
  activeDownloads++;
  let stream: any;
  let killer: NodeJS.Timeout | undefined;
  try {
    stream = await withTimeout(
      downloadContentFromMessage(
        // Absichtlich ohne url und ohne host-Option: Baileys baut daraus immer
        // https://mmg.whatsapp.net<directPath> (Standardhost). Kein Rückfall auf eine
        // absenderkontrollierte Adresse.
        { mediaKey: p.mediaKey, directPath: p.directPath },
        "audio",
      ),
      DOWNLOAD_TIMEOUT_MS,
    );
    killer = setTimeout(() => stream.destroy(new Error("timeout")), DOWNLOAD_TIMEOUT_MS);
    const chunks: Buffer[] = [];
    let total = 0;
    for await (const c of stream) {
      total += (c as Buffer).length;
      if (total > AUDIO_MAX_BYTES) {
        stream.destroy();
        emit({ type: "audio_error", ref, code: "too_large" });
        return;
      }
      chunks.push(c as Buffer);
    }
    fs.mkdirSync(AUDIO_DIR, { recursive: true, mode: 0o700 });
    fs.chmodSync(AUDIO_DIR, 0o700);
    const file = path.join(AUDIO_DIR, `${ref}.ogg`); // ref = randomUUID, nicht vom Absender
    fs.writeFileSync(file, Buffer.concat(chunks), { mode: 0o600, flag: "wx" });
    emit({ type: "audio", ref, jid: p.jid, sender: p.sender, path: file, seconds: p.seconds });
  } catch (err: any) {
    emit({
      type: "audio_error",
      ref,
      code: String(err?.message) === "timeout" ? "timeout" : "failed",
    });
  } finally {
    if (killer) clearTimeout(killer);
    activeDownloads--;
  }
}

function parseArgs(): { authDir: string } {
  const args = process.argv.slice(2);
  let authDir = "./auth";
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--auth-dir" && i + 1 < args.length) {
      authDir = args[i + 1];
      break;
    }
  }
  return { authDir };
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

async function main(): Promise<void> {
  const { authDir } = parseArgs();

  const { state, saveCreds } = await useMultiFileAuthState(authDir);

  let sock: WASocket | null = null;

  function startSocket(): void {
    sock = makeWASocket({
      auth: state,
      printQRInTerminal: false,
    });

    sock.ev.on("creds.update", saveCreds);

    sock.ev.on("connection.update", (update) => {
      const { connection, lastDisconnect, qr } = update;

      if (qr) {
        // Show QR in stderr for local debugging and emit structured event.
        qrcodeTerminal.generate(qr, { small: true }, (code: string) => {
          process.stderr.write(code + "\n");
        });
        emit({ type: "qr", data: qr });
      }

      if (connection === "close") {
        const statusCode =
          (lastDisconnect?.error as any)?.output?.statusCode ??
          DisconnectReason.unknown;

        if (statusCode === DisconnectReason.loggedOut) {
          emit({ type: "status", status: "disconnected" });
          emit({ type: "error", message: "Logged out from WhatsApp" });
        } else {
          // Attempt reconnect for transient failures.
          emit({ type: "status", status: "disconnected" });
          startSocket();
        }
      } else if (connection === "open") {
        emit({ type: "status", status: "connected" });
      }
    });

    sock.ev.on("messages.upsert", (m) => {
      // Nur neue Nachrichten, keine History-Sync-Nachrichten (kein Replay alter Chats).
      if (m.type !== "notify") return;
      for (const msg of m.messages) {
        if (!msg.message || msg.key.fromMe) continue;

        const audio = msg.message.audioMessage;
        if (audio) {
          offerAudio(msg, audio);
          continue;
        }

        const text =
          msg.message.conversation ||
          msg.message.extendedTextMessage?.text ||
          "";
        if (!text) continue;

        emit({
          type: "message",
          jid: msg.key.remoteJid || "",
          sender: msg.key.participant || msg.key.remoteJid || "",
          text,
          message_id: msg.key.id || "",
        });
      }
    });
  }

  startSocket();

  // -----------------------------------------------------------------------
  // Stdin command processing
  // -----------------------------------------------------------------------

  const rl = readline.createInterface({ input: process.stdin });

  rl.on("line", async (line: string) => {
    let cmd: Record<string, unknown>;
    try {
      cmd = JSON.parse(line);
    } catch {
      emit({ type: "error", message: "Invalid JSON on stdin" });
      return;
    }

    if (cmd.type === "send" && sock) {
      try {
        await sock.sendMessage(cmd.jid as string, { text: cmd.text as string });
      } catch (err: any) {
        emit({ type: "error", message: `Send failed: ${err.message}` });
      }
    } else if (cmd.type === "download_audio") {
      void downloadAudio(String(cmd.ref));
    } else if (cmd.type === "disconnect") {
      if (sock) {
        sock.end(undefined);
      }
      emit({ type: "status", status: "disconnected" });
      process.exit(0);
    }
  });

  rl.on("close", () => {
    if (sock) {
      sock.end(undefined);
    }
    process.exit(0);
  });
}

main().catch((err) => {
  emit({ type: "error", message: `Fatal: ${err.message}` });
  process.exit(1);
});
