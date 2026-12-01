import { apiBaseUrl, apiFetch, getToken } from "./api";
import {
  EnrollResult,
  FaceEntry,
  NoiseCalibration,
  RobotConfig,
  RobotExpression,
  RobotStatus,
  RobotTone,
} from "./types";

export const ROBOT_EXPRESSIONS: RobotExpression[] = [
  "neutral",
  "happy",
  "sad",
  "surprised",
  "angry",
  "sleepy",
  "love",
  "thinking",
  "listening",
  "talking",
  "wink",
];

export const ROBOT_TONES: RobotTone[] = ["hello", "ding", "listen", "error"];

/** Hard volume cap enforced by the backend/robot (PLAN.md "Power"). */
export const MAX_VOLUME = 0.75;

type Ok = { ok?: boolean } & Record<string, unknown>;

// ---- status / connection ---------------------------------------------------

export const getRobotStatus = () => apiFetch<RobotStatus>("/api/robot/status");

export const connectRobot = (port: string = "auto") =>
  apiFetch<Ok>("/api/robot/connect", { method: "POST", body: { port } });

export const disconnectRobot = () => apiFetch<Ok>("/api/robot/disconnect", { method: "POST" });

// ---- config ----------------------------------------------------------------

export const getRobotConfig = () => apiFetch<RobotConfig>("/api/robot/config");

export const updateRobotConfig = (patch: Partial<RobotConfig>) =>
  apiFetch<RobotConfig>("/api/robot/config", { method: "PUT", body: patch });

// ---- actions ---------------------------------------------------------------

export const robotSay = (text: string, expression?: RobotExpression) =>
  apiFetch<Ok>("/api/robot/say", {
    method: "POST",
    body: expression ? { text, expression } : { text },
  });

export const robotExpression = (name: RobotExpression) =>
  apiFetch<Ok>("/api/robot/expression", { method: "POST", body: { name } });

export const robotLook = (x: number) =>
  apiFetch<Ok>("/api/robot/look", { method: "POST", body: { x } });

export const robotTone = (name: RobotTone) =>
  apiFetch<Ok>("/api/robot/tone", { method: "POST", body: { name } });

export const robotListen = () => apiFetch<Ok>("/api/robot/listen", { method: "POST" });

// ---- faces -----------------------------------------------------------------

export const listFaces = () => apiFetch<FaceEntry[]>("/api/robot/faces");

export const deleteFace = (name: string) =>
  apiFetch<Ok>(`/api/robot/faces/${encodeURIComponent(name)}`, { method: "DELETE" });

export const enrollLive = (name: string) =>
  apiFetch<EnrollResult>("/api/robot/faces/enroll-live", { method: "POST", body: { name } });

export function enrollUpload(name: string, photos: File[]) {
  const form = new FormData();
  form.append("name", name);
  for (const p of photos) form.append("photos", p, p.name);
  return apiFetch<EnrollResult>("/api/robot/faces/enroll-upload", { method: "POST", body: form });
}

// ---- calibration -----------------------------------------------------------

export const calibrateNoise = () =>
  apiFetch<NoiseCalibration>("/api/robot/calibrate/noise", { method: "POST" });

export const volumeTest = () =>
  apiFetch<Ok>("/api/robot/calibrate/volume-test", { method: "POST" });

// ---- reminders (existing endpoints) ------------------------------------------

export const confirmReminder = (eventId: number) =>
  apiFetch<Ok>(`/api/reminders/events/${eventId}/confirm`, { method: "POST" });

export const snoozeReminder = (eventId: number) =>
  apiFetch<Ok>(`/api/reminders/events/${eventId}/snooze`, { method: "POST" });

// ---- media / websocket URLs ------------------------------------------------

function withToken(path: string, extra?: Record<string, string | number>): string {
  const params = new URLSearchParams();
  params.set("token", getToken() ?? "");
  if (extra) for (const [k, v] of Object.entries(extra)) params.set(k, String(v));
  return `${apiBaseUrl()}${path}?${params.toString()}`;
}

/** MJPEG stream. `bust` forces the browser to open a fresh connection. */
export const streamUrl = (bust?: string | number) =>
  withToken("/api/robot/stream.mjpg", bust !== undefined ? { _: bust } : undefined);

export const snapshotUrl = (bust?: string | number) =>
  withToken("/api/robot/snapshot.jpg", bust !== undefined ? { _: bust } : undefined);

export function dashboardWsUrl(): string {
  const base = apiBaseUrl().replace(/^http/i, "ws").replace(/\/$/, "");
  return `${base}/ws/dashboard?token=${encodeURIComponent(getToken() ?? "")}`;
}

// ---- small helpers ---------------------------------------------------------

/** Map a linear RMS level 0..1 to a 0..1 meter position on a -60..0 dB scale. */
export function micLevelToMeter(level: number | null | undefined): number {
  if (!level || level <= 0) return 0;
  const db = 20 * Math.log10(Math.min(1, level));
  return Math.max(0, Math.min(1, (db + 60) / 60));
}

export function levelToDb(level: number | null | undefined): number | null {
  if (!level || level <= 0) return null;
  return 20 * Math.log10(Math.min(1, level));
}

export function formatClock(value: string | number | Date | null | undefined, seconds = false) {
  if (value === null || value === undefined || value === "") return null;
  const d = value instanceof Date ? value : new Date(value);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    ...(seconds ? { second: "2-digit" } : {}),
  });
}

export function pirOn(v: boolean | number | null | undefined): boolean {
  return v === true || v === 1;
}
