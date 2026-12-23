import Link from "next/link";
import { Suspense } from "react";

import { OFFLINE_MESSAGE, type Review, fetchReview, isOffline, reviewText } from "@/lib/api";

type Highlight = { start: number; end: number } | null;

function readHighlight(searchParams: Record<string, string | string[] | undefined>): Highlight {
  const start = Number(searchParams.start);
  const end = Number(searchParams.end);
  return Number.isInteger(start) && Number.isInteger(end) && 0 <= start && start < end ? { start, end } : null;
}

async function ReviewContent({ params, searchParams }: PageProps<"/reviews/[reviewId]">) {
  const { reviewId } = await params;
  let review: Review | null;
  try {
    review = await fetchReview(reviewId);
  } catch (err) {
    if (isOffline(err)) return <p>{OFFLINE_MESSAGE}</p>;
    throw err;
  }
  if (!review) {
    return <p>Review not found.</p>;
  }

  const highlight = readHighlight(await searchParams);
  const { body } = review;
  const [before, quoted, after] = highlight
    ? [body.slice(0, highlight.start), body.slice(highlight.start, highlight.end), body.slice(highlight.end)]
    : [body, "", ""];

  return (
    <article className="flex flex-col gap-3">
      <p className="text-sm text-zinc-500">
        {"★".repeat(review.rating)} · {review.reviewed_at.slice(0, 10)}
        {review.verified_purchase && " · Verified purchase"} · {review.review_id}
      </p>
      <h1 className="text-2xl font-semibold">{reviewText(review.title)}</h1>
      <p className="whitespace-pre-line leading-7">
        {reviewText(before)}
        {quoted && <mark className="bg-yellow-200 dark:bg-yellow-800 dark:text-white">{reviewText(quoted)}</mark>}
        {reviewText(after)}
      </p>
    </article>
  );
}

export default function ReviewPage(props: PageProps<"/reviews/[reviewId]">) {
  return (
    <main className="mx-auto flex w-full max-w-2xl flex-1 flex-col gap-6 px-6 py-16">
      <Link href="/" className="text-sm text-blue-600 hover:underline">
        ← Back to questions
      </Link>
      <Suspense fallback={<p>Loading review…</p>}>
        <ReviewContent {...props} />
      </Suspense>
    </main>
  );
}