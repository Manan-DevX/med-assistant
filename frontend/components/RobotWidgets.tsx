"use client";

import { ReactNode, useEffect, useRef, useState } from "react";
import { CameraOff, Hourglass, LoaderCircle, Volume2 } from "lucide-react";
import { MAX_VOLUME, levelToDb, micLevelToMeter, snapshotUrl } from "@/lib/robotApi";
import { RobotState } from "@/lib/types";

export const cardClass = "rounded-3xl border border-line bg-surface p-5 shadow-sm";

export const inputClass =
  "rounded-xl border border-line bg-cream px-3 py-2 text-sm text-ink outline-none focus:border-accent disabled:opacity-60";

export const primaryBtn =
  "flex items-center justify-center gap-2 rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white transition hover:bg-accent-hover disabled:cursor-not-allowed disabled:opacity-50";

export const secondaryBtn =
  "flex items-center justify-center gap-1.5 rounded-xl border border-line bg-surface px-3 py-2 text-xs font-medium text-ink-muted transition hover:bg-cream-soft disabled:cursor-not-allowed disabled:opacity-50";

export function CardTitle({ icon, children, right }: { icon?: ReactNode; children: ReactNode; right?: ReactNode }) {
  return (
    <div className="mb-3 flex items-center justify-between gap-2">
      <h3 className="flex items-center gap-1.5 text-sm font-semibold text-ink-muted">
        {icon}
        {children}
      </h3>
      {right}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Live MJPEG camera
// ---------------------------------------------------------------------------

interface LiveCameraProps {
  /** Render the stream. When false, `placeholder` is shown and no connection is opened. */
  show: boolean;
  /** Changes in this value force a fresh stream connection (rotation, mirror, reconnect...). */
  streamKey: string;
  placeholder?: ReactNode;
  overlay?: ReactNode;
  className?: string;
}

export function LiveCamera({ show, streamKey, placeholder, overlay, className = "" }: LiveCameraProps) {
  return (
    <div
      className={`relative flex items-center justify-center overflow-hidden rounded-2xl bg-[#1f1b17] ${className}`}
    >
      {show ? <SnapshotFeed key={streamKey} /> : placeholder}
      {overlay}
    </div>
  );
}

const FRAME_GAP_MS = 150; // pause between frames (~5 fps with the fetch time)
const STALE_AFTER_MS = 4000; // no new frame for this long -> say so instead of a frozen picture

/**
 * The live picture is a loop of single JPEG requests rather than one never-ending MJPEG
 * response: every frame is an ordinary, short request, so a stalled or dropped connection
 * can only ever cost one frame and the view recovers by itself.
 */
function SnapshotFeed() {
  const [frame, setFrame] = useState<string | null>(null);
  const [stale, setStale] = useState(false);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastUrl: string | null = null;
    let lastOk = Date.now();
    let n = 0;

    async function tick() {
      if (!alive) return;
      const ctrl = new AbortController();
      const guard = setTimeout(() => ctrl.abort(), 3000);
      try {
        const res = await fetch(snapshotUrl(n++), { signal: ctrl.signal, cache: "no-store" });
        if (!res.ok) throw new Error(String(res.status));
        const url = URL.createObjectURL(await res.blob());
        if (!alive) {
          URL.revokeObjectURL(url);
          return;
        }
        const old = lastUrl;
        lastUrl = url;
        lastOk = Date.now();
        setFrame(url);
        setStale(false);
        if (old) setTimeout(() => URL.revokeObjectURL(old), 1000);
      } catch {
        if (alive && Date.now() - lastOk > STALE_AFTER_MS) setStale(true);
      } finally {
        clearTimeout(guard);
        if (alive) timer = setTimeout(tick, document.hidden ? 1000 : FRAME_GAP_MS);
      }
    }
    tick();

    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
      if (lastUrl) URL.revokeObjectURL(lastUrl);
    };
  }, []);

  return (
    <>
      {(!frame || stale) && (
        <div className="absolute inset-0 z-10 flex flex-col items-center justify-center gap-2 bg-[#1f1b17]/70 text-xs text-[#bfb3a2]">
          {stale ? (
            <>
              <CameraOff className="h-6 w-6" />
              Camera unavailable — retrying…
            </>
          ) : (
            <>
              <LoaderCircle className="h-6 w-6 animate-spin" />
              Connecting to camera…
            </>
          )}
        </div>
      )}
      {frame && (
        // eslint-disable-next-line @next/next/no-img-element -- blob URL frames can't go through next/image
        <img src={frame} alt="Live view from the robot's camera" className="relative h-full w-full object-contain" />
      )}
    </>
  );
}


// ---------------------------------------------------------------------------
// Robot face mirror
// ---------------------------------------------------------------------------

const EYE = "#f6e7cf";
const BG = "#221e19";
const HEART = "#e57a57";

function Eye({ cx, cy, side, expr }: { cx: number; cy: number; side: "l" | "r"; expr: string }) {
  const outer = side === "l" ? -1 : 1; // direction of the outer edge
  const rect = (w: number, h: number, dx = 0, dy = 0) => (
    <rect x={cx - w / 2 + dx} y={cy - h / 2 + dy} width={w} height={h} rx={Math.min(w, h) / 2.6} fill={EYE} />
  );
  const arc = (
    <path
      d={`M ${cx - 18} ${cy + 8} Q ${cx} ${cy - 20} ${cx + 18} ${cy + 8}`}
      stroke={EYE}
      strokeWidth={8}
      strokeLinecap="round"
      fill="none"
    />
  );

  switch (expr) {
    case "happy":
      return arc;
    case "wink":
      return side === "r" ? arc : <g className="sunny-blink">{rect(34, 46)}</g>;
    case "surprised":
      return (
        <g>
          <circle cx={cx} cy={cy} r={22} fill={EYE} />
          <circle cx={cx} cy={cy} r={8} fill={BG} />
        </g>
      );
    case "sleepy":
      return rect(34, 8, 0, 8);
    case "love": {
      const s = 1.15;
      return (
        <path
          transform={`translate(${cx} ${cy}) scale(${s}) translate(-12 -11)`}
          d="M12 21s-7.5-4.6-10-9.3C.3 8.4 2 4 6 4c2.4 0 4 1.5 6 3.6C14 5.5 15.6 4 18 4c4 0 5.7 4.4 4 7.7C19.5 16.4 12 21 12 21z"
          fill={HEART}
        />
      );
    }
    case "sad":
    case "angry": {
      // eyelid: a background-coloured triangle covering the outer (sad) or inner (angry) top corner
      const lowSide = expr === "sad" ? outer : -outer;
      const top = cy - 25;
      return (
        <g>
          {rect(34, 44)}
          <polygon
            points={`${cx - 20} ${top} ${cx + 20} ${top} ${cx + 20 * lowSide} ${top + 22}`}
            fill={BG}
          />
        </g>
      );
    }
    case "thinking":
      return rect(30, side === "l" ? 40 : 32, 6, -8);
    case "listening":
      return <g className="sunny-blink">{rect(38, 50)}</g>;
    default:
      return <g className="sunny-blink">{rect(34, 46)}</g>;
  }
}

export function RobotFace({
  expression,
  state,
  size = 148,
}: {
  expression: string | null | undefined;
  state: RobotState | "unknown";
  size?: number;
}) {
  const offline = state === "offline" || state === "unknown";
  const expr = offline ? "sleepy" : (expression || "neutral").toLowerCase();

  return (
    <svg width={size} height={size} viewBox="0 0 200 200" role="img" aria-label={`Robot face: ${expr}`}>
      {/* outer bezel */}
      <circle cx={100} cy={100} r={98} fill="#3a332b" />
      {state === "listening" && (
        <circle cx={100} cy={100} r={95} fill="none" stroke="#c96442" strokeWidth={5} className="sunny-breathe" />
      )}
      <circle cx={100} cy={100} r={90} fill={BG} />
      <g opacity={offline ? 0.45 : 1}>
        <Eye cx={68} cy={92} side="l" expr={expr} />
        <Eye cx={132} cy={92} side="r" expr={expr} />
      </g>

      {state === "thinking" &&
        [0, 1, 2].map((i) => (
          <circle key={i} cx={84 + i * 16} cy={140} r={4.5} fill={EYE}>
            <animate
              attributeName="opacity"
              values="0.2;1;0.2"
              dur="1.2s"
              begin={`${i * 0.2}s`}
              repeatCount="indefinite"
            />
          </circle>
        ))}

      {(state === "speaking" || expr === "talking") && !offline && (
        <rect x={84} y={136} width={32} height={8} rx={4} fill={EYE}>
          <animate attributeName="height" values="4;14;6;12;4" dur="0.7s" repeatCount="indefinite" />
          <animate attributeName="y" values="138;133;137;134;138" dur="0.7s" repeatCount="indefinite" />
        </rect>
      )}

      {offline && (
        <text x={142} y={60} fill="#8f8474" fontSize={18} fontFamily="serif" fontStyle="italic">
          z
          <tspan dx={2} dy={-8} fontSize={13}>
            z
          </tspan>
        </text>
      )}
    </svg>
  );
}

// ---------------------------------------------------------------------------
// Mic meter / PIR lights
// ---------------------------------------------------------------------------

export function MicMeter({ level, noiseFloor }: { level: number | null | undefined; noiseFloor?: number | null }) {
  const pos = micLevelToMeter(level);
  const db = levelToDb(level);
  const floorPos = noiseFloor ? micLevelToMeter(noiseFloor) : null;
  const color = pos > 0.9 ? "bg-red-500" : pos > 0.7 ? "bg-amber-500" : "bg-emerald-500";

  return (
    <div className="flex items-center gap-3">
      <div className="relative h-2.5 flex-1 overflow-hidden rounded-full bg-cream-soft">
        <div
          className={`h-full rounded-full transition-[width] duration-150 ease-out ${color}`}
          style={{ width: `${Math.round(pos * 100)}%` }}
        />
        {floorPos !== null && (
          <div
            className="absolute top-0 h-full w-0.5 bg-ink-muted/60"
            style={{ left: `${Math.round(floorPos * 100)}%` }}
            title="Background noise level"
          />
        )}
      </div>
      <span className="w-14 text-right font-mono text-[11px] text-ink-faint">
        {db === null ? "— dB" : `${Math.round(db)} dB`}
      </span>
    </div>
  );
}

function Light({ on, label, highlight }: { on: boolean; label: string; highlight?: boolean }) {
  return (
    <div className="flex flex-col items-center gap-1">
      <span
        className={`h-5 w-5 rounded-full border transition ${
          on
            ? "border-amber-400 bg-amber-400 shadow-[0_0_12px_3px_rgba(251,191,36,0.55)]"
            : "border-line bg-cream-soft"
        } ${highlight ? "ring-2 ring-accent ring-offset-2 ring-offset-surface" : ""}`}
      />
      <span className="text-[10px] font-medium uppercase tracking-wide text-ink-faint">{label}</span>
    </div>
  );
}

export function PirLights({
  left,
  right,
  warm,
  highlight,
}: {
  left: boolean;
  right: boolean;
  warm: boolean;
  highlight?: "left" | "right" | null;
}) {
  return (
    <div className="flex items-center gap-4">
      <div className={`flex gap-3 ${warm ? "" : "opacity-50"}`}>
        <Light on={left} label="Left" highlight={highlight === "left"} />
        <Light on={right} label="Right" highlight={highlight === "right"} />
      </div>
      {!warm && (
        <span className="flex items-center gap-1 text-[11px] text-ink-faint">
          <Hourglass className="h-3 w-3" /> Sensors warming up (~35 s)
        </span>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Volume slider (debounced save)
// ---------------------------------------------------------------------------

export function VolumeControl({
  value,
  onCommit,
  disabled,
}: {
  value: number | undefined;
  onCommit: (v: number) => Promise<unknown> | void;
  disabled?: boolean;
}) {
  const external = Math.min(MAX_VOLUME, Math.max(0, value ?? 0.6));
  const [local, setLocal] = useState(external);
  const [lastExternal, setLastExternal] = useState(external);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  if (external !== lastExternal) {
    setLastExternal(external);
    setLocal(external);
  }

  useEffect(() => {
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  function change(v: number) {
    setLocal(v);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => {
      onCommit(Math.round(v * 100) / 100);
    }, 350);
  }

  return (
    <div className="flex items-center gap-3">
      <Volume2 className="h-4 w-4 shrink-0 text-ink-muted" />
      <input
        type="range"
        min={0}
        max={MAX_VOLUME}
        step={0.01}
        value={local}
        disabled={disabled}
        onChange={(e) => change(Number(e.target.value))}
        className="flex-1 accent-[#c96442]"
        aria-label="Speaker volume"
      />
      <span className="w-20 text-right text-xs text-ink-muted">
        <span className="font-semibold text-ink">{Math.round(local * 100)}%</span>
        <span className="text-ink-faint"> / 75</span>
      </span>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Toggle switch
// ---------------------------------------------------------------------------

export function Toggle({
  checked,
  onChange,
  label,
  description,
  disabled,
}: {
  checked: boolean;
  onChange: (v: boolean) => void;
  label: ReactNode;
  description?: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label className={`flex items-start justify-between gap-4 ${disabled ? "opacity-60" : "cursor-pointer"}`}>
      <span className="flex flex-col">
        <span className="text-sm font-medium text-ink">{label}</span>
        {description && <span className="text-xs text-ink-muted">{description}</span>}
      </span>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={`relative mt-0.5 inline-flex h-6 w-11 shrink-0 items-center rounded-full transition ${
          checked ? "bg-accent" : "bg-line"
        }`}
      >
        <span
          className={`inline-block h-5 w-5 rounded-full bg-white shadow transition ${
            checked ? "translate-x-5" : "translate-x-0.5"
          }`}
        />
      </button>
    </label>
  );
}

export function Chip({
  children,
  tone = "neutral",
  title,
}: {
  children: ReactNode;
  tone?: "neutral" | "good" | "warn" | "bad" | "accent";
  title?: string;
}) {
  const tones = {
    neutral: "bg-cream-soft text-ink-muted",
    good: "bg-emerald-100 text-emerald-800",
    warn: "bg-amber-100 text-amber-800",
    bad: "bg-red-100 text-red-800",
    accent: "bg-accent-soft text-accent-hover",
  } as const;
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium ${tones[tone]}`}
    >
      {children}
    </span>
  );
}
