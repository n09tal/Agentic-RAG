"use client";

import { useEffect, useState } from "react";

import { AnswerView } from "@/components/answer-view";
import { type Answer, type Product, askQuestion, fetchProducts } from "@/lib/api";

const EXAMPLE = "Do these headphones feel too tight after a while?";

export function AskForm() {
  const [products, setProducts] = useState<Product[]>([]);
  const [parentAsin, setParentAsin] = useState("");
  const [question, setQuestion] = useState(EXAMPLE);
  const [answer, setAnswer] = useState<Answer | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    fetchProducts()
      .then((items) => {
        setProducts(items);
        setParentAsin(items[0]?.parent_asin ?? "");
      })
      .catch(() => setError("Could not load the products. Is the backend running?"));
  }, []);

  async function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError("");
    setAnswer(null);
    try {
      setAnswer(await askQuestion(question, parentAsin));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Something went wrong.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <section className="flex flex-col gap-6">
      <form onSubmit={submit} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1 text-sm font-medium">
          Product
          <select
            value={parentAsin}
            onChange={(event) => setParentAsin(event.target.value)}
            className="rounded-md border border-zinc-300 bg-transparent p-2 font-normal dark:border-zinc-700"
          >
            {products.map((product) => (
              <option key={product.parent_asin} value={product.parent_asin}>
                {product.title} ({product.review_count} reviews)
              </option>
            ))}
          </select>
        </label>
        <label className="flex flex-col gap-1 text-sm font-medium">
          Question
          <textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            rows={3}
            maxLength={500}
            className="rounded-md border border-zinc-300 bg-transparent p-2 font-normal dark:border-zinc-700"
          />
        </label>
        <button
          type="submit"
          disabled={loading || !parentAsin || question.trim().length < 3}
          className="self-start rounded-md bg-zinc-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900"
        >
          {loading ? "Searching reviews…" : "Ask"}
        </button>
      </form>
      {error && <p className="text-sm text-red-600">{error}</p>}
      {answer && <AnswerView answer={answer} />}
    </section>
  );
}