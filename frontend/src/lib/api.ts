export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

/** Shown when the backend does not answer. The public demo server is stopped between demos. */
export const OFFLINE_MESSAGE =
  "The demo server is offline right now. It runs during scheduled demos; please try again later.";

/**
 * How long a short request may wait. A stopped server does not refuse the connection, it just never
 * answers, so without a limit the browser would wait a minute or more before giving up.
 */
const SHORT_TIMEOUT_MS = 10_000;

/** True for an error that means the backend could not be reached or did not answer in time. */
export function isOffline(err: unknown): boolean {
  // fetch throws a TypeError when it cannot connect, and a TimeoutError when its time limit runs out
  return err instanceof TypeError || (err instanceof DOMException && err.name === "TimeoutError");
}

export type Product = {
  parent_asin: string;
  title: string;
  review_count: number;
};

export type Review = {
  review_id: string;
  parent_asin: string;
  rating: number;
  title: string;
  body: string;
  reviewed_at: string;
  verified_purchase: boolean;
  helpful_vote: number;
};

/** One step the agent started or finished. A finished step repeats the number of its start. */
export type Progress = {
  step: number;
  message: string;
  done: boolean;
  ok: boolean;
};

export type Status =
  | "answered"
  | "partial"
  | "not_enough_evidence"
  | "needs_choice"
  | "not_found"
  | "timed_out"
  | "failed";

export type ProductRef = { parent_asin: string; title: string };

/** The counts behind one complaint rate. */
export type AspectCounts = {
  parent_asin: string;
  aspect: string;
  negative: number;
  mentioned: number;
  labeled_reviews: number;
  total_reviews: number;
  complaint_rate: number | null;
  status: "ok" | "partial_coverage" | "insufficient_data";
};

/** The part of a cited review that the agent read; char_start and char_end locate it in the review. */
export type Excerpt = {
  review_id: string;
  parent_asin: string;
  rating: number;
  title: string;
  chunk_text: string;
  char_start: number;
  char_end: number;
};

export type ChatResult = {
  request_id: string;
  status: Status;
  answer: string;
  products: ProductRef[];
  candidates: ProductRef[];
  counts: AspectCounts[];
  citations: Excerpt[];
  model_calls: number;
  tool_calls: number;
  run: { model: string; snapshot_id: string; label_version: string };
};

export type ChatEvent =
  | { event: "started"; data: { request_id: string } }
  | { event: "progress"; data: Progress }
  | { event: "result"; data: ChatResult }
  | { event: "error"; data: { request_id: string; message: string } };

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, { signal: AbortSignal.timeout(SHORT_TIMEOUT_MS), ...init });
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${response.status})`);
  }
  return response.json();
}

export function fetchProducts(): Promise<Product[]> {
  return request("/products");
}

export async function fetchReview(reviewId: string): Promise<Review | null> {
  const response = await fetch(`${API_BASE_URL}/reviews/${encodeURIComponent(reviewId)}`, {
    signal: AbortSignal.timeout(SHORT_TIMEOUT_MS),
  });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

/** Split a server-sent event stream into events. Comment lines such as ": ping" are skipped. */
export function parseEvents(text: string): { events: ChatEvent[]; rest: string } {
  const blocks = text.replace(/\r\n/g, "\n").split("\n\n");
  const rest = blocks.pop() ?? ""; // not complete yet
  const events: ChatEvent[] = [];
  for (const block of blocks) {
    let name = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) name = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
    }
    if (data.length > 0) events.push({ event: name, data: JSON.parse(data.join("\n")) } as ChatEvent);
  }
  return { events, rest };
}

/** Start a conversation for this tab. With `previousToken`, the conversation the tab had before is deleted. */
export async function createSession(previousToken: string | null): Promise<string> {
  const body = await request<{ session_token: string }>("/sessions", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ previous_token: previousToken }),
  });
  return body.session_token;
}

/** Ask a question of the conversation and call `onEvent` for each event as it arrives. */
export function streamChat(
  sessionToken: string,
  question: string,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
) {
  return streamEvents("/chat", { session_token: sessionToken, question }, onEvent, signal);
}

/** Answer the question that listed the candidates, for the one the user clicked. */
export function streamChoice(
  sessionToken: string,
  requestId: string,
  parentAsin: string,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
) {
  const body = { session_token: sessionToken, request_id: requestId, parent_asin: parentAsin };
  return streamEvents("/chat/choice", body, onEvent, signal);
}

/**
 * Resolves when the stream ends. Rejects if the backend cannot be reached or refuses the request
 * (an ended conversation, a choice already handled or expired), with the backend's message.
 */
async function streamEvents(
  path: string,
  body: object,
  onEvent: (event: ChatEvent) => void,
  signal?: AbortSignal,
) {
  // The answer may take a while, but the response starts at once: the time limit ends when it does.
  const connecting = new AbortController();
  const timer = setTimeout(
    () => connecting.abort(new DOMException("The backend did not answer.", "TimeoutError")),
    SHORT_TIMEOUT_MS,
  );
  const response = await fetch(`${API_BASE_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: signal ? AbortSignal.any([signal, connecting.signal]) : connecting.signal,
  }).finally(() => clearTimeout(timer));
  if (!response.ok || !response.body) {
    const detail = await response.json().then((json) => json?.detail).catch(() => null);
    if (typeof detail === "string") throw new Error(detail);
    throw new Error(
      response.status === 422 ? "Please write a question of 3 to 500 characters." : `Request failed (${response.status}).`,
    );
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const { events, rest } = parseEvents(buffer + value);
    buffer = rest;
    events.forEach(onEvent);
  }
}

const ENTITIES: Record<string, string> = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };

/** Review text is stored verbatim from Amazon: show `<br />` as line breaks and decode entities, never render it as HTML. */
export function reviewText(text: string): string {
  return text.replace(/<br\s*\/?>/gi, "\n").replace(/&(amp|lt|gt|quot|#39);/g, (entity) => ENTITIES[entity]);
}
