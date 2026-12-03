// Sunny WhatsApp bridge.
//
// Links to a WhatsApp account as a "linked device" (the same mechanism as WhatsApp Web) and
// forwards new messages from ONE chosen family group to the Sunny backend, which has the robot
// read them out. It sends only when the elder asks Sunny to (POST /send), and only to that same group.
//
// Local-only HTTP API on 127.0.0.1:8787, used by the backend (never exposed to the network):
//   GET  /status   -> { state, qr, me, group, includeOwn }
//   GET  /groups   -> [{ id, name, size }]
//   POST /group    { id, name } | { id: null }
//   POST /options  { includeOwn }
//   POST /send     { text } | { audio_b64 }   (OGG/Opus voice note)
//   POST /logout
//
// Note: this uses an unofficial library (Baileys). It is against WhatsApp's terms of service.

import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import makeWASocket, {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestBaileysVersion,
  useMultiFileAuthState,
} from "baileys";
import pino from "pino";
import QRCode from "qrcode";

const DIR = path.dirname(fileURLToPath(import.meta.url));
const AUTH_DIR = path.join(DIR, "auth");
const CONFIG_PATH = path.join(DIR, "config.json");
const PORT = Number(process.env.WHATSAPP_BRIDGE_PORT || 8787);
const BACKEND = process.env.SUNNY_BACKEND_URL || "http://127.0.0.1:8000";
const MAX_MEDIA_BYTES = 8 * 1024 * 1024;

const logger = pino({ level: "silent" });
const log = (...a) => console.log(new Date().toLocaleTimeString(), ...a);
console.info = () => {};
console.warn = () => {};
const sentIds = new Set(); // messages Sunny sent itself: never read these back out

let config = { group: null, includeOwn: false };
try {
  config = { ...config, ...JSON.parse(fs.readFileSync(CONFIG_PATH, "utf8")) };
} catch {
  // first run
}
const saveConfig = () => fs.writeFileSync(CONFIG_PATH, JSON.stringify(config, null, 2));

let sock = null;
let state = "starting"; // starting | qr | connected | disconnected
let qrDataUrl = null;
let me = null;
const startedAt = Math.floor(Date.now() / 1000);

async function connect() {
  const { state: auth, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
  let version;
  try {
    ({ version } = await fetchLatestBaileysVersion());
  } catch {
    version = undefined; // offline: let Baileys use its built-in version
  }
  sock = makeWASocket({
    auth,
    version,
    logger,
    browser: ["Sunny companion", "Chrome", "1.0"],
    syncFullHistory: false,
    markOnlineOnConnect: false,
  });
  sock.ev.on("creds.update", saveCreds);

  sock.ev.on("connection.update", async (u) => {
    if (u.qr) {
      qrDataUrl = await QRCode.toDataURL(u.qr, { margin: 1, width: 320 });
      state = "qr";
      log("Scan the QR code in the dashboard (Family messages tab) to link WhatsApp.");
    }
    if (u.connection === "open") {
      state = "connected";
      qrDataUrl = null;
      me = { id: sock.user?.id ?? "", name: sock.user?.name ?? "" };
      log(`WhatsApp linked as ${me.name || me.id}.`, config.group ? `Watching "${config.group.name}".` : "No group chosen yet.");
    }
    if (u.connection === "close") {
      const code = u.lastDisconnect?.error?.output?.statusCode;
      me = null;
      if (code === DisconnectReason.loggedOut) {
        log("Logged out of WhatsApp: clearing the link. A new QR code will appear.");
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
      } else {
        log(`WhatsApp connection closed (${code ?? "unknown"}), reconnecting...`);
      }
      state = "disconnected";
      setTimeout(() => connect().catch((e) => log("Reconnect failed:", e.message)), 3000);
    }
  });

  sock.ev.on("messages.upsert", async ({ messages, type }) => {
    log("WhatsApp event:", type, messages.length, "msg(s),", messages.filter((x) => (x.key?.remoteJid || "").endsWith("@g.us")).length, "from groups");
    for (const msg of messages) {
      if (config.group && msg.key?.remoteJid === config.group.id)
        log("Group event:", type, "fromMe=" + !!msg.key.fromMe, "keys=" + Object.keys(msg.message || {}).join(",") || "(no content)", "stub=" + (msg.messageStubType || ""));
      if (type !== "notify") continue; // skip history sync
      try {
        await handleMessage(msg);
      } catch (e) {
        log("Could not forward a message:", e.message);
      }
    }
  });
}

function unwrap(message) {
  // ephemeral / view-once wrappers hold the real message inside
  let m = message;
  for (let i = 0; i < 4 && m; i++) {
    const inner =
      m.ephemeralMessage?.message || m.viewOnceMessage?.message || m.viewOnceMessageV2?.message || m.documentWithCaptionMessage?.message;
    if (!inner) break;
    m = inner;
  }
  return m;
}

async function handleMessage(msg) {
  const jid = msg.key?.remoteJid;
  if (!config.group || jid !== config.group.id) return;
  if (msg.key.fromMe && (!config.includeOwn || sentIds.has(msg.key.id))) return;
  if (Number(msg.messageTimestamp || 0) < startedAt - 60) return; // old backlog
  const m = unwrap(msg.message);
  // senderKeyDistributionMessage rides along with a real message (the first one a sender posts after
  // a new link), so it is not a reason to skip: only skip when there is nothing else to read.
  if (!m || m.protocolMessage || m.reactionMessage || m.pollUpdateMessage) return;

  const sender = msg.key.fromMe ? me?.name || "You" : msg.pushName || "Someone";
  const body = { group: config.group.name, sender, kind: "text", text: "", ts: Number(msg.messageTimestamp || 0) };

  const text = m.conversation || m.extendedTextMessage?.text;
  if (text) {
    body.text = text;
  } else if (m.audioMessage) {
    body.kind = "audio";
    await attachMedia(body, msg, m.audioMessage);
  } else if (m.imageMessage) {
    body.kind = "image";
    body.text = m.imageMessage.caption || "";
    await attachMedia(body, msg, m.imageMessage);
  } else if (m.videoMessage) {
    body.kind = "video";
    body.text = m.videoMessage.caption || "";
  } else if (m.stickerMessage) {
    return; // nothing useful to read out
  } else if (m.documentMessage) {
    body.kind = "other";
    body.text = `sent a document${m.documentMessage.fileName ? ` called ${m.documentMessage.fileName}` : ""}`;
  } else if (m.locationMessage || m.liveLocationMessage) {
    body.kind = "other";
    body.text = "shared a location";
  } else if (m.contactMessage || m.contactsArrayMessage) {
    body.kind = "other";
    body.text = "shared a contact";
  } else {
    return;
  }

  const res = await fetch(`${BACKEND}/api/whatsapp/incoming`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  log(`${sender} (${body.kind}) -> Sunny: ${res.ok ? "ok" : `backend said ${res.status}`}`);
}

async function attachMedia(body, msg, media) {
  if (Number(media.fileLength || 0) > MAX_MEDIA_BYTES) return;
  const buf = await downloadMediaMessage(msg, "buffer", {}, { logger, reuploadRequest: sock.updateMediaMessage });
  if (buf.length > MAX_MEDIA_BYTES) return;
  body.media_b64 = buf.toString("base64");
  body.mimetype = media.mimetype || "";
}

// ------------------------------------------------------------------ local HTTP API
function send(res, code, obj) {
  res.writeHead(code, { "Content-Type": "application/json" });
  res.end(JSON.stringify(obj));
}

function readJson(req) {
  return new Promise((resolve, reject) => {
    let data = "";
    req.on("data", (c) => {
      data += c;
      if (data.length > 16 * 1024 * 1024) reject(new Error("body too large"));
    });
    req.on("end", () => {
      try {
        resolve(data ? JSON.parse(data) : {});
      } catch (e) {
        reject(e);
      }
    });
  });
}

const server = http.createServer(async (req, res) => {
  try {
    const route = `${req.method} ${req.url.split("?")[0]}`;
    if (route === "GET /status") {
      return send(res, 200, { state, qr: state === "qr" ? qrDataUrl : null, me, group: config.group, includeOwn: config.includeOwn });
    }
    if (route === "GET /groups") {
      if (state !== "connected") return send(res, 409, { detail: "WhatsApp is not linked yet" });
      const all = await sock.groupFetchAllParticipating();
      const groups = Object.values(all)
        .map((g) => ({ id: g.id, name: g.subject || "(no name)", size: g.participants?.length ?? 0 }))
        .sort((a, b) => a.name.localeCompare(b.name));
      return send(res, 200, groups);
    }
    if (route === "POST /group") {
      const b = await readJson(req);
      config.group = b.id ? { id: String(b.id), name: String(b.name || "Family group") } : null;
      saveConfig();
      log(config.group ? `Now watching "${config.group.name}".` : "Stopped watching any group.");
      return send(res, 200, { ok: true, group: config.group });
    }
    if (route === "POST /options") {
      const b = await readJson(req);
      if (typeof b.includeOwn === "boolean") config.includeOwn = b.includeOwn;
      saveConfig();
      return send(res, 200, { ok: true, includeOwn: config.includeOwn });
    }
    if (route === "POST /send") {
      if (state !== "connected") return send(res, 409, { detail: "WhatsApp is not linked yet" });
      if (!config.group) return send(res, 409, { detail: "No family group has been chosen yet" });
      const b = await readJson(req);
      let content;
      if (b.audio_b64) {
        content = { audio: Buffer.from(String(b.audio_b64), "base64"), mimetype: "audio/ogg; codecs=opus", ptt: true };
      } else if (typeof b.text === "string" && b.text.trim()) {
        content = { text: b.text.trim().slice(0, 2000) };
      } else {
        return send(res, 400, { detail: "nothing to send" });
      }
      const out = await sock.sendMessage(config.group.id, content);
      if (out?.key?.id) sentIds.add(out.key.id);
      log(`Sunny -> "${config.group.name}": ${b.audio_b64 ? "voice note" : "text"} sent`);
      return send(res, 200, { ok: true, group: config.group.name });
    }
    if (route === "POST /logout") {
      config.group = null;
      saveConfig();
      try {
        await sock?.logout(); // triggers connection close -> auth cleared -> new QR
      } catch {
        fs.rmSync(AUTH_DIR, { recursive: true, force: true });
        sock?.end?.(undefined);
      }
      return send(res, 200, { ok: true });
    }
    send(res, 404, { detail: "not found" });
  } catch (e) {
    send(res, 500, { detail: e.message });
  }
});

server.listen(PORT, "127.0.0.1", () => log(`Sunny WhatsApp bridge listening on 127.0.0.1:${PORT}`));
connect().catch((e) => {
  log("Could not start WhatsApp:", e.message);
  state = "disconnected";
});
