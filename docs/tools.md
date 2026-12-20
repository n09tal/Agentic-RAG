# Agent tools

`backend/tools/amazon/toolbox.py` is the single entry point: a tool name plus JSON arguments in, JSON
out. All three tools read only the public snapshot. Unknown tools, unknown or missing arguments, and
product ids that do not exist are rejected with a readable message.

| Tool | Arguments | Returns |
|---|---|---|
| `find_products` | `query` | `status` and products with title, model, historical price and review count |
| `get_aspect_stats` | `parent_asin`, `aspect` (`battery`, `noise_cancellation`, `comfort`) | review counts, complaint rates and coverage, see [Complaint rates](database.md#complaint-rates) |
| `search_reviews` | `parent_asin`, `query`, `limit` (1 to 10, default 5) | verbatim excerpts with review ids |

Percentages come only from `get_aspect_stats`. `search_reviews` supplies examples and quotes.

## How find_products decides
1. **Full model number**, ignoring case, spaces and hyphens: `WH-1000XM5` = `wh 1000 xm5`. Exactly one
   product: `matched`.
2. **Product name with its number**: every word of `Sennheiser Momentum 4` is in one title: `matched`.
3. **Similar title** (`pg_trgm` word similarity of at least 0.45): `needs_choice`, the user picks. This
   covers short names (`Sony XM5`), typos, and models that are not in the dataset (`WH-1000XM4`).
4. Otherwise `not_found`.

The threshold was measured on the two demo titles: real names scored 0.56 or more and other brands 0.15
or less. Check it again when products are added. Text in other languages is ignored, so `索尼 WH-1000XM5`
works, while a purely Chinese name has to be translated first.

## Try a tool by hand
```bash
uv run python -m backend.tools.amazon.toolbox find_products query="Sony XM5"
uv run python -m backend.tools.amazon.toolbox get_aspect_stats parent_asin=B0C5ZC7FWR aspect=comfort
uv run python -m backend.tools.amazon.toolbox search_reviews parent_asin=B0C5ZC7FWR query="too tight" limit=3
```
Only `search_reviews` calls Gemini (one embedding).

## Through MCP
The backend runs the tools through one entry point, `backend/mcp/executor.py`, in one of two modes:

| `TOOL_TRANSPORT` | What happens | Use |
|---|---|---|
| `mcp` (default) | The MCP client starts `backend/mcp/server.py` as a child process and calls the tools over stdin/stdout | demo and integration tests |
| `local` | The same functions are called directly | checking business logic |

- The server publishes the toolbox as it is, so both modes have the same names, arguments, results and
  error messages.
- A call the model can correct (unknown product id, bad argument) raises `ToolError` with the reason.
  Anything else (database, Gemini or the server itself) raises `ToolUnavailableError`.
- Each request ends after `TOOL_TIMEOUT_SECONDS` (default 30), or at once if the server process exits.
- A failed MCP call is reported as an error. It never switches to `local`.
- Every call logs its mode, for example `tool=get_aspect_stats mode=mcp outcome=ok ms=32`.

Compare both modes on the real data:
```bash
uv run python -m evals.compare_executors            # no Gemini calls
uv run python -m evals.compare_executors --search   # also search_reviews, two embedding requests
```
If both modes are wrong, look at the data, the SQL or the tool functions. If only MCP is wrong, look at
the server process, the arguments sent to it or the timeout.
