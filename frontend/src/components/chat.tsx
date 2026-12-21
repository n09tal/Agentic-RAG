"use client";

import { useEffect, useRef, useState } from "react";

import { AnswerView } from "@/components/answer-view";
import { type Phase, ProgressSteps } from "@/components/progress-steps";
import { type ChatEvent, type ChatResult, type Product, type Progress, fetchProducts, streamChat } from "@/lib/api";

const EXAMPLES = [
  "Is the Sennheiser Momentum 4 comfortable?",
  "Do reviewers mention a tight fit on the Sony WH-1000XM5?",
  "Which has a higher complaint rate for noise cancellation, the Sony WH-1000XM5 or the Sennheiser Momentum 4?",
];
const INTERRUPTED = "The connection was lost before the analysis finished. Please try again.";
const OFFLINE = "Could not reach the backend. Is it running?";

export function Chat() {
  const [products, setProducts] = useState<Product[]>([]);
  const [question, setQuestion] = useState("");
  const [phase, setPhase] = useState<Phase | null>(null);
  const [steps, setSteps] = useState<Progress[]>([]);
  const [result, setResult] = useState<ChatResult | null>(null);
  const [error, setError] = useState("");
  const running = useRef<AbortController | null>(null);

  useEffect(() => {
    fetchProducts()
      .then(setProducts)
      .catch(() => setProducts([]));
    return () => running.current?.abort(); // leaving the page stops the run on the backend too
  }, []);

  async function ask(text: string) {
    running.current?.abort();
    const controller = new AbortController();
    running.current = controller;
    setQuestion(text);
    setPhase("running");
    setSteps([]);
    setResult(null);
    setError("");

    let started = false;
    let ended = false;
    function handle(event: ChatEvent) {
      if (event.event === "started") {
        started = true;
      } else if (event.event === "progress") {
        const step = event.data;
        setSteps((previous) => [...previous.filter((item) => item.step !== step.step), step]);
      } else if (event.event === "result") {
        ended = true;
        setResult(event.data);
        setPhase(["answered", "partial"].includes(event.data.status) ? "complete" : "ended");
      } else {
        ended = true;
        setError(event.data.message);
        setPhase("ended");
      }
    }

    try {
      await streamChat(text, handle, controller.signal);
      if (!ended) {
        setError(INTERRUPTED);
        setPhase("interrupted");
      }
    } catch (err) {
      if (controller.signal.aborted) return; // a newer question replaced this one
      if (started) {
        setError(INTERRUPTED);
        setPhase("interrupted");
      } else {
        // fetch throws a TypeError when the backend cannot be reached at all
        setError(err instanceof TypeError ? OFFLINE : err instanceof Error ? err.message : OFFLINE);
        setPhase("ended");
      }
    }
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    ask(question.trim());
  }

  return (
    <section className="flex flex-col gap-6">
      <form onSubmit={submit} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1 text-sm font-medium">
          Question
          <textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            rows={3}
            maxLength={500}
            placeholder="Ask about comfort, battery or noise cancellation…"
            className="rounded-md border border-zinc-300 bg-transparent p-2 font-normal dark:border-zinc-700"
          />
        </label>
        {products.length > 0 && (
          <div className="text-xs text-zinc-500">
            Products in this dataset:
            <ul className="list-disc pl-5">
              {products.map((product) => (
                <li key={product.parent_asin} className="truncate" title={product.title}>
                  {product.title} ({product.review_count} reviews)
                </li>
              ))}
            </ul>
          </div>
        )}
        <button
          type="submit"
          disabled={phase === "running" || question.trim().length < 3}
          className="self-start rounded-md bg-zinc-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900"
        >
          {phase === "running" ? "Analyzing…" : "Ask"}
        </button>
      </form>

      {phase === null && (
        <div className="flex flex-col gap-2 text-sm">
          <p className="text-zinc-500">Try an example:</p>
          {EXAMPLES.map((example) => (
            <button
              key={example}
              type="button"
              onClick={() => ask(example)}
              className="rounded-md border border-zinc-200 p-2 text-left hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-900"
            >
              {example}
            </button>
          ))}
        </div>
      )}

      {phase !== null && <ProgressSteps steps={steps} phase={phase} />}
      {error && <p className="text-sm text-red-600">{error}</p>}
      {result && <AnswerView result={result} />}
    </section>
  );
}
