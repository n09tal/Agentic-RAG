"use client";

import { useEffect, useState } from "react";

import { API_BASE_URL, OFFLINE_MESSAGE } from "@/lib/api";

type Status = "checking" | "ready" | "not_ready" | "offline";

const MESSAGES: Record<Status, string> = {
  checking: "Checking backend…",
  ready: "Backend is ready. Database connected.",
  not_ready: "Backend is running, but the database is unreachable.",
  offline: OFFLINE_MESSAGE,
};

const COLORS: Record<Status, string> = {
  checking: "bg-zinc-400",
  ready: "bg-green-500",
  not_ready: "bg-amber-500",
  offline: "bg-red-500",
};

/** A stopped server never answers, so the check gives up after a few seconds. */
const CHECK_TIMEOUT_MS = 8_000;

export function BackendStatus() {
  const [status, setStatus] = useState<Status>("checking");

  useEffect(() => {
    fetch(`${API_BASE_URL}/ready`, { signal: AbortSignal.timeout(CHECK_TIMEOUT_MS) })
      .then((response) => setStatus(response.ok ? "ready" : "not_ready"))
      .catch(() => setStatus("offline"));
  }, []);

  return (
    <p className="flex items-center gap-2 text-sm" title={API_BASE_URL}>
      <span className={`h-2.5 w-2.5 shrink-0 rounded-full ${COLORS[status]}`} />
      {MESSAGES[status]}
    </p>
  );
}
