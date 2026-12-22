"""The three Amazon tools behind one entry point: a name plus JSON arguments in, JSON out.

The agent and the MCP server both use TOOLS and call_tool, so they share the same descriptions,
argument checks and results.

Try a tool by hand:
    uv run python -m backend.tools.amazon.toolbox find_products query="Sony WH-1000XM5"
"""

import argparse
import json
import logging
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

import psycopg
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from backend.config import Settings, get_settings
from backend.tools.amazon.aspect_stats import Aspect, AspectStats, aspect_stats
from backend.tools.amazon.find_products import ProductMatches, find_products
from backend.tools.amazon.search_reviews import ReviewHit, embed_question, search_reviews


logger = logging.getLogger(__name__)


class ToolError(Exception):
    """A problem the caller can fix, with a message written for the model and the user."""


class ToolUnavailableError(Exception):
    """The tool could not run (database, Gemini or tool server), so different arguments would not help."""


class ToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


ParentAsin = Annotated[str, Field(description="Product id returned by find_products.")]


class FindProductsArgs(ToolArgs):
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] = Field(
        description="One product name or model as the user wrote it. Translate a brand or common words into English "
        "('索尼头戴耳机' is 'Sony headphones'), but copy model numbers unchanged and never complete or guess one."
    )


class AspectStatsArgs(ToolArgs):
    parent_asin: ParentAsin
    aspect: Aspect


class SearchReviewsArgs(ToolArgs):
    parent_asin: ParentAsin
    query: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)] = Field(
        description="What to look for, as a short English question or phrase."
    )
    limit: int = Field(default=5, ge=1, le=10, description="How many excerpts to return.")


class ReviewExcerpts(BaseModel):
    parent_asin: str
    snapshot_id: str
    excerpts: list[ReviewHit]


def run_find_products(conn: psycopg.Connection, settings: Settings, args: FindProductsArgs) -> ProductMatches:
    return find_products(conn, settings, args.query)


def run_aspect_stats(conn: psycopg.Connection, settings: Settings, args: AspectStatsArgs) -> AspectStats:
    require_product(conn, args.parent_asin)
    return aspect_stats(conn, settings, args.parent_asin, args.aspect)


def run_search_reviews(conn: psycopg.Connection, settings: Settings, args: SearchReviewsArgs) -> ReviewExcerpts:
    require_product(conn, args.parent_asin)
    hits = search_reviews(conn, settings, embed_question(settings, args.query), args.parent_asin, args.limit)
    return ReviewExcerpts(parent_asin=args.parent_asin, snapshot_id=settings.snapshot_id, excerpts=hits)


def require_product(conn: psycopg.Connection, parent_asin: str) -> None:
    if conn.execute("SELECT 1 FROM products WHERE parent_asin = %s", (parent_asin,)).fetchone() is None:
        raise ToolError(f"Unknown parent_asin {parent_asin!r}. Call find_products first and use an id it returns.")


@dataclass(frozen=True)
class Tool:
    description: str
    args: type[ToolArgs]
    run: Callable[[psycopg.Connection, Settings, ToolArgs], BaseModel]


TOOLS = {
    "find_products": Tool(
        "Identify one product by name or model. Status 'matched' gives the product; 'needs_choice' gives "
        "candidates that the user must choose from; 'not_found' means it is not in the dataset. "
        "recorded_price is a historical price from the dataset, or null if unknown.",
        FindProductsArgs,
        run_find_products,
    ),
    "get_aspect_stats": Tool(
        "Count how many English reviews of one product mention an aspect and how many complain about it. "
        "The only source for percentages and comparisons. complaint_rate is negative / labeled_reviews; "
        "complaint_rate_among_mentions is negative / mentioned. Status 'partial_coverage' means only the "
        "labeled reviews are covered; 'insufficient_data' means there is no rate.",
        AspectStatsArgs,
        run_aspect_stats,
    ),
    "search_reviews": Tool(
        "Find verbatim excerpts of one product's English reviews that are closest in meaning to a query, with "
        "review ids to cite. Use it for examples and quotes only, never to estimate how common something is.",
        SearchReviewsArgs,
        run_search_reviews,
    ),
}


class ToolInfo(BaseModel):
    name: str
    description: str
    input_schema: dict


def list_tools() -> list[ToolInfo]:
    return [ToolInfo(name=name, description=tool.description, input_schema=tool.args.model_json_schema())
            for name, tool in TOOLS.items()]


def call_tool(conn: psycopg.Connection, settings: Settings, name: str, arguments: dict) -> dict:
    """Check the arguments, run the tool and return its result as JSON-ready data."""
    tool = TOOLS.get(name)
    if tool is None:
        raise ToolError(f"Unknown tool {name!r}. Available tools: {', '.join(TOOLS)}.")
    try:
        args = tool.args.model_validate(arguments)
    except ValidationError as error:
        problems = "; ".join(f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors())
        raise ToolError(f"Invalid arguments for {name}: {problems}") from error
    return tool.run(conn, settings, args).model_dump(mode="json")


def run_tool(settings: Settings, name: str, arguments: dict) -> dict:
    """call_tool on its own database connection; unexpected failures are logged and raised as ToolUnavailableError."""
    try:
        with psycopg.connect(settings.reader_url, autocommit=True, connect_timeout=5) as conn:
            return call_tool(conn, settings, name, arguments)
    except ToolError:
        raise
    except psycopg.errors.QueryCanceled as error:  # statement_timeout of the read-only account
        logger.warning("%s query timed out", name)
        raise ToolUnavailableError(f"{name} could not run: the database query timed out.") from error
    except Exception as error:
        logger.exception("%s failed", name)
        raise ToolUnavailableError(f"{name} could not run ({type(error).__name__}).") from error


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Call one tool by hand and print its JSON result.")
    parser.add_argument("tool", choices=TOOLS)
    parser.add_argument("arguments", nargs="*", metavar="name=value")
    args = parser.parse_args()

    arguments = dict(item.partition("=")[::2] for item in args.arguments)
    try:
        result = run_tool(get_settings(), args.tool, arguments)
    except (ToolError, ToolUnavailableError) as error:
        sys.exit(str(error))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
