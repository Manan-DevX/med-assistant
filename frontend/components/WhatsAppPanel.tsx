"use client";

import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, LogOut, MessageCircle, RefreshCw } from "lucide-react";
import { apiFetch } from "@/lib/api";

interface WhatsAppGroup {
  id: string;
  name: string;
  size?: number;
}

interface WhatsAppStatus {
  state: "bridge_offline" | "starting" | "qr" | "connected" | "disconnected";
  qr: string | null;
  me: { id: string; name: string } | null;
  group: { id: string; name: string } | null;
  includeOwn: boolean;
}

export function WhatsAppPanel() {
  const [status, setStatus] = useState<WhatsAppStatus | null>(null);
  const [groups, setGroups] = useState<WhatsAppGroup[]>([]);
  const [choice, setChoice] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setStatus(await apiFetch<WhatsAppStatus>("/api/whatsapp/status"));
    } catch {
      setStatus(null);
    }
  }, []);

  const state = status?.state;

  // Poll quickly while waiting for the QR scan, slowly once linked.
  useEffect(() => {
    const first = setTimeout(refresh, 0);
    const id = setInterval(refresh, state === "connected" ? 10000 : 3000);
    return () => {
      clearTimeout(first);
      clearInterval(id);
    };
  }, [refresh, state]);

  useEffect(() => {
    if (state !== "connected") return;
    let cancelled = false;
    apiFetch<WhatsAppGroup[]>("/api/whatsapp/groups")
      .then((g) => {
        if (!cancelled) setGroups(g);
      })
      .catch((err) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Could not load your groups");
      });
    return () => {
      cancelled = true;
    };
  }, [state]);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError(null);
    try {
      await action();
      await refresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  }

  const chooseGroup = () => {
    const g = groups.find((x) => x.id === choice);
    if (!g) return;
    return run(() => apiFetch("/api/whatsapp/group", { method: "PUT", body: { id: g.id, name: g.name } }));
  };
  const stopWatching = () => run(() => apiFetch("/api/whatsapp/group", { method: "PUT", body: { id: null } }));
  const unlink = () => run(() => apiFetch("/api/whatsapp/logout", { method: "POST" }));
  const setIncludeOwn = (includeOwn: boolean) =>
    run(() => apiFetch("/api/whatsapp/options", { method: "PUT", body: { includeOwn } }));

  return (
    <section className="flex flex-col gap-4 rounded-3xl border border-line bg-surface p-5 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="flex items-center gap-2 text-base font-semibold text-ink">
            <MessageCircle className="h-4 w-4 text-accent" />
            Family WhatsApp group
          </h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Sunny reads new messages from the family group out loud when your family member is in front of it.
          </p>
        </div>
        {state === "connected" && (
          <button
            type="button"
            onClick={unlink}
            disabled={busy}
            className="flex items-center gap-1.5 rounded-xl border border-line bg-cream px-3 py-1.5 text-xs font-medium text-ink hover:border-accent disabled:opacity-50"
          >
            <LogOut className="h-3.5 w-3.5" /> Unlink WhatsApp
          </button>
        )}
      </div>

      {error && <p className="text-sm text-red-700">{error}</p>}

      {(!status || state === "bridge_offline") && (
        <p className="rounded-2xl border border-line bg-cream/40 p-3 text-sm text-ink-muted">
          The WhatsApp bridge isn&apos;t running. Start everything with <span className="font-mono">start.bat</span>, then
          come back here.
        </p>
      )}

      {(state === "starting" || state === "disconnected") && (
        <p className="flex items-center gap-2 text-sm text-ink-muted">
          <RefreshCw className="h-4 w-4 animate-spin" /> Connecting to WhatsApp…
        </p>
      )}

      {state === "qr" && status?.qr && (
        <div className="flex flex-wrap items-center gap-5">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src={status.qr} alt="WhatsApp QR code" className="h-56 w-56 rounded-2xl border border-line bg-white p-2" />
          <ol className="flex max-w-sm list-decimal flex-col gap-1.5 pl-5 text-sm text-ink-muted">
            <li>Open WhatsApp on a phone that is in the family group.</li>
            <li>
              Tap <span className="font-medium text-ink">Settings → Linked devices → Link a device</span>.
            </li>
            <li>Point the phone at this code.</li>
            <li className="text-xs text-ink-faint">The code refreshes by itself every few seconds.</li>
          </ol>
        </div>
      )}

      {state === "connected" && (
        <div className="flex flex-col gap-4">
          <p className="flex items-center gap-2 text-sm text-ink">
            <CheckCircle2 className="h-4 w-4 text-emerald-600" />
            Linked{status?.me?.name ? ` as ${status.me.name}` : ""}.
            {status?.group ? (
              <span>
                Sunny is reading <span className="font-semibold">{status.group.name}</span>.
              </span>
            ) : (
              <span className="text-ink-muted">Now choose the family group.</span>
            )}
          </p>

          <div className="flex flex-wrap items-center gap-2">
            <select
              value={choice}
              onChange={(e) => setChoice(e.target.value)}
              className="min-w-56 flex-1 rounded-xl border border-line bg-cream px-3 py-2 text-sm text-ink outline-none focus:border-accent"
            >
              <option value="">{groups.length ? "Choose a group…" : "Loading your groups…"}</option>
              {groups.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.name}
                  {g.size ? ` (${g.size} people)` : ""}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={chooseGroup}
              disabled={busy || !choice}
              className="rounded-xl bg-accent px-4 py-2 text-sm font-semibold text-white hover:bg-accent-hover disabled:opacity-50"
            >
              {status?.group ? "Switch group" : "Read this group"}
            </button>
            {status?.group && (
              <button
                type="button"
                onClick={stopWatching}
                disabled={busy}
                className="rounded-xl border border-line px-3 py-2 text-sm text-ink-muted hover:bg-cream-soft disabled:opacity-50"
              >
                Stop reading
              </button>
            )}
          </div>

          <label className="flex items-start gap-2 text-xs text-ink-muted">
            <input
              type="checkbox"
              checked={status?.includeOwn ?? false}
              onChange={(e) => setIncludeOwn(e.target.checked)}
              disabled={busy}
              className="mt-0.5 accent-[var(--color-accent)]"
            />
            <span>
              Also read messages sent from the linked phone. Leave this off if the linked phone belongs to the person
              Sunny looks after.
            </span>
          </label>

          <p className="text-xs text-ink-faint">
            Text is read aloud, voice notes are played, photos are described. If several messages arrive while nobody
            is in front of Sunny, it gives one short catch-up. Messages are sent to Google Gemini to be spoken, so let
            the family know.
          </p>
        </div>
      )}
    </section>
  );
}
