# Agent

Gemini reads the question and the tool descriptions and decides which tools to call. The backend checks
each call, runs it through the [tool executor](tools.md#through-mcp) and hands the result back. Gemini
then asks for more or writes the answer. LangGraph holds the state and decides what happens next; Gemini
is called directly with the Google Gen AI SDK.

```mermaid
flowchart LR
    start([question]) --> decide[decide: Gemini]
    decide -- asks for tools --> run_tools[run_tools: MCP]
    run_tools -- results --> decide
    run_tools -- ambiguous product --> ask_user[ask_user]
    decide -- writes the answer --> done([answer])
    ask_user --> choice([candidates to choose from])
```

| File in `backend/agent/` | Purpose |
|---|---|
| `state.py` | what is kept during one question: confirmed products, conversation, tool results, candidates, status |
| `prompts.py` | instructions for Gemini |
| `nodes.py` | the three steps and the checks around each tool call |
| `graph.py` | how the steps are connected, and `run_agent` |

## Rules the code enforces
- At most 6 tool calls per question, failed calls included. After that Gemini can only answer.
- Only confirmed products are queried: chosen by the user, or matched by `find_products`.
- An ambiguous name ends the run and returns the candidates. The agent does not choose for the user.
- A call that can be corrected goes back to Gemini with the reason. If a tool cannot run at all, the run
  stops with an error.

Citations and numbers in the answer are not verified by code yet.

## Try it
```bash
uv run python -m backend.agent "Do reviewers mention a tight fit?" --product B0B95V4ZBW
uv run python -m evals.agent_examples
```
The second command asks one question that needs only a search and one that needs counts and examples,
checks the tools Gemini chose, and saves ids and counts to `evals/results/agent_demo-v1.json`.
A question uses 2 to 4 Gemini requests and one embedding request per search.
