export type ReminderStatus = "pending" | "delivered" | "confirmed" | "snoozed" | "missed";
export type MessageKind = "text" | "audio";
export type ConversationRole = "user" | "assistant";

export interface Medication {
  id: number;
  elder_id: number;
  name: string;
  dosage: string;
  schedule_times: string[];
  active: boolean;
}

export interface ReminderEvent {
  id: number;
  medication_id: number;
  medication_name: string;
  scheduled_for: string;
  status: ReminderStatus;
  delivered_at: string | null;
  responded_at: string | null;
}

export interface Message {
  id: number;
  elder_id: number;
  sender_name: string;
  kind: MessageKind;
  content_text: string;
  audio_url: string | null;
  created_at: string;
  played_at: string | null;
}

export interface ConversationTurn {
  id: number;
  role: ConversationRole;
  content_text: string;
  created_at: string;
}

export interface LoginResponse {
  access_token: string;
  token_type: string;
  caregiver_name: string;
  elder_id: number;
  elder_name: string;
}

export interface ConverseResponse {
  transcript: string;
  reply_text: string;
  reply_audio_base64: string;
}

export interface ReminderDueEvent {
  type: "reminder_due";
  event_id: number;
  medication_id: number;
  medication_name: string;
  dosage: string;
}

export interface FamilyMessageEvent {
  type: "family_message";
  message_id: number;
  sender_name: string;
  kind: MessageKind;
  content_text: string;
  audio_url: string | null;
}

export type CompanionEvent = ReminderDueEvent | FamilyMessageEvent;

// ---------------------------------------------------------------------------
// Robot ("Sunny") — mirrors docs/PLAN.md sections 2–4.
// ---------------------------------------------------------------------------

export type RobotState = "offline" | "idle" | "listening" | "thinking" | "speaking";

export type RobotExpression =
  | "neutral"
  | "happy"
  | "sad"
  | "surprised"
  | "angry"
  | "sleepy"
  | "love"
  | "thinking"
  | "listening"
  | "talking"
  | "wink";

export type RobotTone = "listen" | "ding" | "hello" | "error";

export type ResetReason = "POWERON" | "BROWNOUT" | "SW" | "PANIC" | "WDT" | "OTHER";

export type CameraRotation = 0 | 90 | 180 | 270;

export interface RobotConfig {
  robot_name: string;
  elder_name: string;
  wake_word_enabled: boolean;
  serial_port: string;
  baud: number;
  volume: number;
  mic_gain: number;
  noise_floor: number;
  vad_margin_db: number;
  camera_rotation: CameraRotation;
  camera_mirror: boolean;
  pir_swap: boolean;
  pir_enabled: boolean;
  presence_timeout_s: number;
  face_threshold: number;
  strict_identity: boolean;
  identity_grace_s: number;
  greet_cooldown_s: number;
  followup_window_s: number;
  reminder_repeat_minutes: number;
  reminder_max_attempts: number;
  led_enabled: boolean;
  setup_complete: boolean;
}

export interface PendingReminder {
  event_id: number;
  medication_name: string;
  dosage: string;
  attempt: number;
}

export interface RobotStatus {
  connected: boolean;
  port: string | null;
  fw: string | null;
  reset: ResetReason | string | null;
  presence: boolean;
  person: string | null;
  face_score: number | null;
  state: RobotState;
  expression: RobotExpression | string;
  pir: { left: boolean | number; right: boolean | number };
  mic_level: number;
  warm: boolean;
  pending_reminder: PendingReminder | null;
  config: Partial<RobotConfig>;
  last_seen_at: string | null;
}

export interface FaceEntry {
  name: string;
  samples: number;
  created_at: string;
}

export interface EnrollResult {
  ok: boolean;
  samples: number;
  message: string;
}

export interface NoiseCalibration {
  noise_floor: number;
}

export interface RobotStateEvent {
  type: "robot_state";
  status: RobotStatus;
}

export interface TranscriptEvent {
  type: "transcript";
  text: string;
  person: string | null;
}

export interface ReplyEvent {
  type: "reply";
  text: string;
  expression: string;
}

export interface RobotReminderDueEvent {
  type: "reminder_due";
  event_id: number;
  medication_name: string;
  dosage: string;
  attempt: number;
}

export interface ReminderResultEvent {
  type: "reminder_result";
  event_id: number;
  status: "confirmed" | "snoozed" | "missed";
  by: "voice" | "button" | "dashboard" | "timeout";
}

export interface FaceEvent {
  type: "face";
  person: string | null;
  score: number;
}

export interface EnrollProgressEvent {
  type: "enroll_progress";
  name: string;
  samples: number;
  target: number;
}

export interface WakeEvent {
  type: "wake";
  phrase: string;
}

export interface LogEvent {
  type: "log";
  level: "info" | "warn" | "error";
  msg: string;
}

export type DashboardEvent =
  | RobotStateEvent
  | TranscriptEvent
  | ReplyEvent
  | RobotReminderDueEvent
  | ReminderResultEvent
  | FaceEvent
  | EnrollProgressEvent
  | WakeEvent
  | LogEvent;

export interface FamilyMemberProfile {
  id: number;
  elder_id: number;
  name: string;
  relationship_label: string;
  instagram_handle: string;
  full_name: string;
  biography: string;
  enabled: boolean;
  last_synced_at: string | null;
  created_at: string;
}

export interface FamilySocialPost {
  id: number;
  profile_id: number;
  elder_id: number;
  external_post_id: string;
  post_type: string;
  caption: string;
  post_url: string;
  posted_at: string | null;
  likes_count: number;
  comments_count: number;
  shared_with_elder_at: string | null;
  created_at: string;
}

export interface FamilySyncResult {
  synced_profiles: number;
  new_posts: number;
  updated_posts: number;
  errors: string[];
}
