"""The steps of the agent: let Gemini decide, run the tools it asked for, or ask the user which product they mean."""

import asyncio
import logging
import time

from google.genai import types

from backend.agent.prompts import SYSTEM
from backend.agent.state import AgentState, ToolRecord
from backend.config import Settings
from backend.llm import generate_with_tools
from backend.mcp.executor import ToolExecutor
from backend.tools.amazon.toolbox import ToolError, ToolInfo

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS = 6
NO_ANSWER = "I could not answer this question from the reviews."
WHICH_PRODUCT = "Which product did you mean?"


def requested_calls(state: AgentState) -> list[types.FunctionCall]:
    return [part.function_call for part in state["messages"][-1].parts or [] if part.function_call]


class Nodes:
    def __init__(self, settings: Settings, executor: ToolExecutor, tools: list[ToolInfo]):
        self.settings = settings
        self.executor = executor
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
            SYSTEM.format(max_tool_calls=MAX_TOOL_CALLS),
            state["messages"],
            self.tools,
            may_call_tools=len(state["evidence"]) < MAX_TOOL_CALLS,
        )
        update = {"messages": [message], "model_calls": 1}
        if any(part.function_call for part in message.parts or []):
            return update
        text = "".join(part.text for part in message.parts or [] if part.text and not part.thought).strip()
        return update | {"status": "answered", "answer": text or NO_ANSWER}

    async def run_tools(self, state: AgentState) -> dict:
        """Run the requested tools at the same time and hand every result back to Gemini, errors included."""
        calls = requested_calls(state)
        left = MAX_TOOL_CALLS - len(state["evidence"])
        records = await asyncio.gather(*(self.run_tool(call, state["products"]) for call in calls[:left]))

        products, candidates = dict(state["products"]), []
        for record in records:
            if record.tool == "find_products" and record.outcome == "ok":
                found = record.result["products"]
                if record.result["status"] == "matched":
                    products[found[0]["parent_asin"]] = found[0]["title"]
                elif record.result["status"] == "needs_choice":
                    candidates += [product for product in found if product not in candidates]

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
        }

    async def run_tool(self, call: types.FunctionCall, confirmed: dict[str, str]) -> ToolRecord:
        arguments = dict(call.args or {})
        started = time.perf_counter()
        try:
            if "parent_asin" in arguments and arguments["parent_asin"] not in confirmed:
                raise ToolError("This product is not confirmed. Call find_products with the name the user gave.")
            outcome, result = "ok", await self.executor.call_tool(call.name, arguments)
        except ToolError as error:
            outcome, result = "error", {"error": str(error)}
        ms = round((time.perf_counter() - started) * 1000)
        logger.info("agent tool=%s arguments=%s outcome=%s", call.name, arguments, outcome)
        return ToolRecord(tool=call.name, arguments=arguments, outcome=outcome, result=result, ms=ms)

    def ask_user(self, state: AgentState) -> dict:
        return {"status": "needs_choice", "answer": WHICH_PRODUCT}


def after_decide(state: AgentState) -> str:
    return "run_tools" if state["status"] == "running" else "done"


def after_tools(state: AgentState) -> str:
    return "ask_user" if state["candidates"] else "decide"
