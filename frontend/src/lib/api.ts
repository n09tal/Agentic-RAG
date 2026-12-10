export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

export type Product = {
  parent_asin: string;
  title: string;
  review_count: number;
};

export type ReviewHit = {
  chunk_id: string;
  review_id: string;
  rating: number;
  title: string;
  char_start: number;
  char_end: number;
  chunk_text: string;
  similarity: number;
};

export type RunInfo = {
  model: string;
  embedding_model: string;
  top_k: number;
  snapshot_id: string;
};

export type Answer = {
  answer: string;
  cited_review_ids: string[];
  sources: ReviewHit[];
  run: RunInfo;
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, init);
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (${response.status})`);
  }
  return response.json();
}

export function fetchProducts(): Promise<Product[]> {
  return request("/products");
}

export function askQuestion(question: string, parentAsin: string): Promise<Answer> {
  return request("/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, parent_asin: parentAsin }),
  });
}

export async function fetchReview(reviewId: string): Promise<Review | null> {
  const response = await fetch(`${API_BASE_URL}/reviews/${encodeURIComponent(reviewId)}`);
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`Request failed (${response.status})`);
  return response.json();
}

const ENTITIES: Record<string, string> = { "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" };

/** Review text is stored verbatim from Amazon: show `<br />` as line breaks and decode entities, never render it as HTML. */
export function reviewText(text: string): string {
  return text.replace(/<br\s*\/?>/gi, "\n").replace(/&(amp|lt|gt|quot|#39);/g, (entity) => ENTITIES[entity]);
}