"use client";

import { FormEvent, ReactNode, useEffect, useRef, useState } from "react";
import {
  ArrowLeft,
  ArrowRight,
  Camera,
  Check,
  ChevronDown,
  CircleCheck,
  FlipHorizontal2,
  Hand,
  ImagePlus,
  LoaderCircle,
  Mic,
  PlugZap,
  RefreshCw,
  RotateCw,
  ScanFace,
  ShieldCheck,
  SlidersHorizontal,
  Speaker,
  Trash2,
  TriangleAlert,
  Upload,
  UserRound,
} from "lucide-react";
import {
  calibrateNoise,
  deleteFace,
  enrollLive,
  enrollUpload,
  levelToDb,
  listFaces,
  pirOn,
  volumeTest,
} from "@/lib/robotApi";
import { DashboardSocket } from "@/lib/useDashboardSocket";
import { CameraRotation, EnrollProgressEvent, FaceEntry, RobotConfig } from "@/lib/types";
import {
  CardTitle,
  Chip,
  LiveCamera,
  MicMeter,
  PirLights,
  Toggle,
  VolumeControl,
  cardClass,
  inputClass,
  primaryBtn,
  secondaryBtn,
} from "./RobotWidgets";

type Cfg = Partial<RobotConfig>;

interface SetupWizardProps {
  socket: DashboardSocket;
  config: Cfg | null;
  saveConfig: (patch: Cfg) => Promise<unknown>;
  patchLocalConfig: (patch: Cfg) => void;
  elderName: string;
  robotName: string;
  onFinished: () => void;
  onReconnect: () => Promise<void>;
  reconnecting: boolean;
}

type StepKey = "people" | "faces" | "calibrate" | "finish";

const STEPS: { key: StepKey; label: string; hint: string }[] = [
  { key: "people", label: "People & name", hint: "Who is who" },
  { key: "faces", label: "Face enrollment", hint: "So the robot knows them" },
  { key: "calibrate", label: "Calibration", hint: "Camera, sensors, sound" },
  { key: "finish", label: "Finish", hint: "Check & go" },
];

function errMsg(err: unknown, fallback = "Something went wrong"): string {
  return err instanceof Error && err.message ? err.message : fallback;
}

type Msg = { kind: "ok" | "error" | "info"; text: string } | null;

function Message({ msg }: { msg: Msg }) {
  if (!msg) return null;
  const cls =
    msg.kind === "ok"
      ? "border-emerald-200 bg-emerald-50 text-emerald-800"
      : msg.kind === "error"
        ? "border-red-200 bg-red-50 text-red-800"
        : "border-line bg-cream-soft text-ink-muted";
  return <p className={`rounded-xl border px-3 py-2 text-xs ${cls}`}>{msg.text}</p>;
}

function SectionLabel({ children }: { children: ReactNode }) {
  return <p className="text-[11px] font-medium uppercase tracking-wide text-ink-faint">{children}</p>;
}

export function SetupWizard(props: SetupWizardProps) {
  const { socket, config, elderName, robotName, onReconnect, reconnecting } = props;
  const status = socket.status;
  const [step, setStep] = useState<StepKey>("people");
  const [faces, setFaces] = useState<FaceEntry[] | null>(null);
  const [facesError, setFacesError] = useState<string | null>(null);

  async function loadFaces() {
    try {
      const list = await listFaces();
      setFaces(Array.isArray(list) ? list : []);
      setFacesError(null);
    } catch (err) {
      setFacesError(errMsg(err, "Couldn't load enrolled faces"));
    }
  }

  useEffect(() => {
    loadFaces();
  }, []);

  if (!config) {
    return (
      <div className={`${cardClass} flex flex-col items-center gap-3 py-14 text-center`}>
        {socket.statusError ? (
          <>
            <TriangleAlert className="h-8 w-8 text-ink-faint" />
            <p className="font-serif text-lg text-ink">Setup needs the ElderCompanion server</p>
            <p className="max-w-sm text-sm text-ink-muted">{socket.statusError}</p>
            <button onClick={() => socket.refreshStatus()} className={secondaryBtn}>
              <RefreshCw className="h-3.5 w-3.5" /> Try again
            </button>
          </>
        ) : (
          <>
            <LoaderCircle className="h-7 w-7 animate-spin text-ink-faint" />
            <p className="text-sm text-ink-muted">Loading settings…</p>
          </>
        )}
      </div>
    );
  }

  const connected = !!status?.connected;
  const done: Record<StepKey, boolean> = {
    people: !!(config.elder_name && config.robot_name),
    faces: (faces?.length ?? 0) > 0,
    calibrate: (config.noise_floor ?? 0) > 0,
    finish: !!config.setup_complete,
  };
  const idx = STEPS.findIndex((s) => s.key === step);

  return (
    <div className="flex flex-col gap-6">
      {/* Serial connection bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-line bg-surface px-4 py-3">
        <div className="flex items-center gap-3">
          <span
            className={`flex h-9 w-9 items-center justify-center rounded-full ${
              connected ? "bg-emerald-100 text-emerald-700" : "bg-red-50 text-red-700"
            }`}
          >
            <PlugZap className="h-4 w-4" />
          </span>
          <div>
            <p className="text-sm font-medium text-ink">
              {connected ? `${robotName} is connected` : `${robotName} is not connected`}
            </p>
            <p className="text-xs text-ink-muted">
              USB port: {status?.port ?? config.serial_port ?? "auto"}
              {status?.fw ? ` · firmware ${status.fw}` : ""}
            </p>
          </div>
        </div>
        <button onClick={onReconnect} disabled={reconnecting} className={secondaryBtn}>
          <RefreshCw className={`h-3.5 w-3.5 ${reconnecting ? "animate-spin" : ""}`} />
          {reconnecting ? "Connecting…" : "Reconnect"}
        </button>
      </div>

      {/* Stepper */}
      <ol className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        {STEPS.map((s, i) => {
          const active = s.key === step;
          return (
            <li key={s.key}>
              <button
                onClick={() => setStep(s.key)}
                className={`flex w-full items-center gap-3 rounded-2xl border px-3 py-2.5 text-left transition ${
                  active ? "border-accent bg-accent-soft/60" : "border-line bg-surface hover:bg-cream-soft"
                }`}
              >
                <span
                  className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
                    done[s.key]
                      ? "bg-emerald-600 text-white"
                      : active
                        ? "bg-accent text-white"
                        : "bg-cream-soft text-ink-muted"
                  }`}
                >
                  {done[s.key] ? <Check className="h-3.5 w-3.5" /> : i + 1}
                </span>
                <span className="min-w-0">
                  <span className={`block truncate text-sm font-medium ${active ? "text-ink" : "text-ink-muted"}`}>
                    {s.label}
                  </span>
                  <span className="block truncate text-[11px] text-ink-faint">{s.hint}</span>
                </span>
              </button>
            </li>
          );
        })}
      </ol>

      {step === "people" && <PeopleStep {...props} />}
      {step === "faces" && (
        <FacesStep {...props} faces={faces} facesError={facesError} reloadFaces={loadFaces} />
      )}
      {step === "calibrate" && <CalibrateStep {...props} />}
      {step === "finish" && <FinishStep {...props} faces={faces ?? []} />}

      <div className="flex items-center justify-between">
        <button
          onClick={() => idx > 0 && setStep(STEPS[idx - 1].key)}
          disabled={idx === 0}
          className={`${secondaryBtn} ${idx === 0 ? "invisible" : ""}`}
        >
          <ArrowLeft className="h-3.5 w-3.5" /> Back
        </button>
        {idx < STEPS.length - 1 && (
          <button onClick={() => setStep(STEPS[idx + 1].key)} className={secondaryBtn}>
            Next: {STEPS[idx + 1].label} <ArrowRight className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
      <p className="-mt-3 text-center text-[11px] text-ink-faint">
        Each step saves on its own — you can come back any time. Caring for {elderName || "your family member"}.
      </p>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 1 — people & name
// ---------------------------------------------------------------------------

function PeopleStep({ config, saveConfig, elderName }: SetupWizardProps) {
  const cfg = config ?? {};
  const [elder, setElder] = useState(cfg.elder_name || elderName || "");
  const [robot, setRobot] = useState(cfg.robot_name || "Sunny");
  const [wake, setWake] = useState(cfg.wake_word_enabled ?? true);
  const [strict, setStrict] = useState(cfg.strict_identity ?? true);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg>(null);
  const [nameError, setNameError] = useState<string | null>(null);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMsg(null);
    setNameError(null);
    const patch: Cfg = {
      elder_name: elder.trim(),
      wake_word_enabled: wake,
      strict_identity: strict,
    };
    const robotTrim = robot.trim();
    try {
      // Save the robot name separately so a wake-word rejection doesn't block the rest.
      await saveConfig(patch);
      if (robotTrim && robotTrim !== cfg.robot_name) {
        try {
          await saveConfig({ robot_name: robotTrim });
        } catch (err) {
          setNameError(errMsg(err, "That name can't be used as a wake word"));
          setMsg({ kind: "info", text: "Saved everything except the robot's name." });
          return;
        }
      }
      setMsg({ kind: "ok", text: "Saved." });
    } catch (err) {
      setMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setBusy(false);
    }
  }

  const who = elder.trim() || "your family member";

  return (
    <form onSubmit={save} className={`${cardClass} flex flex-col gap-6`}>
      <CardTitle icon={<UserRound className="h-4 w-4" />}>People &amp; name</CardTitle>

      <div className="grid gap-6 md:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <label className="text-sm font-medium text-ink" htmlFor="elder-name">
            Who will the robot look after?
          </label>
          <input
            id="elder-name"
            value={elder}
            onChange={(e) => setElder(e.target.value)}
            placeholder="e.g. Manan"
            className={inputClass}
          />
          <p className="text-xs text-ink-muted">The robot greets them by this name and addresses reminders to them.</p>
        </div>

        <div className="flex flex-col gap-1.5">
          <label className="text-sm font-medium text-ink" htmlFor="robot-name">
            Robot&apos;s name (also the wake word)
          </label>
          <input
            id="robot-name"
            value={robot}
            onChange={(e) => {
              setRobot(e.target.value);
              setNameError(null);
            }}
            className={`${inputClass} ${nameError ? "border-red-400" : ""}`}
          />
          <div className="flex flex-wrap items-center gap-1.5 text-xs text-ink-muted">
            Suggestions:
            {["Sunny", "Mitra"].map((n) => (
              <button
                key={n}
                type="button"
                onClick={() => {
                  setRobot(n);
                  setNameError(null);
                }}
                className={`rounded-full border px-2.5 py-0.5 text-xs transition ${
                  robot === n ? "border-accent bg-accent-soft text-accent-hover" : "border-line hover:bg-cream-soft"
                }`}
              >
                {n}
              </button>
            ))}
          </div>
          {nameError && (
            <p className="flex items-start gap-1.5 rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800">
              <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                {nameError} Try a common word like <b>Sunny</b> or <b>Mitra</b> — the speech model needs to know it.
              </span>
            </p>
          )}
        </div>
      </div>

      <div className="flex flex-col gap-4 rounded-2xl bg-cream-soft/60 p-4">
        <Toggle
          checked={wake}
          onChange={setWake}
          label={`Wake up when someone says “${robot.trim() || "Sunny"}”`}
          description="When off, the robot only listens after the TALK button is pressed."
        />
        <Toggle
          checked={strict}
          onChange={setStrict}
          label={
            <span className="flex items-center gap-1.5">
              <ShieldCheck className="h-4 w-4 text-accent" /> Only {who} can confirm medicines
            </span>
          }
          description={`A reminder is only marked “taken” when the robot can see it's really ${who}. Anyone can still chat with it.`}
        />
      </div>

      <div className="flex items-center gap-3">
        <button type="submit" disabled={busy} className={primaryBtn}>
          {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
          Save
        </button>
        <Message msg={msg} />
      </div>
    </form>
  );
}

// ---------------------------------------------------------------------------
// Step 2 — faces
// ---------------------------------------------------------------------------

function FacesStep({
  socket,
  config,
  elderName,
  robotName,
  faces,
  facesError,
  reloadFaces,
}: SetupWizardProps & {
  faces: FaceEntry[] | null;
  facesError: string | null;
  reloadFaces: () => Promise<void>;
}) {
  const status = socket.status;
  const connected = !!status?.connected;
  const [name, setName] = useState(config?.elder_name || elderName || "");
  const [files, setFiles] = useState<File[]>([]);
  const [previews, setPreviews] = useState<string[]>([]);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [uploadMsg, setUploadMsg] = useState<Msg>(null);
  const [liveBusy, setLiveBusy] = useState(false);
  const [liveMsg, setLiveMsg] = useState<Msg>(null);
  const [staleEnroll, setStaleEnroll] = useState<EnrollProgressEvent | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const urls = files.map((f) => URL.createObjectURL(f));
    setPreviews(urls);
    return () => urls.forEach((u) => URL.revokeObjectURL(u));
  }, [files]);

  const cleanName = name.trim();

  async function upload() {
    if (!cleanName || files.length === 0) return;
    setUploadBusy(true);
    setUploadMsg(null);
    try {
      const res = await enrollUpload(cleanName, files);
      setUploadMsg({
        kind: res.ok ? "ok" : "error",
        text: res.message || (res.ok ? `Enrolled ${res.samples} samples.` : "Couldn't find a clear face."),
      });
      if (res.ok) {
        setFiles([]);
        if (fileInput.current) fileInput.current.value = "";
      }
      await reloadFaces();
    } catch (err) {
      setUploadMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setUploadBusy(false);
    }
  }

  async function captureLive() {
    if (!cleanName) return;
    setStaleEnroll(socket.enroll);
    setLiveBusy(true);
    setLiveMsg(null);
    try {
      const res = await enrollLive(cleanName);
      setLiveMsg({
        kind: res.ok ? "ok" : "error",
        text:
          res.message ||
          (res.ok ? `Got ${res.samples} good views of ${cleanName}'s face.` : "Not enough clear views — try again."),
      });
      await reloadFaces();
    } catch (err) {
      setLiveMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setLiveBusy(false);
    }
  }

  async function remove(n: string) {
    if (!window.confirm(`Forget ${n}'s face? The robot won't recognise them until enrolled again.`)) return;
    setDeleting(n);
    try {
      await deleteFace(n);
      await reloadFaces();
    } catch (err) {
      setLiveMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setDeleting(null);
    }
  }

  const progress =
    liveBusy && socket.enroll && socket.enroll !== staleEnroll ? socket.enroll : null;
  const pct = progress && progress.target > 0 ? Math.min(100, (progress.samples / progress.target) * 100) : 0;

  return (
    <div className="flex flex-col gap-6">
      <div className={`${cardClass} flex flex-col gap-2 sm:flex-row sm:items-end sm:gap-4`}>
        <div className="flex flex-1 flex-col gap-1.5">
          <label className="text-sm font-medium text-ink" htmlFor="enroll-name">
            Whose face are we teaching {robotName}?
          </label>
          <input
            id="enroll-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="e.g. Manan"
            className={inputClass}
          />
        </div>
        <p className="text-xs text-ink-muted sm:max-w-xs">
          Use the same name as in step 1 so reminders and greetings are addressed to the right person.
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        {/* Upload */}
        <section className={`${cardClass} flex flex-col gap-4`}>
          <CardTitle icon={<Upload className="h-4 w-4" />}>Upload photos</CardTitle>
          <label
            htmlFor="face-photos"
            className="flex cursor-pointer flex-col items-center gap-2 rounded-2xl border-2 border-dashed border-line bg-cream px-4 py-8 text-center transition hover:border-accent/60 hover:bg-cream-soft"
          >
            <ImagePlus className="h-7 w-7 text-ink-faint" />
            <span className="text-sm font-medium text-ink">Choose a few clear photos</span>
            <span className="text-xs text-ink-muted">3–10 photos, face visible, good light, different angles</span>
          </label>
          <input
            ref={fileInput}
            id="face-photos"
            type="file"
            accept="image/*"
            multiple
            className="hidden"
            onChange={(e) => setFiles(Array.from(e.target.files ?? []))}
          />
          {previews.length > 0 && (
            <div className="grid grid-cols-4 gap-2">
              {previews.map((src, i) => (
                // eslint-disable-next-line @next/next/no-img-element -- local blob previews
                <img
                  key={src}
                  src={src}
                  alt={`Photo ${i + 1}`}
                  className="aspect-square w-full rounded-xl border border-line object-cover"
                />
              ))}
            </div>
          )}
          <div className="mt-auto flex flex-col gap-2">
            <button onClick={upload} disabled={uploadBusy || !cleanName || files.length === 0} className={primaryBtn}>
              {uploadBusy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Upload className="h-4 w-4" />}
              {files.length > 0 ? `Enroll from ${files.length} photo${files.length > 1 ? "s" : ""}` : "Enroll from photos"}
            </button>
            <Message msg={uploadMsg} />
          </div>
        </section>

        {/* Live */}
        <section className={`${cardClass} flex flex-col gap-4`}>
          <CardTitle icon={<ScanFace className="h-4 w-4" />}>Use the robot&apos;s camera</CardTitle>
          <LiveCamera
            show={connected}
            streamKey={`enroll-${config?.camera_rotation ?? 90}-${config?.camera_mirror ? 1 : 0}-${status?.port ?? "x"}`}
            className="aspect-[4/3] w-full"
            placeholder={
              <div className="flex flex-col items-center gap-2 px-6 text-center text-xs text-[#bfb3a2]">
                <PlugZap className="h-6 w-6" /> Connect {robotName} to use its camera.
              </div>
            }
            overlay={
              liveBusy ? (
                <div className="absolute inset-x-3 bottom-3 rounded-xl bg-black/60 px-3 py-2 text-white backdrop-blur">
                  <div className="mb-1 flex justify-between text-[11px]">
                    <span>Capturing… keep looking at {robotName}</span>
                    <span>{progress ? `${progress.samples}/${progress.target}` : "starting"}</span>
                  </div>
                  <div className="h-1.5 overflow-hidden rounded-full bg-white/20">
                    <div className="h-full rounded-full bg-emerald-400 transition-all" style={{ width: `${pct}%` }} />
                  </div>
                </div>
              ) : null
            }
          />
          <ul className="flex flex-col gap-1 text-xs text-ink-muted">
            <li>1. Sit about an arm&apos;s length in front of {robotName}, face well lit.</li>
            <li>2. Press the button and look at {robotName}.</li>
            <li>3. Turn your head slightly left, right, up and down for a few seconds.</li>
          </ul>
          <div className="mt-auto flex flex-col gap-2">
            <button onClick={captureLive} disabled={liveBusy || !cleanName || !connected} className={primaryBtn}>
              {liveBusy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Camera className="h-4 w-4" />}
              {liveBusy ? "Capturing…" : "Capture my face"}
            </button>
            <Message msg={liveMsg} />
          </div>
        </section>
      </div>

      <section className={cardClass}>
        <CardTitle icon={<UserRound className="h-4 w-4" />}>Enrolled faces</CardTitle>
        {facesError && <p className="mb-2 text-xs text-red-700">{facesError}</p>}
        {faces === null ? (
          <p className="text-sm text-ink-faint">Loading…</p>
        ) : faces.length === 0 ? (
          <p className="text-sm text-ink-faint">No faces yet — use one of the options above.</p>
        ) : (
          <div className="grid gap-2 sm:grid-cols-2">
            {faces.map((f) => (
              <div key={f.name} className="flex items-center justify-between rounded-xl border border-line-soft px-3 py-2">
                <div className="flex items-center gap-2.5">
                  <span className="flex h-8 w-8 items-center justify-center rounded-full bg-accent-soft font-serif text-sm text-accent-hover">
                    {f.name.slice(0, 1).toUpperCase()}
                  </span>
                  <div>
                    <p className="text-sm font-medium text-ink">{f.name}</p>
                    <p className="text-[11px] text-ink-faint">
                      {f.samples} sample{f.samples === 1 ? "" : "s"}
                      {f.created_at ? ` · ${new Date(f.created_at).toLocaleDateString()}` : ""}
                    </p>
                  </div>
                </div>
                <button
                  onClick={() => remove(f.name)}
                  disabled={deleting === f.name}
                  title={`Forget ${f.name}`}
                  className="flex items-center gap-1 rounded-lg border border-red-200 px-2.5 py-1.5 text-xs text-red-700 hover:bg-red-50 disabled:opacity-50"
                >
                  {deleting === f.name ? (
                    <LoaderCircle className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <Trash2 className="h-3.5 w-3.5" />
                  )}
                </button>
              </div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 3 — calibration
// ---------------------------------------------------------------------------

function DebouncedRange({
  value,
  min,
  max,
  step,
  onCommit,
  format,
  ariaLabel,
}: {
  value: number;
  min: number;
  max: number;
  step: number;
  onCommit: (v: number) => void;
  format: (v: number) => string;
  ariaLabel: string;
}) {
  const [local, setLocal] = useState(value);
  const [lastValue, setLastValue] = useState(value);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  if (value !== lastValue) {
    setLastValue(value);
    setLocal(value);
  }

  useEffect(() => {
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, []);

  return (
    <div className="flex items-center gap-3">
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={local}
        aria-label={ariaLabel}
        onChange={(e) => {
          const v = Number(e.target.value);
          setLocal(v);
          if (timer.current) clearTimeout(timer.current);
          timer.current = setTimeout(() => onCommit(v), 350);
        }}
        className="flex-1 accent-[#c96442]"
      />
      <span className="w-12 text-right text-xs font-semibold text-ink">{format(local)}</span>
    </div>
  );
}

const ADVANCED: {
  key: keyof RobotConfig;
  label: string;
  help: string;
  step: number;
  min: number;
  max: number;
  fallback: number;
}[] = [
  { key: "face_threshold", label: "Face match threshold", help: "Higher = stricter recognition", step: 0.01, min: 0.2, max: 0.7, fallback: 0.36 },
  { key: "presence_timeout_s", label: "Away after (s)", help: "No face seen for this long = away", step: 1, min: 2, max: 120, fallback: 8 },
  { key: "greet_cooldown_s", label: "Greet again after (s)", help: "Avoids repeating hello", step: 10, min: 10, max: 3600, fallback: 120 },
  { key: "reminder_repeat_minutes", label: "Repeat reminder every (min)", help: "If not confirmed", step: 1, min: 1, max: 60, fallback: 2 },
  { key: "reminder_max_attempts", label: "Reminder attempts", help: "Then marked missed", step: 1, min: 1, max: 10, fallback: 3 },
  { key: "followup_window_s", label: "Follow-up window (s)", help: "Listen again after a reply", step: 1, min: 0, max: 30, fallback: 6 },
];

function CalibrateStep({ socket, config, saveConfig, patchLocalConfig, robotName }: SetupWizardProps) {
  const status = socket.status;
  const cfg = config ?? {};
  const connected = !!status?.connected;
  const rotation = (cfg.camera_rotation ?? 90) as CameraRotation;
  const mirror = !!cfg.camera_mirror;
  const [camMsg, setCamMsg] = useState<Msg>(null);
  const [pirMsg, setPirMsg] = useState<Msg>(null);
  const [testing, setTesting] = useState<"left" | "right" | null>(null);
  const [testResult, setTestResult] = useState<Msg>(null);
  const [noiseBusy, setNoiseBusy] = useState(false);
  const [micMsg, setMicMsg] = useState<Msg>(null);
  const [spkBusy, setSpkBusy] = useState(false);
  const [spkMsg, setSpkMsg] = useState<Msg>(null);
  const [showAdvanced, setShowAdvanced] = useState(false);
  const [adv, setAdv] = useState<Record<string, string>>(() =>
    Object.fromEntries(ADVANCED.map((a) => [a.key, String(cfg[a.key] ?? a.fallback)])),
  );
  const [advBusy, setAdvBusy] = useState(false);
  const [advMsg, setAdvMsg] = useState<Msg>(null);

  const left = pirOn(status?.pir?.left);
  const right = pirOn(status?.pir?.right);
  const warm = status?.warm !== false;

  // Live PIR test: watch which light turns on while a test is running.
  useEffect(() => {
    if (!testing || (!left && !right)) return;
    const fired: "left" | "right" | "both" = left && right ? "both" : left ? "left" : "right";
    if (fired === "both") return; // ambiguous, keep waiting for a single one
    if (fired === testing) {
      setTestResult({ kind: "ok", text: `The ${testing.toUpperCase()} light turned on — the sensors are the right way round.` });
    } else {
      setTestResult({
        kind: "error",
        text: `The ${fired.toUpperCase()} light turned on instead — turn ${cfg.pir_swap ? "off" : "on"} “Swap left/right” above, then test again.`,
      });
    }
    setTesting(null);
  }, [left, right, testing, cfg.pir_swap]);

  async function save(patch: Cfg, set: (m: Msg) => void, okText = "Saved.") {
    try {
      await saveConfig(patch);
      set({ kind: "ok", text: okText });
    } catch (err) {
      set({ kind: "error", text: errMsg(err) });
    }
  }

  async function measureNoise() {
    setNoiseBusy(true);
    setMicMsg({ kind: "info", text: "Measuring… please keep the room quiet for 3 seconds." });
    try {
      const res = await calibrateNoise();
      patchLocalConfig({ noise_floor: res.noise_floor });
      const db = levelToDb(res.noise_floor);
      const verdict =
        db === null ? "" : db < -50 ? " — nice and quiet." : db < -35 ? " — a little background noise, that's fine." : " — quite noisy; the robot may mishear.";
      setMicMsg({
        kind: "ok",
        text: `Background noise: ${res.noise_floor.toFixed(4)}${db !== null ? ` (${Math.round(db)} dB)` : ""}${verdict}`,
      });
    } catch (err) {
      setMicMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setNoiseBusy(false);
    }
  }

  async function testSpeaker() {
    setSpkBusy(true);
    setSpkMsg(null);
    try {
      await volumeTest();
      setSpkMsg({ kind: "ok", text: `${robotName} should be speaking now.` });
    } catch (err) {
      setSpkMsg({ kind: "error", text: errMsg(err) });
    } finally {
      setSpkBusy(false);
    }
  }

  async function saveAdvanced(e: FormEvent) {
    e.preventDefault();
    const patch: Record<string, number> = {};
    for (const a of ADVANCED) {
      const n = Number(adv[a.key]);
      if (!Number.isFinite(n)) {
        setAdvMsg({ kind: "error", text: `${a.label}: please enter a number.` });
        return;
      }
      patch[a.key] = n;
    }
    setAdvBusy(true);
    await save(patch as Cfg, setAdvMsg);
    setAdvBusy(false);
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="grid gap-6 lg:grid-cols-2">
        {/* Camera */}
        <section className={`${cardClass} flex flex-col gap-4`}>
          <CardTitle icon={<Camera className="h-4 w-4" />}>Camera</CardTitle>
          <LiveCamera
            show={connected}
            streamKey={`cal-${rotation}-${mirror ? 1 : 0}-${status?.port ?? "x"}`}
            className="aspect-[4/3] w-full"
            placeholder={
              <div className="flex flex-col items-center gap-2 px-6 text-center text-xs text-[#bfb3a2]">
                <PlugZap className="h-6 w-6" /> Connect {robotName} to preview the camera.
              </div>
            }
          />
          <p className="text-xs text-ink-muted">Turn the picture until faces appear upright.</p>
          <div className="flex flex-wrap items-center gap-2">
            <RotateCw className="h-4 w-4 text-ink-faint" />
            {([0, 90, 180, 270] as CameraRotation[]).map((r) => (
              <button
                key={r}
                onClick={() => save({ camera_rotation: r }, setCamMsg, `Rotation set to ${r}°`)}
                className={`rounded-full border px-3 py-1 text-xs transition ${
                  rotation === r
                    ? "border-accent bg-accent-soft font-semibold text-accent-hover"
                    : "border-line text-ink-muted hover:bg-cream-soft"
                }`}
              >
                {r}°
              </button>
            ))}
          </div>
          <Toggle
            checked={mirror}
            onChange={(v) => save({ camera_mirror: v }, setCamMsg, v ? "Mirrored" : "Not mirrored")}
            label={
              <span className="flex items-center gap-1.5">
                <FlipHorizontal2 className="h-4 w-4 text-ink-faint" /> Mirror image
              </span>
            }
            description="Like looking in a mirror — your right hand appears on the right."
          />
          <Message msg={camMsg} />
        </section>

        {/* Motion sensors */}
        <section className={`${cardClass} flex flex-col gap-4`}>
          <CardTitle icon={<Hand className="h-4 w-4" />}>Motion sensors</CardTitle>
          <Toggle
            checked={!!cfg.pir_swap}
            onChange={(v) => save({ pir_swap: v }, setPirMsg, v ? "Sensors swapped" : "Sensors not swapped")}
            label="Swap left/right motion sensors"
            description="Turn on if the wrong side lights up in the test below."
          />
          <Message msg={pirMsg} />

          <div className="flex flex-col items-center gap-4 rounded-2xl bg-cream-soft/60 p-5">
            <div className="scale-125">
              <PirLights left={left} right={right} warm={warm} highlight={testing} />
            </div>
            {testing ? (
              <p className="text-center text-sm text-ink">
                Wave your hand in front of the <b>{testing.toUpperCase()}</b> sensor (as you face {robotName})…
              </p>
            ) : (
              <p className="text-center text-xs text-ink-muted">
                Stand still for a moment so both lights are off, then start a test.
              </p>
            )}
            <div className="flex gap-2">
              <button
                onClick={() => {
                  setTestResult(null);
                  setTesting("left");
                }}
                disabled={!connected || !warm}
                className={secondaryBtn}
              >
                Test left
              </button>
              <button
                onClick={() => {
                  setTestResult(null);
                  setTesting("right");
                }}
                disabled={!connected || !warm}
                className={secondaryBtn}
              >
                Test right
              </button>
              {testing && (
                <button onClick={() => setTesting(null)} className={secondaryBtn}>
                  Cancel
                </button>
              )}
            </div>
            {!warm && connected && (
              <p className="text-xs text-ink-faint">The sensors need about 35 seconds to warm up after power-on.</p>
            )}
            <Message msg={testResult} />
          </div>
        </section>

        {/* Microphone */}
        <section className={`${cardClass} flex flex-col gap-4`}>
          <CardTitle icon={<Mic className="h-4 w-4" />}>Microphone</CardTitle>
          <div className="flex flex-col gap-1.5">
            <SectionLabel>Live level</SectionLabel>
            <MicMeter level={connected ? status?.mic_level : 0} noiseFloor={cfg.noise_floor} />
          </div>
          <div className="flex flex-col gap-2">
            <button onClick={measureNoise} disabled={!connected || noiseBusy} className={`${secondaryBtn} self-start`}>
              {noiseBusy ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Mic className="h-3.5 w-3.5" />}
              Measure background noise
            </button>
            <Message msg={micMsg} />
          </div>
          <div className="flex flex-col gap-1.5">
            <SectionLabel>Mic sensitivity</SectionLabel>
            <DebouncedRange
              value={cfg.mic_gain ?? 8}
              min={1}
              max={32}
              step={1}
              ariaLabel="Mic sensitivity"
              format={(v) => `×${v}`}
              onCommit={(v) => save({ mic_gain: v }, setMicMsg, `Mic sensitivity set to ×${v}`)}
            />
            <p className="text-[11px] text-ink-faint">
              Speak normally from your chair: the bar should reach the yellow zone, not red.
            </p>
          </div>
        </section>

        {/* Speaker */}
        <section className={`${cardClass} flex flex-col gap-4`}>
          <CardTitle icon={<Speaker className="h-4 w-4" />}>Speaker</CardTitle>
          <VolumeControl value={cfg.volume} onCommit={(v) => save({ volume: v }, setSpkMsg, `Volume ${Math.round(v * 100)}%`)} />
          <p className="text-[11px] text-ink-faint">
            Capped at 75% to protect the robot from power dips. If it restarts while talking, lower the volume.
          </p>
          <button onClick={testSpeaker} disabled={!connected || spkBusy} className={`${secondaryBtn} self-start`}>
            {spkBusy ? <LoaderCircle className="h-3.5 w-3.5 animate-spin" /> : <Speaker className="h-3.5 w-3.5" />}
            Test speaker
          </button>
          <Message msg={spkMsg} />
        </section>
      </div>

      {/* Advanced */}
      <section className={cardClass}>
        <button
          onClick={() => setShowAdvanced((v) => !v)}
          className="flex w-full items-center justify-between text-sm font-semibold text-ink-muted"
        >
          <span className="flex items-center gap-1.5">
            <SlidersHorizontal className="h-4 w-4" /> Advanced settings
          </span>
          <ChevronDown className={`h-4 w-4 transition ${showAdvanced ? "rotate-180" : ""}`} />
        </button>
        {showAdvanced && (
          <form onSubmit={saveAdvanced} className="mt-4 flex flex-col gap-4">
            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {ADVANCED.map((a) => (
                <label key={a.key} className="flex flex-col gap-1">
                  <span className="text-xs font-medium text-ink">{a.label}</span>
                  <input
                    type="number"
                    step={a.step}
                    min={a.min}
                    max={a.max}
                    value={adv[a.key] ?? ""}
                    onChange={(e) => setAdv((prev) => ({ ...prev, [a.key]: e.target.value }))}
                    className={inputClass}
                  />
                  <span className="text-[11px] text-ink-faint">{a.help}</span>
                </label>
              ))}
            </div>
            <div className="flex items-center gap-3">
              <button type="submit" disabled={advBusy} className={primaryBtn}>
                {advBusy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
                Save advanced
              </button>
              <Message msg={advMsg} />
            </div>
          </form>
        )}
      </section>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Step 4 — finish
// ---------------------------------------------------------------------------

function FinishStep({
  socket,
  config,
  saveConfig,
  onFinished,
  robotName,
  faces,
}: SetupWizardProps & { faces: FaceEntry[] }) {
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<Msg>(null);
  const cfg = config ?? {};
  const connected = !!socket.status?.connected;

  const items = [
    {
      ok: !!(cfg.elder_name && cfg.robot_name),
      label: "Names set",
      detail: cfg.elder_name ? `${robotName} looks after ${cfg.elder_name}` : "Add the elder's name in step 1",
    },
    {
      ok: connected,
      label: "Robot connected",
      detail: connected ? `On ${socket.status?.port ?? "USB"}` : "Plug in the robot and press Reconnect",
    },
    {
      ok: faces.length > 0,
      label: "Face enrolled",
      detail: faces.length > 0 ? faces.map((f) => f.name).join(", ") : "Teach the robot a face in step 2",
    },
    {
      ok: (cfg.noise_floor ?? 0) > 0,
      label: "Calibrated",
      detail: (cfg.noise_floor ?? 0) > 0 ? "Background noise measured" : "Measure background noise in step 3",
    },
  ];
  const allOk = items.every((i) => i.ok);

  async function finish() {
    setBusy(true);
    setMsg(null);
    try {
      await saveConfig({ setup_complete: true });
      onFinished();
    } catch (err) {
      setMsg({ kind: "error", text: errMsg(err) });
      setBusy(false);
    }
  }

  return (
    <section className={`${cardClass} flex flex-col gap-5`}>
      <CardTitle icon={<CircleCheck className="h-4 w-4" />}>Ready check</CardTitle>
      <ul className="flex flex-col gap-2">
        {items.map((i) => (
          <li key={i.label} className="flex items-center gap-3 rounded-xl border border-line-soft px-3 py-2.5">
            <span
              className={`flex h-7 w-7 items-center justify-center rounded-full ${
                i.ok ? "bg-emerald-600 text-white" : "bg-amber-100 text-amber-800"
              }`}
            >
              {i.ok ? <Check className="h-4 w-4" /> : <TriangleAlert className="h-3.5 w-3.5" />}
            </span>
            <div className="flex-1">
              <p className="text-sm font-medium text-ink">{i.label}</p>
              <p className="text-xs text-ink-muted">{i.detail}</p>
            </div>
            {i.ok ? <Chip tone="good">done</Chip> : <Chip tone="warn">to do</Chip>}
          </li>
        ))}
      </ul>
      {!allOk && (
        <p className="text-xs text-ink-muted">
          You can finish now and come back to the missing steps any time from the Setup tab.
        </p>
      )}
      <div className="flex items-center gap-3">
        <button onClick={finish} disabled={busy} className={primaryBtn}>
          {busy ? <LoaderCircle className="h-4 w-4 animate-spin" /> : <Check className="h-4 w-4" />}
          Finish setup
        </button>
        {cfg.setup_complete && <Chip tone="good">Setup already complete</Chip>}
        <Message msg={msg} />
      </div>
    </section>
  );
}
