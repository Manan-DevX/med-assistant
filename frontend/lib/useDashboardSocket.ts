"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { dashboardWsUrl, getRobotStatus } from "./robotApi";
import { DashboardEvent, EnrollProgressEvent, FaceEvent, RobotStatus } from "./types";

export type DashboardSocketState = "connecting" | "open" | "closed";

export type FeedKind = "transcript" | "reply" | "wake" | "reminder_due" | "reminder_result" | "log";

export interface FeedItem {
  id: number;
  at: number;
  kind: FeedKind;
  text: string;
  /** Speaker / level / status etc., depending on kind. */
  meta?: string | null;
}

const FEED_CAP = 80;
const POLL_MS = 4000;

function describe(ev: DashboardEvent): Omit<FeedItem, "id" | "at"> | null {
  switch (ev.type) {
    case "transcript":
      return { kind: "transcript", text: ev.text, meta: ev.person };
    case "reply":
      return { kind: "reply", text: ev.text, meta: ev.expression };
    case "wake":
      return { kind: "wake", text: ev.phrase };
    case "reminder_due":
      return {
        kind: "reminder_due",
        text: `${ev.medication_name}${ev.dosage ? ` (${ev.dosage})` : ""}`,
        meta: String(ev.attempt ?? 1),
      };
    case "reminder_result":
      return { kind: "reminder_result", text: ev.status, meta: ev.by };
    case "log":
      return { kind: "log", text: ev.msg, meta: ev.level };
    default:
      return null;
  }
}

/**
 * Live connection to the backend's /ws/dashboard. Keeps the latest RobotStatus,
 * a capped newest-first feed, the latest face + enroll progress events.
 * Falls back to polling GET /api/robot/status while the socket is down.
 */
export function useDashboardSocket(onEvent?: (event: DashboardEvent) => void) {
  const [socketState, setSocketState] = useState<DashboardSocketState>("connecting");
  const [status, setStatus] = useState<RobotStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [feed, setFeed] = useState<FeedItem[]>([]);
  const [enroll, setEnroll] = useState<EnrollProgressEvent | null>(null);
  const [face, setFace] = useState<FaceEvent | null>(null);

  const onEventRef = useRef(onEvent);
  const nextId = useRef(1);

  useEffect(() => {
    onEventRef.current = onEvent;
  });

  const refreshStatus = useCallback(async () => {
    try {
      const s = await getRobotStatus();
      setStatus(s);
      setStatusError(null);
      return s;
    } catch (err) {
      setStatusError(err instanceof Error ? err.message : "Can't reach the server");
      return null;
    }
  }, []);

  // WebSocket with auto-reconnect.
  useEffect(() => {
    let socket: WebSocket | null = null;
    let retryTimer: ReturnType<typeof setTimeout> | null = null;
    let cancelled = false;
    let attempt = 0;

    function handle(ev: DashboardEvent) {
      if (ev.type === "robot_state") {
        if (ev.status) {
          setStatus(ev.status);
          setStatusError(null);
        }
      } else if (ev.type === "enroll_progress") {
        setEnroll(ev);
      } else if (ev.type === "face") {
        setFace(ev);
      } else if (ev.type === "reminder_due") {
        setStatus((prev) =>
          prev
            ? {
                ...prev,
                pending_reminder: {
                  event_id: ev.event_id,
                  medication_name: ev.medication_name,
                  dosage: ev.dosage,
                  attempt: ev.attempt,
                },
              }
            : prev,
        );
      } else if (ev.type === "reminder_result") {
        setStatus((prev) =>
          prev && prev.pending_reminder?.event_id === ev.event_id
            ? { ...prev, pending_reminder: null }
            : prev,
        );
      }

      const item = describe(ev);
      if (item) {
        const id = nextId.current++;
        setFeed((prev) => [{ ...item, id, at: Date.now() }, ...prev].slice(0, FEED_CAP));
      }
      onEventRef.current?.(ev);
    }

    function connect() {
      if (cancelled) return;
      setSocketState("connecting");
      try {
        socket = new WebSocket(dashboardWsUrl());
      } catch {
        scheduleRetry();
        return;
      }
      socket.onopen = () => {
        attempt = 0;
        setSocketState("open");
      };
      socket.onclose = () => {
        setSocketState("closed");
        scheduleRetry();
      };
      socket.onerror = () => socket?.close();
      socket.onmessage = (msg) => {
        try {
          const data = JSON.parse(msg.data) as DashboardEvent;
          if (data && typeof data === "object" && "type" in data) handle(data);
        } catch {
          // ignore malformed events
        }
      };
    }

    function scheduleRetry() {
      if (cancelled) return;
      if (retryTimer) clearTimeout(retryTimer);
      const delay = Math.min(8000, 1000 * 2 ** Math.min(attempt, 3));
      attempt += 1;
      retryTimer = setTimeout(connect, delay);
    }

    connect();

    return () => {
      cancelled = true;
      if (retryTimer) clearTimeout(retryTimer);
      if (socket) {
        socket.onclose = null;
        socket.onerror = null;
        socket.onmessage = null;
        socket.close();
      }
    };
  }, []);

  // REST fallback: initial load, and polling while the socket is not open.
  useEffect(() => {
    refreshStatus();
    if (socketState === "open") return;
    const timer = setInterval(refreshStatus, POLL_MS);
    return () => clearInterval(timer);
  }, [socketState, refreshStatus]);

  const clearFeed = useCallback(() => setFeed([]), []);

  return { socketState, status, statusError, feed, enroll, face, refreshStatus, clearFeed };
}

export type DashboardSocket = ReturnType<typeof useDashboardSocket>;
