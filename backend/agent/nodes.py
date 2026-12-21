"""The steps of the agent: let Gemini decide, run the tools it asked for, check its answer, or ask the user."""

import asyncio
import logging
import time

from google.genai import types

from backend.agent.checks import check_answer, separate_citations, stats_summary
from backend.agent.prompts import NO_TOOLS_LEFT, NOT_ENOUGH, REVISE, SYSTEM, TOOLS_LEFT
from backend.agent.state import AgentState, Progress, Report, ToolRecord
from backend.config import Settings
from backend.llm import generate_with_tools
from backend.mcp.executor import ToolExecutor
from backend.tools.amazon.toolbox import ToolError, ToolInfo, ToolUnavailableError

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS = 6
MAX_REVISIONS = 2
NOT_ENOUGH_MESSAGE = "The reviews in this dataset do not answer this question."
UNAVAILABLE_MESSAGE = "The review data is unavailable right now. Please try again later."
PARTIAL_NOTE = "Some of the answer could not be verified and was left out."
WHICH_PRODUCT = "Which product did you mean?"
NOT_FOUND = "No product in this dataset matches {names}. Try another name or the full model number."

# What the web page shows while a step runs.
STEP_MESSAGES = {
    "find_products": "Finding products…",
    "get_aspect_stats": "Checking review counts…",
    "search_reviews": "Finding supporting reviews…",
}
CHECKING = "Checking the answer against the tool results…"
CORRECTING = "Some statements were not supported. Asking for a correction…"


def ignore(progress: Progress) -> None:
    pass


def requested_calls(state: AgentState) -> list[types.FunctionCall]:
    return [part.function_call for part in state["messages"][-1].parts or [] if part.function_call]


class Nodes:
    def __init__(self, settings: Settings, executor: ToolExecutor, tools: list[ToolInfo], report: Report = ignore):
        self.settings = settings
        self.executor = executor
        self.report = report
        self.steps = 0
        # Gemini reads the same names, descriptions and argument schemas that the MCP server publishes.
        self.tools = [
            types.FunctionDeclaration(
                name=tool.name, description=tool.description, parameters_json_schema=tool.input_schema
            )
            for tool in tools
        ]

    async def decide(self, state: AgentState) -> dict:
        """Gemini either asks for tools or writes the answer. Without any budget left it can only answer."""
        message = await generate_with_tools(
            self.settings,
            SYSTEM.format(max_tool_calls=MAX_TOOL_CALLS, not_enough=NOT_ENOUGH),
            state["messages"],
            self.tools,
            may_call_tools=len(state["evidence"]) < MAX_TOOL_CALLS,
        )
        update = {"messages": [message], "model_calls": 1}
        if any(part.function_call for part in message.parts or []):
            return update
        text = "".join(part.text for part in message.parts or [] if part.text and not part.thought).strip()
        return update | {"answer": separate_citations(text)}

    async def run_tools(self, state: AgentState) -> dict:
        """Run the requested tools at the same time and hand every result back to Gemini, errors included."""
        calls = requested_calls(state)
        left = MAX_TOOL_CALLS - len(state["evidence"])
        records = await asyncio.gather(*(self.run_tool(call, state["products"]) for call in calls[:left]))

        products, candidates, not_found = dict(state["products"]), [], []
        for record in records:
            if record.tool == "find_products" and record.outcome == "ok":
                found = record.result["products"]
                if record.result["status"] == "matched":
                    products[found[0]["parent_asin"]] = found[0]["title"]
                elif record.result["status"] == "needs_choice":
                    candidates += [product for product in found if product not in candidates]
                else:
                    not_found.append(record.arguments["query"])

        results = [record.result for record in records]
        results += [{"error": "Not run: no tool calls left. Answer from the results you have."}] * len(calls[left:])
        replies = [
            types.Part(function_response=types.FunctionResponse(id=call.id, name=call.name, response=result))
            for call, result in zip(calls, results, strict=True)
        ]
        return {
            "messages": [types.Content(role="user", parts=replies)],
            "evidence": records,
            "products": products,
            "candidates": candidates,
            "not_found": not_found,
        }

    def start_step(self, message: str) -> int:
        self.steps += 1
        self.report(Progress(step=self.steps, message=message))
        return self.steps

    def finish_step(self, step: int, message: str, ok: bool) -> None:
        self.report(Progress(step=step, message=message, done=True, ok=ok))

    async def run_tool(self, call: types.FunctionCall, confirmed: dict[str, str]) -> ToolRecord:
        arguments = dict(call.args or {})
        message = STEP_MESSAGES.get(call.name, f"Running {call.name}…")
        step = self.start_step(message)
        started = time.perf_counter()
        try:
            if "parent_asin" in arguments and arguments["parent_asin"] not in confirmed:
                raise ToolError("This product is not confirmed. Call find_products with the name the user gave.")
            outcome, result = "ok", await self.executor.call_tool(call.name, arguments)
        except ToolError as error:
            outcome, result = "error", {"error": str(error)}
        except ToolUnavailableError as error:
            outcome, result = "unavailable", {"error": f"Temporary failure, not caused by the arguments. {error}"}
        ms = round((time.perf_counter() - started) * 1000)
        logger.info("agent tool=%s arguments=%s outcome=%s", call.name, arguments, outcome)
        self.finish_step(step, message, ok=outcome == "ok")
        return ToolRecord(tool=call.name, arguments=arguments, outcome=outcome, result=result, ms=ms)

    def check(self, state: AgentState) -> dict:
        """Accept the draft, send it back with the problems found, or keep only the part that is verified."""
        evidence = state["evidence"]
        if not state["answer"] or NOT_ENOUGH in state["answer"]:
            return self.without_evidence(evidence)

        step = self.start_step(CHECKING)
        checked = check_answer(state["question"], state["answer"], state["products"], evidence)
        update = {"cited_review_ids": checked.cited_review_ids, "problems": [item.kind for item in checked.problems]}
        if not checked.problems:
            self.finish_step(step, CHECKING, ok=True)
            return update | {"status": "answered"}
        logger.info("agent draft rejected: %s", update["problems"])

        if state["revisions"] < MAX_REVISIONS:
            self.finish_step(step, CORRECTING, ok=False)
            request = REVISE.format(
                problems="\n".join(f"- {item.message}" for item in checked.problems),
                tools=TOOLS_LEFT if len(evidence) < MAX_TOOL_CALLS else NO_TOOLS_LEFT,
            )
            message = types.Content(role="user", parts=[types.Part(text=request)])
            return update | {"messages": [message], "revisions": state["revisions"] + 1}

        self.finish_step(step, CHECKING, ok=False)
        verified = checked.verified if checked.supported else stats_summary(state["products"], evidence)
        if not verified:
            return update | self.without_evidence(evidence)
        return update | {"status": "partial", "answer": f"{verified}\n\n{PARTIAL_NOTE}"}

    def without_evidence(self, evidence: list[ToolRecord]) -> dict:
        unavailable = any(record.outcome == "unavailable" for record in evidence)
        if unavailable and not any(record.outcome == "ok" for record in evidence):
            return {"status": "failed", "answer": UNAVAILABLE_MESSAGE, "cited_review_ids": []}
        return {"status": "not_enough_evidence", "answer": NOT_ENOUGH_MESSAGE, "cited_review_ids": []}

    def ask_user(self, state: AgentState) -> dict:
        if state["candidates"]:
            return {"status": "needs_choice", "answer": WHICH_PRODUCT}
        names = ", ".join(f'"{name}"' for name in state["not_found"])
        return {"status": "not_found", "answer": NOT_FOUND.format(names=names)}


def after_decide(state: AgentState) -> str:
    return "run_tools" if requested_calls(state) else "check"


def after_tools(state: AgentState) -> str:
    nothing_to_ask_about = state["not_found"] and not state["products"]
    return "ask_user" if state["candidates"] or nothing_to_ask_about else "decide"


def after_check(state: AgentState) -> str:
    return "decide" if state["status"] == "running" else "done"
