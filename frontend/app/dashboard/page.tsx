"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { HeartHandshake, LogOut, Radio, RefreshCw, Sparkles } from "lucide-react";
import Link from "next/link";
import { clearToken, getToken } from "@/lib/api";
import { connectRobot, getRobotConfig, updateRobotConfig } from "@/lib/robotApi";
import { useDashboardSocket } from "@/lib/useDashboardSocket";
import { RobotConfig } from "@/lib/types";
import { MedicationsPanel } from "@/components/MedicationsPanel";
import { MessagesPanel } from "@/components/MessagesPanel";
import { LogsPanel } from "@/components/LogsPanel";
import { RobotPanel } from "@/components/RobotPanel";
import { SetupWizard } from "@/components/SetupWizard";

type Tab = "robot" | "setup" | "medications" | "messages" | "logs";

export default function DashboardPage() {
  const router = useRouter();
  const [ready, setReady] = useState(false);
  const [caregiverName, setCaregiverName] = useState("");
  const [storedElderName, setStoredElderName] = useState("");

  useEffect(() => {
    if (!getToken()) {
      router.replace("/login");
      return;
    }
    setCaregiverName(window.localStorage.getItem("ec_caregiver_name") ?? "");
    setStoredElderName(window.localStorage.getItem("ec_elder_name") ?? "");
    setReady(true);
  }, [router]);

  if (!ready) return null;

  return <Dashboard caregiverName={caregiverName} storedElderName={storedElderName} />;
}

function Dashboard({ caregiverName, storedElderName }: { caregiverName: string; storedElderName: string }) {
  const router = useRouter();
  const socket = useDashboardSocket();
  const { status, statusError, refreshStatus } = socket;

  // null = not chosen by the user yet; we pick Robot or Setup from config.setup_complete.
  const [tab, setTab] = useState<Tab | null>(null);
  const [config, setConfig] = useState<Partial<RobotConfig> | null>(null);
  const [configLoaded, setConfigLoaded] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const bannerTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const loadConfig = useCallback(async () => {
    try {
      const c = await getRobotConfig();
      setConfig(c);
    } catch {
      // backend may be down; status.config is used as a fallback below
    } finally {
      setConfigLoaded(true);
    }
  }, []);

  useEffect(() => {
    loadConfig();
    return () => {
      if (bannerTimer.current) clearTimeout(bannerTimer.current);
    };
  }, [loadConfig]);

  // If the first config fetch failed (backend was down), retry once the server answers.
  const serverUp = !!status;
  useEffect(() => {
    if (serverUp && !config) loadConfig();
  }, [serverUp, config, loadConfig]);

  const saveConfig = useCallback(async (patch: Partial<RobotConfig>) => {
    const res = (await updateRobotConfig(patch)) as unknown;
    let full: Partial<RobotConfig> | null = null;
    if (res && typeof res === "object" && !Array.isArray(res)) {
      const r = res as Record<string, unknown>;
      full = (r.config && typeof r.config === "object" ? r.config : r) as Partial<RobotConfig>;
    }
    setConfig((prev) => ({ ...(prev ?? {}), ...patch, ...(full ?? {}) }));
    return res;
  }, []);

  const patchLocalConfig = useCallback((patch: Partial<RobotConfig>) => {
    setConfig((prev) => ({ ...(prev ?? {}), ...patch }));
  }, []);

  function flash(text: string) {
    setBanner(text);
    if (bannerTimer.current) clearTimeout(bannerTimer.current);
    bannerTimer.current = setTimeout(() => setBanner(null), 5000);
  }

  async function reconnect() {
    setReconnecting(true);
    try {
      await connectRobot("auto");
      await refreshStatus();
    } catch (err) {
      flash(err instanceof Error ? err.message : "Couldn't connect to the robot");
    } finally {
      setReconnecting(false);
    }
  }

  function logout() {
    clearToken();
    router.push("/login");
  }

  const effectiveConfig: Partial<RobotConfig> | null = config ?? status?.config ?? null;
  const setupComplete = effectiveConfig?.setup_complete;
  const robotName = effectiveConfig?.robot_name || "Sunny";
  const elderName = effectiveConfig?.elder_name || storedElderName;

  const activeTab: Tab = tab ?? (configLoaded && effectiveConfig && setupComplete === false ? "setup" : "robot");

  const tabs: { key: Tab; label: string }[] = [
    { key: "robot", label: "Robot" },
    { key: "setup", label: "Setup" },
    { key: "medications", label: "Medications" },
    { key: "messages", label: "Family messages" },
    { key: "logs", label: "Logs" },
  ];

  // Connection pill
  let pill: { dot: string; text: string; cls: string };
  if (!status && statusError) {
    pill = { dot: "bg-red-500", text: "Server unreachable", cls: "border-red-200 bg-red-50 text-red-800" };
  } else if (!status) {
    pill = { dot: "bg-ink-faint animate-pulse", text: "Checking…", cls: "border-line bg-surface text-ink-muted" };
  } else if (status.connected) {
    pill = {
      dot: "bg-emerald-500",
      text: `${robotName} connected${status.port ? ` · ${status.port}` : ""}`,
      cls: "border-emerald-200 bg-emerald-50 text-emerald-800",
    };
  } else {
    pill = { dot: "bg-amber-500", text: `${robotName} offline`, cls: "border-amber-200 bg-amber-50 text-amber-800" };
  }

  return (
    <main className="mx-auto flex w-full max-w-6xl flex-1 flex-col gap-6 px-6 py-10">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex items-center gap-2 text-ink">
          <HeartHandshake className="h-6 w-6 text-accent" />
          <div>
            <h1 className="font-serif text-lg font-medium">ElderCompanion — Family dashboard</h1>
            <p className="text-xs text-ink-muted">
              {caregiverName ? `${caregiverName} · ` : ""}Caring for {elderName || "your family member"}
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <span
            className={`flex items-center gap-2 rounded-full border px-3 py-1 text-xs font-medium ${pill.cls}`}
            title={socket.socketState === "open" ? "Live updates connected" : "Live updates reconnecting"}
          >
            <span className={`h-2 w-2 rounded-full ${pill.dot}`} />
            {pill.text}
          </span>
          {status && !status.connected && (
            <button
              onClick={reconnect}
              disabled={reconnecting}
              className="flex items-center gap-1 rounded-lg border border-line px-2.5 py-1.5 text-xs text-ink-muted hover:bg-cream-soft disabled:opacity-60"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${reconnecting ? "animate-spin" : ""}`} />
              {reconnecting ? "Connecting…" : "Reconnect"}
            </button>
          )}
          <Link href="/companion" className="flex items-center gap-1 text-xs text-ink-muted hover:text-accent">
            <Radio className="h-3.5 w-3.5" /> Companion view
          </Link>
          <button
            onClick={logout}
            className="flex items-center gap-1 rounded-lg border border-line px-3 py-1.5 text-xs text-ink-muted hover:bg-cream-soft"
          >
            <LogOut className="h-3.5 w-3.5" /> Log out
          </button>
        </div>
      </div>

      {banner && (
        <div className="rounded-2xl border border-red-200 bg-red-50 px-4 py-2.5 text-sm text-red-800">{banner}</div>
      )}

      {setupComplete === false && activeTab !== "setup" && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-accent/30 bg-accent-soft/50 px-4 py-3">
          <p className="flex items-center gap-2 text-sm text-ink">
            <Sparkles className="h-4 w-4 text-accent" />
            {robotName} isn&apos;t fully set up yet — a few minutes of setup makes reminders and greetings work best.
          </p>
          <button
            onClick={() => setTab("setup")}
            className="rounded-xl bg-accent px-3 py-1.5 text-xs font-semibold text-white hover:bg-accent-hover"
          >
            Continue setup
          </button>
        </div>
      )}

      {setupComplete === false && activeTab === "setup" && (
        <div className="flex items-start gap-3 rounded-2xl border border-line bg-surface px-4 py-3">
          <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-accent" />
          <p className="text-sm text-ink-muted">
            Welcome! Let&apos;s get {robotName} ready for {elderName || "your family member"}. Go through the four
            steps below — each one saves on its own.
          </p>
        </div>
      )}

      <div className="flex gap-2 overflow-x-auto border-b border-line">
        {tabs.map((t) => (
          <button
            key={t.key}
            onClick={() => setTab(t.key)}
            className={`whitespace-nowrap px-4 py-2 text-sm font-medium transition ${
              activeTab === t.key ? "border-b-2 border-accent text-ink" : "text-ink-faint hover:text-ink-muted"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {activeTab === "robot" && (
        <RobotPanel
          socket={socket}
          config={effectiveConfig}
          saveConfig={saveConfig}
          elderName={elderName}
          robotName={robotName}
          onReconnect={reconnect}
          reconnecting={reconnecting}
        />
      )}
      {activeTab === "setup" && (
        <SetupWizard
          socket={socket}
          config={effectiveConfig}
          saveConfig={saveConfig}
          patchLocalConfig={patchLocalConfig}
          elderName={elderName}
          robotName={robotName}
          onFinished={() => setTab("robot")}
          onReconnect={reconnect}
          reconnecting={reconnecting}
        />
      )}
      {activeTab === "medications" && <MedicationsPanel />}
      {activeTab === "messages" && <MessagesPanel />}
      {activeTab === "logs" && <LogsPanel />}
    </main>
  );
}
