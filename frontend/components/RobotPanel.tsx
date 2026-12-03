"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import {
  Armchair,
  Bell,
  BellRing,
  Bot,
  Camera,
  Check,
  Clock,
  Cpu,
  Ear,
  Info,
  LoaderCircle,
  MessageCircle,
  Mic,
  Pill,
  PlugZap,
  RefreshCw,
  Send,
  Sparkles,
  TriangleAlert,
  User,
  UserCheck,
  UserX,
  WifiOff,
  X,
} from "lucide-react";
import {
  ROBOT_EXPRESSIONS,
  ROBOT_TONES,
  confirmReminder,
  formatClock,
  pirOn,
  robotExpression,
  robotListen,
  robotSay,
  robotTone,
  snoozeReminder,
} from "@/lib/robotApi";
import { DashboardSocket, FeedItem } from "@/lib/useDashboardSocket";
import { RobotConfig, RobotExpression, RobotTone } from "@/lib/types";
import {
  CardTitle,
  Chip,
  LiveCamera,
  MicMeter,
  PirLights,
  RobotFace,
  VolumeControl,
  cardClass,
  inputClass,
  primaryBtn,
  secondaryBtn,
} from "./RobotWidgets";

interface RobotPanelProps {
  socket: DashboardSocket;
  config: Partial<RobotConfig> | null;
  saveConfig: (patch: Partial<RobotConfig>) => Promise<unknown>;
  elderName: string;
  robotName: string;
  onReconnect: () => Promise<void>;
  reconnecting: boolean;
}

type Notice = { kind: "ok" | "error"; text: string } | null;

const TONE_LABELS: Record<RobotTone, string> = {
  hello: "Hello chime",
  ding: "Ding",
  listen: "Listen beep",
  error: "Error buzz",
};

export function RobotPanel({
  socket,
  config,
  saveConfig,
  elderName,
  robotName,
  onReconnect,
  reconnecting,
}: RobotPanelProps) {
  const { status, statusError, socketState, feed, refreshStatus, clearFeed } = socket;
  const [notice, setNotice] = useState<Notice>(null);
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (noticeTimer.current) clearTimeout(noticeTimer.current);
    };
  }, []);

  function flash(n: Notice) {
    setNotice(n);
    if (noticeTimer.current) clearTimeout(noticeTimer.current);
    noticeTimer.current = setTimeout(() => setNotice(null), 3500);
  }

  async function run(action: () => Promise<unknown>, okText?: string) {
    try {
      await action();
      if (okText) flash({ kind: "ok", text: okText });
    } catch (err) {
      flash({ kind: "error", text: err instanceof Error ? err.message : "Something went wrong" });
    }
  }

  // Keep the picture up for a while after the face is lost (looking away, bad light), so the
  // view doesn't blink off and "reconnect" every few seconds during a conversation.
  const seesSomeone = !!status?.connected && !!status?.presence;
  const [cameraHold, setCameraHold] = useState(false);
  useEffect(() => {
    if (seesSomeone) {
      setCameraHold(true);
      return;
    }
    const t = setTimeout(() => setCameraHold(false), 45000);
    return () => clearTimeout(t);
  }, [seesSomeone]);

  // ---- backend unreachable ---------------------------------------------------
  if (!status) {
    return (
      <div className={`${cardClass} flex flex-col items-center gap-3 py-14 text-center`}>
        {statusError ? (
          <>
            <WifiOff className="h-8 w-8 text-ink-faint" />
            <p className="font-serif text-lg text-ink">Can&apos;t reach the ElderCompanion server</p>
            <p className="max-w-sm text-sm text-ink-muted">
              Make sure the backend is running on this laptop. We&apos;ll keep trying in the background.
            </p>
            <button onClick={() => refreshStatus()} className={secondaryBtn}>
              <RefreshCw className="h-3.5 w-3.5" /> Try again
            </button>
          </>
        ) : (
          <>
            <LoaderCircle className="h-7 w-7 animate-spin text-ink-faint" />
            <p className="text-sm text-ink-muted">Checking on {robotName}…</p>
          </>
        )}
      </div>
    );
  }

  const cfg = { ...status.config, ...(config ?? {}) };
  const connected = !!status.connected;
  const presence = connected && !!status.presence;
  const showCamera = connected && (presence || cameraHold);
  const lastSeen = formatClock(status.last_seen_at);
  const rotation = cfg.camera_rotation ?? 90;
  const mirror = !!cfg.camera_mirror;
  const brownout = (status.reset ?? "").toUpperCase() === "BROWNOUT";
  const state = connected ? status.state : "offline";

  const cameraPlaceholder = !connected ? (
    <div className="flex flex-col items-center gap-3 px-6 py-10 text-center">
      <div className="flex h-16 w-16 items-center justify-center rounded-full bg-[#2d2721]">
        <PlugZap className="h-7 w-7 text-[#bfb3a2]" />
      </div>
      <p className="font-serif text-lg text-[#f1e6d6]">{robotName} is offline</p>
      <p className="max-w-xs text-xs text-[#a99c8a]">
        Check the USB cable (use the port labelled UART), then reconnect.
      </p>
      <button
        onClick={onReconnect}
        disabled={reconnecting}
        className="mt-1 flex items-center gap-1.5 rounded-xl bg-[#f1e6d6] px-3 py-2 text-xs font-semibold text-ink hover:bg-white disabled:opacity-60"
      >
        <RefreshCw className={`h-3.5 w-3.5 ${reconnecting ? "animate-spin" : ""}`} />
        {reconnecting ? "Connecting…" : "Reconnect"}
      </button>
    </div>
  ) : (
    <div className="flex flex-col items-center gap-3 px-6 py-10 text-center">
      <div className="relative flex h-20 w-20 items-center justify-center rounded-full bg-[#2d2721]">
        <span className="sunny-breathe absolute inset-0 rounded-full ring-4 ring-[#c96442]/25" />
        <Armchair className="h-9 w-9 text-[#d9c7ae]" />
      </div>
      <p className="font-serif text-lg text-[#f1e6d6]">
        Away{lastSeen ? ` — last seen ${lastSeen}` : ""}
      </p>
      <p className="max-w-xs text-xs text-[#a99c8a]">
        The camera view appears automatically when {elderName || "someone"} is in front of {robotName}.
        Nothing is streamed while the room is empty.
      </p>
    </div>
  );

  const cameraOverlay = presence ? (
    <>
      <div className="absolute left-3 top-3">
        {status.person ? (
          <span className="flex items-center gap-1.5 rounded-full bg-black/55 px-3 py-1.5 text-xs font-medium text-white backdrop-blur">
            <UserCheck className="h-3.5 w-3.5 text-emerald-300" />
            {status.person}
            {typeof status.face_score === "number" && (
              <span className="text-white/60">· match {status.face_score.toFixed(2)}</span>
            )}
          </span>
        ) : (
          <span className="flex items-center gap-1.5 rounded-full bg-black/55 px-3 py-1.5 text-xs font-medium text-white backdrop-blur">
            <UserX className="h-3.5 w-3.5 text-amber-300" /> Unknown person
          </span>
        )}
      </div>
      <span className="absolute right-3 top-3 flex items-center gap-1.5 rounded-full bg-black/55 px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-white">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-red-500" /> Live
      </span>
    </>
  ) : null;

  return (
    <div className="flex flex-col gap-6">
      {notice && (
        <div
          className={`fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-full px-4 py-2 text-sm shadow-lg ${
            notice.kind === "ok" ? "bg-ink text-cream" : "bg-red-700 text-white"
          }`}
        >
          {notice.text}
        </div>
      )}

      {brownout && (
        <div className="flex items-start gap-3 rounded-2xl border border-amber-300 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" />
          <div>
            <p className="font-semibold">Power dip detected</p>
            <p className="text-xs">
              {robotName} restarted because of a brownout — lower the volume or use a stronger USB port.
            </p>
          </div>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-5">
        {/* Camera */}
        <section className={`${cardClass} lg:col-span-3`}>
          <CardTitle
            icon={<Camera className="h-4 w-4" />}
            right={
              connected ? (
                presence ? (
                  <Chip tone="good">
                    <User className="h-3 w-3" /> {status.person ? `With ${status.person}` : "Someone is here"}
                  </Chip>
                ) : (
                  <Chip>Away</Chip>
                )
              ) : (
                <Chip tone="bad">Offline</Chip>
              )
            }
          >
            Live view
          </CardTitle>
          <LiveCamera
            show={showCamera}
            streamKey={`${rotation}-${mirror ? 1 : 0}-${status.port ?? "x"}`}
            placeholder={cameraPlaceholder}
            overlay={cameraOverlay}
            className="aspect-[4/3] w-full"
          />
        </section>

        {/* Face + status */}
        <section className={`${cardClass} flex flex-col gap-4 lg:col-span-2`}>
          <div className="flex items-center gap-4">
            <RobotFace expression={status.expression} state={state} size={120} />
            <div className="flex flex-col gap-1">
              <p className="font-serif text-xl text-ink">{robotName}</p>
              <p className="text-sm text-ink-muted">{stateLabel(state)}</p>
              <div className="mt-1 flex flex-wrap gap-1.5">
                <Chip tone={stateTone(state)}>{state}</Chip>
                {connected && (
                  <Chip>
                    <Sparkles className="h-3 w-3" /> {status.expression || "neutral"}
                  </Chip>
                )}
              </div>
            </div>
          </div>

          <div className="flex flex-wrap gap-1.5">
            <Chip tone={connected ? "good" : "bad"}>
              <PlugZap className="h-3 w-3" /> {connected ? status.port ?? "connected" : "not connected"}
            </Chip>
            {status.fw && (
              <Chip>
                <Cpu className="h-3 w-3" /> fw {status.fw}
              </Chip>
            )}
            {status.reset && (
              <Chip tone={brownout ? "warn" : "neutral"} title="Why the robot last restarted">
                {brownout && <TriangleAlert className="h-3 w-3" />} reset: {status.reset}
              </Chip>
            )}
            <Chip tone={socketState === "open" ? "neutral" : "warn"}>
              {socketState === "open" ? "live updates on" : "live updates reconnecting…"}
            </Chip>
          </div>

          <div className="flex flex-col gap-1.5">
            <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">Motion sensors</p>
            <PirLights left={pirOn(status.pir?.left)} right={pirOn(status.pir?.right)} warm={status.warm !== false} />
          </div>

          <div className="flex flex-col gap-1.5">
            <p className="flex items-center gap-1 text-[11px] font-medium uppercase tracking-wide text-ink-faint">
              <Mic className="h-3 w-3" /> Microphone
            </p>
            <MicMeter level={connected ? status.mic_level : 0} noiseFloor={cfg.noise_floor} />
          </div>
        </section>
      </div>

      <div className="grid gap-6 lg:grid-cols-5">
        {/* Controls */}
        <section className={`${cardClass} flex flex-col gap-5 lg:col-span-3`}>
          <CardTitle icon={<Bot className="h-4 w-4" />}>Talk through {robotName}</CardTitle>
          {!connected && (
            <p className="-mt-2 text-xs text-ink-faint">Controls are paused while {robotName} is offline.</p>
          )}

          <SayBox robotName={robotName} disabled={!connected} onSay={(t) => run(() => robotSay(t), "Sent")} />

          <div className="flex flex-col gap-2">
            <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">Expression</p>
            <div className="flex flex-wrap gap-1.5">
              {ROBOT_EXPRESSIONS.map((e: RobotExpression) => (
                <button
                  key={e}
                  disabled={!connected}
                  onClick={() => run(() => robotExpression(e))}
                  className={`rounded-full border px-3 py-1 text-xs capitalize transition disabled:opacity-50 ${
                    status.expression === e
                      ? "border-accent bg-accent-soft text-accent-hover"
                      : "border-line text-ink-muted hover:bg-cream-soft"
                  }`}
                >
                  {e}
                </button>
              ))}
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              disabled={!connected}
              onClick={() => run(() => robotListen(), `${robotName} is listening`)}
              className={primaryBtn}
            >
              <Ear className="h-4 w-4" /> Listen now
            </button>
            {ROBOT_TONES.map((t) => (
              <button
                key={t}
                disabled={!connected}
                onClick={() => run(() => robotTone(t))}
                className={secondaryBtn}
              >
                <Bell className="h-3.5 w-3.5" /> {TONE_LABELS[t]}
              </button>
            ))}
          </div>

          <div className="flex flex-col gap-2">
            <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">Listening</p>
            <div className="grid gap-2 sm:grid-cols-2">
              <ToggleRow
                label={`"Hey ${robotName}" wake word`}
                help={
                  (cfg.wake_word_enabled ?? true)
                    ? `${robotName} answers when it hears its name`
                    : "Off: only the TALK button or Listen now"
                }
                on={cfg.wake_word_enabled ?? true}
                onChange={(v) =>
                  run(() => saveConfig({ wake_word_enabled: v }), v ? "Wake word on" : "Wake word off")
                }
              />
              <ToggleRow
                label="Keep listening after a reply"
                help={
                  (cfg.followup_window_s ?? 6) > 0
                    ? "You can answer without saying the name again"
                    : "Off: one question, one answer"
                }
                on={(cfg.followup_window_s ?? 6) > 0}
                onChange={(v) =>
                  run(
                    () => saveConfig({ followup_window_s: v ? 6 : 0 }),
                    v ? "Follow-up listening on" : "Follow-up listening off",
                  )
                }
              />
            </div>
          </div>

          <div className="flex flex-col gap-2">
            <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">Speaker volume</p>
            <VolumeControl
              value={cfg.volume}
              onCommit={(v) => run(() => saveConfig({ volume: v }), `Volume set to ${Math.round(v * 100)}%`)}
            />
          </div>
        </section>

        <div className="flex flex-col gap-6 lg:col-span-2">
          <ReminderCard
            pending={status.pending_reminder}
            maxAttempts={cfg.reminder_max_attempts ?? 3}
            elderName={elderName}
            onAction={(fn, text) => run(fn, text)}
          />

          <section className={`${cardClass} flex min-h-0 flex-col`}>
            <CardTitle
              icon={<MessageCircle className="h-4 w-4" />}
              right={
                feed.length > 0 && (
                  <button onClick={clearFeed} className="text-[11px] text-ink-faint hover:text-ink-muted">
                    Clear
                  </button>
                )
              }
            >
              Conversation
            </CardTitle>
            <div className="flex max-h-[26rem] flex-col gap-2 overflow-y-auto pr-1">
              {feed.length === 0 ? (
                <p className="py-6 text-center text-sm text-ink-faint">
                  Nothing yet — say &ldquo;{robotName}&rdquo; near the robot, or press TALK.
                </p>
              ) : (
                feed.map((item) => (
                  <FeedRow key={item.id} item={item} robotName={robotName} elderName={elderName} />
                ))
              )}
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}

function stateLabel(state: string): string {
  switch (state) {
    case "idle":
      return "Resting, ready to help";
    case "listening":
      return "Listening…";
    case "thinking":
      return "Thinking…";
    case "speaking":
      return "Speaking";
    default:
      return "Offline";
  }
}

function stateTone(state: string): "neutral" | "good" | "warn" | "bad" | "accent" {
  if (state === "offline") return "bad";
  if (state === "idle") return "good";
  return "accent";
}

function ToggleRow({
  label,
  help,
  on,
  onChange,
}: {
  label: string;
  help: string;
  on: boolean;
  onChange: (value: boolean) => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      onClick={() => onChange(!on)}
      className="flex items-center justify-between gap-3 rounded-xl border border-line bg-cream px-3 py-2.5 text-left transition hover:bg-cream-soft"
    >
      <span className="flex flex-col">
        <span className="text-sm font-medium text-ink">{label}</span>
        <span className="text-[11px] text-ink-faint">{help}</span>
      </span>
      <span
        className={`relative h-6 w-11 shrink-0 rounded-full transition ${on ? "bg-accent" : "bg-line"}`}
        aria-hidden
      >
        <span
          className={`absolute top-0.5 h-5 w-5 rounded-full bg-white shadow transition-all ${on ? "left-[22px]" : "left-0.5"}`}
        />
      </span>
    </button>
  );
}

function SayBox({
  robotName,
  disabled,
  onSay,
}: {
  robotName: string;
  disabled: boolean;
  onSay: (text: string) => Promise<void>;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const t = text.trim();
    if (!t) return;
    setBusy(true);
    await onSay(t);
    setBusy(false);
    setText("");
  }

  return (
    <form onSubmit={submit} className="flex gap-2">
      <input
        value={text}
        onChange={(e) => setText(e.target.value)}
        disabled={disabled}
        maxLength={400}
        placeholder={`Make ${robotName} say…`}
        className={`${inputClass} flex-1`}
      />
      <button type="submit" disabled={disabled || busy || !text.trim()} className={primaryBtn}>
        {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
        Say
      </button>
    </form>
  );
}

function ReminderCard({
  pending,
  maxAttempts,
  elderName,
  onAction,
}: {
  pending: { event_id: number; medication_name: string; dosage: string; attempt: number } | null;
  maxAttempts: number;
  elderName: string;
  onAction: (fn: () => Promise<unknown>, text: string) => Promise<void>;
}) {
  const [busy, setBusy] = useState<"taken" | "snooze" | null>(null);

  if (!pending) {
    return (
      <section className={`${cardClass} flex items-center gap-3`}>
        <div className="flex h-10 w-10 items-center justify-center rounded-full bg-cream-soft">
          <Pill className="h-5 w-5 text-ink-faint" />
        </div>
        <div>
          <p className="text-sm font-medium text-ink">No reminder waiting</p>
          <p className="text-xs text-ink-muted">Due medicines will appear here while the robot is asking.</p>
        </div>
      </section>
    );
  }

  async function act(kind: "taken" | "snooze") {
    if (!pending) return;
    setBusy(kind);
    if (kind === "taken") {
      await onAction(() => confirmReminder(pending.event_id), `Marked ${pending.medication_name} as taken`);
    } else {
      await onAction(() => snoozeReminder(pending.event_id), `Snoozed ${pending.medication_name}`);
    }
    setBusy(null);
  }

  return (
    <section className="rounded-3xl border border-accent/40 bg-accent-soft/50 p-5 shadow-sm">
      <div className="flex items-start gap-3">
        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-accent text-white">
          <BellRing className="h-5 w-5" />
        </div>
        <div className="flex-1">
          <p className="text-[11px] font-semibold uppercase tracking-wide text-accent-hover">Reminder in progress</p>
          <p className="font-serif text-lg text-ink">
            {pending.medication_name}
            {pending.dosage && <span className="text-sm text-ink-muted"> · {pending.dosage}</span>}
          </p>
          <p className="text-xs text-ink-muted">
            Asking {elderName || "your family member"} — attempt {pending.attempt || 1} of {maxAttempts}
          </p>
        </div>
      </div>
      <div className="mt-4 flex gap-2">
        <button onClick={() => act("taken")} disabled={busy !== null} className={primaryBtn}>
          {busy === "taken" ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
          Mark taken
        </button>
        <button onClick={() => act("snooze")} disabled={busy !== null} className={secondaryBtn}>
          {busy === "snooze" ? (
            <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <Clock className="h-3.5 w-3.5" />
          )}
          Snooze
        </button>
      </div>
    </section>
  );
}

function FeedRow({ item, robotName, elderName }: { item: FeedItem; robotName: string; elderName: string }) {
  const time = formatClock(item.at, true);
  let icon = <Info className="h-3.5 w-3.5" />;
  let iconClass = "bg-cream-soft text-ink-muted";
  let title: string;
  let body: string | null = item.text;

  switch (item.kind) {
    case "transcript":
      icon = <User className="h-3.5 w-3.5" />;
      iconClass = item.meta && item.meta === elderName ? "bg-emerald-100 text-emerald-800" : iconClass;
      title = item.meta || "Someone";
      break;
    case "reply":
      icon = <Bot className="h-3.5 w-3.5" />;
      iconClass = "bg-accent-soft text-accent-hover";
      title = robotName;
      break;
    case "wake":
      icon = <Ear className="h-3.5 w-3.5" />;
      iconClass = "bg-sky-100 text-sky-800";
      title = "Wake word heard";
      body = item.text ? `“${item.text}”` : null;
      break;
    case "reminder_due":
      icon = <BellRing className="h-3.5 w-3.5" />;
      iconClass = "bg-amber-100 text-amber-800";
      title = `Reminder — attempt ${item.meta ?? 1}`;
      break;
    case "reminder_result": {
      const ok = item.text === "confirmed";
      icon = ok ? <Check className="h-3.5 w-3.5" /> : item.text === "snoozed" ? <Clock className="h-3.5 w-3.5" /> : <X className="h-3.5 w-3.5" />;
      iconClass = ok ? "bg-emerald-100 text-emerald-800" : item.text === "snoozed" ? "bg-orange-100 text-orange-800" : "bg-red-100 text-red-800";
      title = `Reminder ${item.text}`;
      body = item.meta ? `via ${item.meta}` : null;
      break;
    }
    default: {
      const lvl = item.meta ?? "info";
      if (lvl === "warn") {
        icon = <TriangleAlert className="h-3.5 w-3.5" />;
        iconClass = "bg-amber-100 text-amber-800";
      } else if (lvl === "error") {
        icon = <TriangleAlert className="h-3.5 w-3.5" />;
        iconClass = "bg-red-100 text-red-800";
      }
      title = lvl === "info" ? "Note" : lvl === "warn" ? "Warning" : "Error";
    }
  }

  const isLog = item.kind === "log";

  return (
    <div className="flex gap-2.5 rounded-xl border border-line-soft px-3 py-2">
      <span className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full ${iconClass}`}>
        {icon}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-2">
          <p className="text-xs font-semibold text-ink-muted">{title}</p>
          <span className="shrink-0 font-mono text-[10px] text-ink-faint">{time}</span>
        </div>
        {body && (
          <p className={`break-words ${isLog ? "font-mono text-[11px] text-ink-muted" : "text-sm text-ink"}`}>{body}</p>
        )}
      </div>
    </div>
  );
}
