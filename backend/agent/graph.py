"""The agent as a LangGraph graph.

    START -> decide -> run_tools -> decide            Gemini asked for tools and sees their results
                       run_tools -> ask_user -> END   the product name is ambiguous or unknown
             decide -> check -> END                   the answer passed the checks, or no correction is left
                       check -> decide                Gemini has to correct its answer
"""

import asyncio
import logging

from google.genai import errors, types
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from backend.agent.checks import stats_summary
from backend.agent.nodes import (
    MAX_REVISIONS, MAX_TOOL_CALLS, Nodes, after_check, after_decide, after_tools, ignore,
)
from backend.agent.prompts import EARLIER, NO_PRODUCTS, QUESTION
from backend.agent.state import AgentState, Report
from backend.config import Settings
from backend.llm import MissingApiKeyError
from backend.mcp.executor import ToolExecutor

logger = logging.getLogger(__name__)

# decide + run_tools use at least one tool call per round, decide + check one draft per round.
MAX_STEPS = 2 * (MAX_TOOL_CALLS + MAX_REVISIONS + 1) + 1

TIMED_OUT = "This took too long and was stopped. Please try again."
QUOTA_USED_UP = "The daily limit of the language model is used up. Please try again tomorrow."
MODEL_FAILED = "The answer could not be completed. Please try again later."


def build_graph(nodes: Nodes) -> CompiledStateGraph:
    graph = StateGraph(AgentState)
    graph.add_node("decide", nodes.decide)
    graph.add_node("run_tools", nodes.run_tools)
    graph.add_node("check", nodes.check)
    graph.add_node("ask_user", nodes.ask_user)
    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", after_decide, {"run_tools": "run_tools", "check": "check"})
    graph.add_conditional_edges("run_tools", after_tools, {"decide": "decide", "ask_user": "ask_user"})
    graph.add_conditional_edges("check", after_check, {"decide": "decide", "done": END})
    graph.add_edge("ask_user", END)
    return graph.compile()


def first_message(question: str, products: dict[str, str], earlier_question: str | None = None) -> types.Content:
    listed = "\n".join(f"- {parent_asin}: {title}" for parent_asin, title in products.items())
    earlier = EARLIER.format(question=earlier_question) if earlier_question else ""
    return types.Content(role="user", parts=[types.Part(text=earlier + QUESTION.format(
        products=listed or NO_PRODUCTS, question=question
    ))])


def stopped(state: AgentState, status: str, reason: str) -> AgentState:
    """End the run early. Counts that were already fetched are still shown; an unchecked draft is not."""
    facts = stats_summary(state["products"], state["evidence"])
    return state | {"status": status, "answer": f"{facts}\n\n{reason}".strip(), "cited_review_ids": []}


async def run_agent(
    settings: Settings,
    executor: ToolExecutor,
    question: str,
    products: dict[str, str],
    report: Report = ignore,
    earlier_question: str | None = None,
) -> AgentState:
    """Answer one question. `products` are the ones the user already chose: parent_asin -> title.

    `report` is told when each tool call and each check starts and finishes. `earlier_question` is the
    previous question of the conversation, for a follow-up such as "What about battery?".
    Always returns within settings.agent_timeout_seconds, with a status that says how the run ended.
    """
    state: AgentState = {
        "question": question,
        "products": products,
        "messages": [first_message(question, products, earlier_question)],
        "evidence": [],
        "model_calls": 0,
        "candidates": [],
        "not_found": [],
        "problems": [],
        "revisions": 0,
        "cited_review_ids": [],
        "status": "running",
        "answer": "",
    }
    try:
        async with asyncio.timeout(settings.agent_timeout_seconds):
            graph = build_graph(Nodes(settings, executor, await executor.list_tools(), report))
            # The state after every step, so that an early stop keeps what was found until then.
            async for state in graph.astream(state, {"recursion_limit": MAX_STEPS}, stream_mode="values"):
                pass
    except MissingApiKeyError:
        raise  # a setup mistake, not a failed run
    except TimeoutError:
        logger.warning("agent stopped after %s s", settings.agent_timeout_seconds)
        return stopped(state, "timed_out", TIMED_OUT)
    except Exception as error:
        # The web request must end with an answer or a reason, whatever went wrong.
        logger.exception("agent failed")
        quota_used_up = isinstance(error, errors.APIError) and error.code == 429
        return stopped(state, "failed", QUOTA_USED_UP if quota_used_up else MODEL_FAILED)
    return state
