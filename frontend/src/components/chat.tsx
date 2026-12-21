"use client";

import { useEffect, useRef, useState } from "react";

import { TurnView } from "@/components/turn-view";
import {
  type ChatEvent,
  type Product,
  type ProductRef,
  createSession,
  fetchProducts,
  streamChat,
  streamChoice,
} from "@/lib/api";
import { INTERRUPTED, type Turn, loadToken, loadTurns, saveToken, saveTurns } from "@/lib/conversation";

const EXAMPLES = [
  "Is the Sennheiser Momentum 4 comfortable?",
  "Do reviewers mention a tight fit on the Sony WH-1000XM5?",
  "Which has a higher complaint rate for noise cancellation, the Sony WH-1000XM5 or the Sennheiser Momentum 4?",
];
const OFFLINE = "Could not reach the backend. Is it running?";

type Send = (sessionToken: string, onEvent: (event: ChatEvent) => void, signal: AbortSignal) => Promise<void>;

export function Chat() {
  const [products, setProducts] = useState<Product[]>([]);
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [loaded, setLoaded] = useState(false);
  const running = useRef<AbortController | null>(null);
  const session = useRef<Promise<string> | null>(null);
  const lastId = useRef(0);

  useEffect(() => {
    // Read after the first render: the server that renders the page has no sessionStorage.
    const token = loadToken();
    if (token) session.current = Promise.resolve(token);
    const saved = loadTurns();
    lastId.current = Math.max(0, ...saved.map((turn) => turn.id));
    // eslint-disable-next-line react-hooks/set-state-in-effect -- sessionStorage can only be read in the browser
    setTurns(saved);
    setLoaded(true);
    fetchProducts()
      .then(setProducts)
      .catch(() => setProducts([]));
    return () => running.current?.abort(); // leaving the page stops the run on the backend too
  }, []);

  useEffect(() => {
    if (loaded) saveTurns(turns);
  }, [loaded, turns]);

  function openSession(previousToken: string | null): Promise<string> {
    const opening = createSession(previousToken).then((token) => {
      saveToken(token);
      return token;
    });
    session.current = opening;
    opening.catch(() => {
      if (session.current === opening) session.current = null; // the next question tries again
    });
    return opening;
  }

  async function run(question: string, choice: ProductRef | null, send: Send) {
    running.current?.abort();
    const controller = new AbortController();
    running.current = controller;
    const id = ++lastId.current;
    setTurns((previous) => [
      ...previous,
      { id, question, choice, phase: "running", steps: [], result: null, error: "", picked: null },
    ]);
    const update = (change: (turn: Turn) => Partial<Turn>) =>
      setTurns((previous) => previous.map((turn) => (turn.id === id ? { ...turn, ...change(turn) } : turn)));

    let started = false;
    let ended = false;
    function handle(event: ChatEvent) {
      if (event.event === "started") {
        started = true;
      } else if (event.event === "progress") {
        const step = event.data;
        update((turn) => ({ steps: [...turn.steps.filter((item) => item.step !== step.step), step] }));
      } else if (event.event === "result") {
        ended = true;
        const result = event.data;
        update(() => ({ result, phase: ["answered", "partial"].includes(result.status) ? "complete" : "ended" }));
      } else {
        ended = true;
        update(() => ({ error: event.data.message, phase: "ended" }));
      }
    }

    try {
      const token = await (session.current ?? openSession(null));
      await send(token, handle, controller.signal);
      if (!ended) update(() => ({ error: INTERRUPTED, phase: "interrupted" }));
    } catch (err) {
      if (controller.signal.aborted) return; // the page was left or a new conversation started
      if (started) {
        update(() => ({ error: INTERRUPTED, phase: "interrupted" }));
      } else {
        // fetch throws a TypeError when the backend cannot be reached at all
        const message = err instanceof TypeError ? OFFLINE : err instanceof Error ? err.message : OFFLINE;
        update(() => ({ error: message, phase: "ended" }));
      }
    }
  }

  function ask(text: string) {
    setQuestion("");
    run(text, null, (token, onEvent, signal) => streamChat(token, text, onEvent, signal));
  }

  function choose(from: Turn, product: ProductRef) {
    const requestId = from.result?.request_id ?? "";
    setTurns((previous) =>
      previous.map((turn) => (turn.id === from.id ? { ...turn, picked: product.parent_asin } : turn)),
    );
    run(from.question, product, (token, onEvent, signal) =>
      streamChoice(token, requestId, product.parent_asin, onEvent, signal),
    );
  }

  function startOver() {
    running.current?.abort();
    setTurns([]);
    setQuestion("");
    const previousToken = loadToken();
    saveToken(null);
    // The backend deletes the old conversation, so its buttons no longer work.
    openSession(previousToken).catch(() => {});
  }

  function submit(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    ask(question.trim());
  }

  const busy = turns.some((turn) => turn.phase === "running");

  return (
    <section className="flex flex-col gap-6">
      {turns.map((turn) => (
        <TurnView key={turn.id} turn={turn} onChoose={busy ? undefined : (product) => choose(turn, product)} />
      ))}

      <form onSubmit={submit} className="flex flex-col gap-3">
        <label className="flex flex-col gap-1 text-sm font-medium">
          {turns.length === 0 ? "Question" : "Follow-up question"}
          <textarea
            value={question}
            onChange={(event) => setQuestion(event.target.value)}
            rows={3}
            maxLength={500}
            placeholder={
              turns.length === 0
                ? "Ask about comfort, battery or noise cancellation…"
                : "For example: What about noise cancellation?"
            }
            className="rounded-md border border-zinc-300 bg-transparent p-2 font-normal dark:border-zinc-700"
          />
        </label>
        {products.length > 0 && turns.length === 0 && (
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
        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={busy || question.trim().length < 3}
            className="rounded-md bg-zinc-900 px-4 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900"
          >
            {busy ? "Analyzing…" : "Ask"}
          </button>
          {turns.length > 0 && (
            <button
              type="button"
              onClick={startOver}
              className="rounded-md border border-zinc-300 px-4 py-2 text-sm font-medium hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-900"
            >
              New conversation
            </button>
          )}
        </div>
        <p className="text-xs text-zinc-500">
          The conversation stays in this browser tab, also after a refresh. A follow-up question is about the
          products of the previous answer unless it names another one. New conversation clears it.
        </p>
      </form>

      {loaded && turns.length === 0 && (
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
    </section>
  );
}
