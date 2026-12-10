import Link from "next/link";

import { type Answer, type ReviewHit, reviewText } from "@/lib/api";

const CITATION = /\[(r_[0-9a-f]+)\]/g;

function originalReviewHref(hit: ReviewHit) {
  return `/reviews/${hit.review_id}?start=${hit.char_start}&end=${hit.char_end}`;
}

/** Turn each [r_...] in the answer into a numbered link to its excerpt below. */
function AnswerText({ answer, cited }: { answer: string; cited: string[] }) {
  const parts = answer.split(CITATION);
  return (
    <p className="leading-7">
      {parts.map((part, i) =>
        i % 2 === 0 ? (
          part
        ) : (
          <a key={i} href={`#${part}`} className="mx-0.5 text-sm text-blue-600 hover:underline">
            [{cited.indexOf(part) + 1}]
          </a>
        ),
      )}
    </p>
  );
}

/** How this answer was produced, so it can be reproduced. */
function RunNote({ answer }: { answer: Answer }) {
  const { run } = answer;
  return (
    <p className="text-xs text-zinc-500">
      Model {run.model} · top {run.top_k} excerpts by {run.embedding_model} · data snapshot {run.snapshot_id}
    </p>
  );
}

export function AnswerView({ answer }: { answer: Answer }) {
  const cited = answer.cited_review_ids;
  if (cited.length === 0) {
    return (
      <div className="flex flex-col gap-2">
        <p className="text-zinc-600 dark:text-zinc-400">{answer.answer}</p>
        <RunNote answer={answer} />
      </div>
    );
  }
  const citedHits = cited.map((id) => answer.sources.find((hit) => hit.review_id === id)!);

  return (
    <div className="flex flex-col gap-6">
      <AnswerText answer={answer.answer} cited={cited} />
      <div className="flex flex-col gap-3">
        <h2 className="text-sm font-semibold">
          Cited reviews (from the {answer.sources.length} most relevant review excerpts, not all reviews)
        </h2>
        <ol className="flex flex-col gap-3">
          {citedHits.map((hit, i) => (
            <li
              key={hit.review_id}
              id={hit.review_id}
              className="rounded-md border border-zinc-200 p-3 text-sm dark:border-zinc-800"
            >
              <p className="mb-1 text-zinc-500">
                [{i + 1}] {"★".repeat(hit.rating)} · {hit.title}
              </p>
              <blockquote className="whitespace-pre-line">“{reviewText(hit.chunk_text)}”</blockquote>
              <Link href={originalReviewHref(hit)} className="mt-2 inline-block text-blue-600 hover:underline">
                View original review
              </Link>
            </li>
          ))}
        </ol>
      </div>
      <RunNote answer={answer} />
    </div>
  );
}