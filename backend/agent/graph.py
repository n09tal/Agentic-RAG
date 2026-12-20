"""The agent as a LangGraph graph.

    START -> decide -> END                      Gemini wrote the answer
             decide -> run_tools -> decide      Gemini asked for tools and sees their results
                       run_tools -> ask_user -> END   the product name is ambiguous
"""

from google.genai import types
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from backend.agent.nodes import MAX_TOOL_CALLS, Nodes, after_decide, after_tools
from backend.agent.prompts import NO_PRODUCTS, QUESTION
from backend.agent.state import AgentState
from backend.config import Settings
from backend.mcp.executor import ToolExecutor

# Every round of decide + run_tools uses at least one tool call, so a run never needs more steps than this.
MAX_STEPS = 2 * MAX_TOOL_CALLS + 2


def build_graph(nodes: Nodes) -> CompiledStateGraph:
    graph = StateGraph(AgentState)
    graph.add_node("decide", nodes.decide)
    graph.add_node("run_tools", nodes.run_tools)
    graph.add_node("ask_user", nodes.ask_user)
    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", after_decide, {"run_tools": "run_tools", "done": END})
    graph.add_conditional_edges("run_tools", after_tools, {"decide": "decide", "ask_user": "ask_user"})
    graph.add_edge("ask_user", END)
    return graph.compile()


def first_message(question: str, products: dict[str, str]) -> types.Content:
    listed = "\n".join(f"- {parent_asin}: {title}" for parent_asin, title in products.items())
    return types.Content(role="user", parts=[types.Part(text=QUESTION.format(
        products=listed or NO_PRODUCTS, question=question
    ))])


async def run_agent(settings: Settings, executor: ToolExecutor, question: str, products: dict[str, str]) -> AgentState:
    """Answer one question. `products` are the ones the user already chose: parent_asin -> title."""
    nodes = Nodes(settings, executor, await executor.list_tools())
    start: AgentState = {
        "question": question,
        "products": products,
        "messages": [first_message(question, products)],
        "evidence": [],
        "model_calls": 0,
        "candidates": [],
        "status": "running",
        "answer": "",
    }
    return await build_graph(nodes).ainvoke(start, {"recursion_limit": MAX_STEPS})
