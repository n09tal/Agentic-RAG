import Link from "next/link";

import { type AspectCounts, type ChatResult, type Excerpt, type ProductRef, reviewText } from "@/lib/api";

const CITATION = /\[(r_[0-9a-f]+)\]/g;

function aspectName(aspect: string) {
  return aspect.replace(/_/g, " ");
}

function percent(rate: number | null) {
  return rate === null ? "no rate" : `${(rate * 100).toFixed(1)}%`;
}

/** Turn each [r_...] in the answer into a numbered link to its excerpt below. */
function AnswerText({ answer, cited, anchor }: { answer: string; cited: string[]; anchor: string }) {
  const parts = answer.split(CITATION);
  return (
    <p className="whitespace-pre-line leading-7">
      {parts.map((part, i) =>
        i % 2 === 0 ? (
          part
        ) : (
          <a key={i} href={`#${anchor}-${part}`} className="mx-0.5 text-sm text-blue-600 hover:underline">
            [{cited.indexOf(part) + 1}]
          </a>
        ),
      )}
    </p>
  );
}

/** The numerator and denominator of every rate, so a reader can check the percentages in the answer. */
function CountsTable({ counts, titles }: { counts: AspectCounts[]; titles: Map<string, string> }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="text-sm font-semibold">Review counts</h2>
      <table className="w-full table-fixed text-left text-sm">
        <thead className="text-zinc-500">
          <tr>
            <th className="w-1/2 pb-1 font-normal">Product</th>
            <th className="pb-1 font-normal">Complaints about</th>
            <th className="pb-1 font-normal">Rate</th>
          </tr>
        </thead>
        <tbody>
          {counts.map((row) => (
            <tr key={`${row.parent_asin}-${row.aspect}`} className="border-t border-zinc-200 dark:border-zinc-800">
              <td className="truncate py-1 pr-2" title={titles.get(row.parent_asin)}>
                {titles.get(row.parent_asin) ?? row.parent_asin}
              </td>
              <td className="py-1">
                {aspectName(row.aspect)}: {row.negative} of {row.labeled_reviews} labeled reviews
                <span className="block text-xs text-zinc-500">
                  {row.mentioned} mention it
                  {row.labeled_reviews < row.total_reviews && `; ${row.total_reviews} reviews in total`}
                </span>
              </td>
              <td className="py-1">{percent(row.complaint_rate)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-xs text-zinc-500">
        Rate = reviews that complain about the aspect ÷ all labeled English reviews of the product. Counted in the
        database from review labels, not estimated by the model.
      </p>
    </section>
  );
}

function CitedReviews({
  citations,
  titles,
  anchor,
}: {
  citations: Excerpt[];
  titles: Map<string, string>;
  anchor: string; // keeps the links of one answer apart from another answer citing the same review
}) {
  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-sm font-semibold">Cited reviews</h2>
      <ol className="flex flex-col gap-3">
        {citations.map((excerpt, i) => (
          <li
            key={excerpt.review_id}
            id={`${anchor}-${excerpt.review_id}`}
            className="rounded-md border border-zinc-200 p-3 text-sm dark:border-zinc-800"
          >
            <p className="mb-1 truncate text-zinc-500" title={titles.get(excerpt.parent_asin)}>
              [{i + 1}] {"★".repeat(excerpt.rating)} · {reviewText(excerpt.title)} ·{" "}
              {titles.get(excerpt.parent_asin) ?? excerpt.parent_asin}
            </p>
            <blockquote className="whitespace-pre-line">“{reviewText(excerpt.chunk_text)}”</blockquote>
            <Link
              href={`/reviews/${excerpt.review_id}?start=${excerpt.char_start}&end=${excerpt.char_end}`}
              className="mt-2 inline-block text-blue-600 hover:underline"
            >
              View original review
            </Link>
          </li>
        ))}
      </ol>
    </section>
  );
}

/** How this answer was produced, so it can be found in the server log and reproduced. */
function RunNote({ result }: { result: ChatResult }) {
  const { run } = result;
  return (
    <p className="text-xs text-zinc-500">
      Model {run.model} · {result.model_calls} model calls, {result.tool_calls} tool calls · data snapshot{" "}
      {run.snapshot_id} · labels {run.label_version} · request {result.request_id}
    </p>
  );
}

/** One button per candidate. A click answers the original question for that product; one click per answer. */
function Candidates({
  candidates,
  picked,
  onChoose,
}: {
  candidates: ProductRef[];
  picked: string | null;
  onChoose?: (product: ProductRef) => void;
}) {
  return (
    <section className="flex flex-col gap-2 text-sm">
      <div className="flex flex-col gap-2">
        {candidates.map((product) => (
          <button
            key={product.parent_asin}
            type="button"
            onClick={() => onChoose?.(product)}
            disabled={!onChoose || picked !== null}
            className={`rounded-md border p-2 text-left disabled:cursor-default ${
              picked === product.parent_asin
                ? "border-blue-500 bg-blue-50 dark:bg-blue-950"
                : "border-zinc-300 hover:bg-zinc-50 disabled:opacity-50 disabled:hover:bg-transparent dark:border-zinc-700 dark:hover:bg-zinc-900"
            }`}
          >
            {picked === product.parent_asin && "✓ "}
            {product.title}
          </button>
        ))}
      </div>
      <p className="text-xs text-zinc-500">
        {picked === null
          ? "Choose a product to answer the question for it. The choice is open for 10 minutes."
          : "Chosen."}
      </p>
    </section>
  );
}

export function AnswerView({
  result,
  picked = null,
  onChoose,
}: {
  result: ChatResult;
  picked?: string | null;
  onChoose?: (product: ProductRef) => void;
}) {
  const titles = new Map([...result.products, ...result.candidates].map((p) => [p.parent_asin, p.title]));
  const cited = result.citations.map((excerpt) => excerpt.review_id);
  return (
    <div className="flex flex-col gap-6">
      {result.products.length > 0 && (
        <p className="truncate text-sm text-zinc-500" title={result.products.map((p) => p.title).join("; ")}>
          About: {result.products.map((p) => p.title).join("; ")}
        </p>
      )}
      <AnswerText answer={result.answer} cited={cited} anchor={result.request_id} />
      {result.candidates.length > 0 && (
        <Candidates candidates={result.candidates} picked={picked} onChoose={onChoose} />
      )}
      {result.counts.length > 0 && <CountsTable counts={result.counts} titles={titles} />}
      {result.citations.length > 0 && (
        <CitedReviews citations={result.citations} titles={titles} anchor={result.request_id} />
      )}
      <RunNote result={result} />
    </div>
  );
}
