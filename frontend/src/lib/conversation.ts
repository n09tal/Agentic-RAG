import type { Phase } from "@/components/progress-steps";
import type { ChatResult, ProductRef, Progress } from "@/lib/api";

/** One question of the conversation, or one click on a candidate, with everything the page showed for it. */
export type Turn = {
  id: number;
  question: string;
  choice: ProductRef | null; // the candidate this turn answers the question for
  phase: Phase;
  steps: Progress[];
  result: ChatResult | null;
  error: string;
  picked: string | null; // the candidate clicked in this turn's answer
};

export const INTERRUPTED = "The connection was lost before the analysis finished. Please try again.";

// sessionStorage belongs to one browser tab: another tab or visitor starts its own conversation,
// and a refresh of the same tab continues it.
const TOKEN_KEY = "agentic-rag.session";
const TURNS_KEY = "agentic-rag.turns";

export function loadToken(): string | null {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null; // storage is turned off in this browser
  }
}

export function saveToken(token: string | null) {
  try {
    if (token === null) sessionStorage.removeItem(TOKEN_KEY);
    else sessionStorage.setItem(TOKEN_KEY, token);
  } catch {
    // without storage the conversation ends with the page
  }
}

export function loadTurns(): Turn[] {
  try {
    const turns: Turn[] = JSON.parse(sessionStorage.getItem(TURNS_KEY) ?? "[]");
    // A refresh stopped any run that was still going.
    return turns.map((turn) =>
      turn.phase === "running" ? { ...turn, phase: "interrupted", error: INTERRUPTED } : turn,
    );
  } catch {
    return [];
  }
}

export function saveTurns(turns: Turn[]) {
  try {
    sessionStorage.setItem(TURNS_KEY, JSON.stringify(turns));
  } catch {
    // too large or no storage: a refresh will show an empty page, the backend still has the conversation
  }
}
