# Agent

Gemini reads the question and the tool descriptions and decides which tools to call. The backend checks
each call, runs it through the [tool executor](tools.md#through-mcp) and hands the result back. Gemini
then asks for more or writes an answer, which the backend checks before anyone sees it. LangGraph holds the state and decides what happens next; Gemini
is called directly with the Google Gen AI SDK.

```mermaid
flowchart LR
    start([question]) --> decide[decide: Gemini]
    decide -- asks for tools --> run_tools[run_tools: MCP]
    run_tools -- results --> decide
    run_tools -- ambiguous or unknown product --> ask_user[ask_user]
    decide -- writes an answer --> check[check: code]
    check -- problems found, at most 2 times --> decide
    check -- passed --> done([answer])
    check -- still not passed --> partial([only the verified part])
    ask_user --> choice([candidates, or ask for another name])
```

| File in `backend/agent/` | Purpose |
|---|---|
| `state.py` | what is kept during one question: confirmed products, conversation, tool results, candidates, status |
| `prompts.py` | instructions for Gemini |
| `nodes.py` | the four steps, and the limits around each tool call |
| `checks.py` | compares an answer with the tool results it was written from |
| `graph.py` | how the steps are connected, and `run_agent` |

## Rules the code enforces
- At most 6 tool calls per question, failed calls included. After that Gemini can only answer.
- Only confirmed products are queried: chosen by the user, or matched by `find_products`.
- An ambiguous name ends the run and returns the candidates. The agent does not choose for the user. A name
  that matches nothing ends the run and asks for another one.
- A failed call goes back to Gemini with the reason and uses up one of the 6 calls.

## How an answer is checked
| Check | Rejected example |
|---|---|
| A cited review was found by `search_reviews` and is about the product the sentence names | a Sony review cited for the Sennheiser |
| A quote of 3 or more words is in the review cited next to it, word for word | a reworded sentence in quotation marks |
| Percentages and counts follow from the counts of `get_aspect_stats` | "4 of 5 reviewers" from a few search results |
| A question about rates has the counts of every product it compares | a comparison based on examples only |

The model gets the list of problems and may correct its answer twice. After that, sentences that still fail
are removed. If nothing is left, the counts are shown without the model, or the run ends with
`not_enough_evidence`.

Not checked: whether a paraphrase is a fair summary of the review it cites. The last check recognizes
English questions only.

## How a run ends
| Status | Meaning |
|---|---|
| `answered` | every check passed |
| `partial` | only the verified part is shown |
| `not_enough_evidence` | the reviews do not answer the question |
| `needs_choice` | the user picks one of the candidates |
| `not_found` | no such product, the user rephrases |
| `timed_out` | stopped after `AGENT_TIMEOUT_SECONDS` (90); counts found so far are shown |
| `failed` | Gemini or the tools were unavailable, or the daily quota is used up |

One Gemini request may take 40 seconds (`MODEL_TIMEOUT_SECONDS`). Brief server errors are retried twice; a
used-up quota is not.

## Over HTTP
`POST /chat` with `{"question": "..."}` runs the agent and sends
[server-sent events](https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events) while it works:

| Event | When | Data |
|---|---|---|
| `started` | at once | `request_id`, also written to the server log |
| `progress` | a tool call or a check starts or ends | `step`, `message` such as "Checking review counts…", `done`, `ok` |
| `result` | last | status, answer, products, candidates, the counts behind each rate, the excerpts of the cited reviews |
| `error` | instead of `result` | the agent could not start: no API key, or the tool server did not start |

The events report what the agent actually does, not a timer. If the browser closes the connection, the run
is cancelled. Each request starts its own MCP tool server.

### Conversations and product choices
`POST /sessions` returns a random `session_token` for one browser tab. Sent with `{"question", "session_token"}`,
a question becomes part of that conversation:

- **Follow-ups.** The agent gets the previous question and its confirmed products, so "What about noise
  cancellation?" stays with the same headphones.
- **Choosing a model.** When the answer is `needs_choice`, its candidates are saved for 10 minutes. A click
  sends `{"session_token", "request_id", "parent_asin"}` to `POST /chat/choice`, which answers the original
  question for the chosen product only, with the same events.

| A click that is refused | HTTP status |
|---|---|
| already handled (a double click) | 409 "This choice was already handled." |
| older than 10 minutes | 410 "This selection has expired. Please search again." |
| another conversation, not one of the candidates, or the buttons of an earlier question | 404 |

One `UPDATE` claims the choice, so of two clicks at the same time only one starts a run. Conversations and
choices are kept in PostgreSQL ([tables](database.md#conversations)), not in memory: any backend process
accepts the click, also after a restart. `POST /sessions` with `previous_token` starts a new conversation
and deletes the old one with its open choices. Without a token `/chat` answers single questions.

### Limits
The page needs no account, so every question that calls Gemini (`/chat`, `/chat/choice` and the plain RAG
`/ask`) is counted before it runs ([table](database.md#question-log)). A question over a limit gets HTTP 429
and the page shows the message; the agent does not start.

| Limit | Default setting | Message |
|---|---|---|
| per visitor and minute | `QUESTIONS_PER_MINUTE=3` | "Too many questions in a short time. Please wait a minute and try again." |
| per visitor and day | `QUESTIONS_PER_DAY=10` | "You have reached today's question limit for this demo. Please try again tomorrow." |
| model calls of all visitors a day | `MODEL_CALLS_PER_DAY=450` | "The demo has used today's model budget. Please try again tomorrow." |

- A visitor is the client address; behind the HTTPS proxy it comes from `X-Forwarded-For`.
- The day starts at midnight Pacific time, when the free Gemini quota starts again. A finished question
  counts the model calls it made; a running one, or one stopped before it reported them, counts as 4.
  Gemini's own limit stays the last guard.
- A question of an ended conversation (401) and a refused click (404, 409, 410) are not counted. A click
  over a limit stays open and can be made again.
- Questions, session tokens and ids have length limits (500 and 100 characters).

## Try it
```bash
uv run python -m backend.agent "Do reviewers mention a tight fit?" --product B0B95V4ZBW
uv run python -m evals.agent_examples
```
The second command asks one question that needs only a search and one that needs counts and examples,
checks the tools Gemini chose and the answers, and saves ids and counts to `evals/results/agent_demo-v1.json`.
A question usually uses 2 Gemini requests, one more per correction, and one embedding request per search.

Over HTTP, with the API running (`uv run uvicorn backend.api.main:app`):
```bash
curl -N -X POST http://127.0.0.1:8000/chat -H "Content-Type: application/json" \
  -d '{"question": "Is the Sennheiser Momentum 4 comfortable?"}'
```
