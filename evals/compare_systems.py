"""Ask plain RAG and the agent the evaluation questions, then score their answers (docs/evaluation.md).

    uv run python -m evals.compare_systems run --split dev --runs-dir <dir>
    uv run python -m evals.compare_systems score --split dev --runs-dir <dir>

run    asks the questions of the split that are not answered yet and adds each answer to
       <dir>/<snapshot>-<split>.jsonl. It stops when Gemini fails, for example when the day's quota is used
       up; run it again later to go on. About 5 Gemini requests per question for the agent, 1 for plain RAG.
score  needs no Gemini. It writes <dir>/<snapshot>-<split>-review.csv for a person to judge the citations
       and comparisons (judgments already made are kept), and evals/results/compare_<snapshot>_<split>.json.

The answers quote reviews, so <dir> must be outside the repository: only scores and ids are committed.
"""

import argparse
import asyncio
import csv
import html
import json
import statistics
import sys
import time
from pathlib import Path

import psycopg
from google.genai import errors

from backend.agent.__main__ import ask
from backend.config import Settings, get_settings
from backend.llm import MissingApiKeyError, generate_text
from backend.plain_rag import CITATION, NOT_ENOUGH, NOT_ENOUGH_MESSAGE, TOP_K, answer_question
from backend.tools.amazon.search_reviews import embed_question, search_reviews
from backend.tools.amazon.toolbox import ToolUnavailableError
from evals.question_set import PLAIN_RAG_KINDS, PRODUCTS, Question, load_gold, load_questions
from evals.scoring import chose_tools, claims, handled, score_numbers, valid_citations
from ingest.chunk_reviews import PARAGRAPH_BREAK

RESULTS_DIR = Path(__file__).parent / "results"
SYSTEMS = ("plain_rag", "agent")
VERDICTS = {"citation": {"supported", "not_supported", "not_enough"}, "conclusion": {"yes", "no"}}
SHEET_FIELDS = ["id", "system", "item", "review_id", "kind", "question", "expected", "claim", "excerpt",
                "verdict", "reason"]

TWO_PRODUCTS_PROMPT = """You answer questions comparing two pairs of headphones using only the Amazon review excerpts below.

Rules:
- Use only the excerpts. If they do not answer the question, reply with exactly {not_enough}.
- After each claim, cite the excerpts it comes from, each id in its own brackets, e.g. [r_0a1b] [r_2c3d].
- Do not invent numbers or percentages. Answer in at most 5 short sentences.

Question: {question}

Excerpts:
{excerpts}"""


class Stopped(Exception):
    """Gemini or the tools failed: the run stops, and the question is asked again next time."""


def ask_plain_rag(conn: psycopg.Connection, settings: Settings, question: Question) -> dict:
    """Plain RAG gets the products of the question, as if the user had picked them from a list."""
    if len(question.products) == 1:
        answer = answer_question(conn, settings, question.question, question.products[0])
        hits, reply, cited = answer.sources, answer.answer, answer.cited_review_ids
    else:  # a comparison: the best excerpts of each product, labeled with its name
        vector = embed_question(settings, question.question)
        hits = [hit for asin in question.products for hit in search_reviews(conn, settings, vector, asin, TOP_K)]
        excerpts = "\n".join(
            f"[{hit.review_id}] ({PRODUCTS[hit.parent_asin]}, {hit.rating} stars) "
            f"{html.unescape(PARAGRAPH_BREAK.sub(' ', hit.chunk_text))}" for hit in hits)
        reply = generate_text(settings, TWO_PRODUCTS_PROMPT.format(
            not_enough=NOT_ENOUGH, question=question.question, excerpts=excerpts)).strip() if hits else NOT_ENOUGH
        retrieved = {hit.review_id for hit in hits}
        reply = CITATION.sub(lambda match: match[0] if match[1] in retrieved else "", reply)
        cited = list(dict.fromkeys(CITATION.findall(reply)))
        if NOT_ENOUGH in reply or not cited:
            reply, cited = NOT_ENOUGH_MESSAGE, []
    first_hit = {hit.review_id: hit for hit in reversed(hits)}
    return {
        "status": "answered" if cited else "not_enough_evidence",
        "answer": reply,
        "cited_review_ids": cited,
        "citations": [{"review_id": r, "parent_asin": first_hit[r].parent_asin, "text": first_hit[r].chunk_text}
                      for r in cited],
        "tool_calls": [],
        "gemini_requests": 1 + (1 if hits else 0),  # the question's embedding, then the answer
    }


def ask_agent(settings: Settings, question: Question) -> dict:
    """The agent finds the products itself, as on the web page."""
    state = asyncio.run(ask(settings, question.question, []))
    if state["status"] == "failed":
        raise Stopped(state["answer"])
    excerpts = {}
    for record in state["evidence"]:
        if record.tool == "search_reviews" and record.outcome == "ok":
            for hit in record.result["excerpts"]:
                excerpts.setdefault(hit["review_id"], hit)
    cited = [review_id for review_id in state["cited_review_ids"] if review_id in excerpts]
    searches = sum(record.tool == "search_reviews" and record.outcome == "ok" for record in state["evidence"])
    return {
        "status": state["status"],
        "answer": state["answer"],
        "cited_review_ids": state["cited_review_ids"],
        "citations": [{"review_id": r, "parent_asin": excerpts[r]["parent_asin"], "text": excerpts[r]["chunk_text"]}
                      for r in cited],
        "tool_calls": [{"tool": record.tool, "arguments": record.arguments, "outcome": record.outcome}
                       for record in state["evidence"]],
        "gemini_requests": state["model_calls"] + searches,  # each search embeds its query once
    }


def read_runs(path: Path) -> dict[tuple[str, str], dict]:
    """The latest answer of each question and system."""
    runs = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            run = json.loads(line)
            runs[(run["id"], run["system"])] = run
    return runs


def run(settings: Settings, questions: list[Question], path: Path, systems: list[str], pause: float) -> None:
    done = read_runs(path)
    todo = [(q, s) for q in questions for s in systems
            if (q.id, s) not in done and (s == "agent" or q.kind in PLAIN_RAG_KINDS)]
    print(f"{len(todo)} answers to get, {len(done)} saved already.")
    with psycopg.connect(settings.reader_url, autocommit=True) as conn, path.open("a", encoding="utf-8") as out:
        for number, (question, system) in enumerate(todo, start=1):
            started = time.perf_counter()
            try:
                result = ask_agent(settings, question) if system == "agent" else ask_plain_rag(conn, settings, question)
            except (Stopped, errors.APIError, MissingApiKeyError, ToolUnavailableError) as error:
                sys.exit(f"\nStopped at {question.id} ({system}): {error}\nRun again later to go on.")
            entry = {"id": question.id, "system": system, "model": settings.gemini_model,
                     "seconds": round(time.perf_counter() - started, 1), **result}
            out.write(json.dumps(entry, ensure_ascii=False) + "\n")
            out.flush()
            print(f"{number}/{len(todo)} {question.id} {system}: {entry['status']}, {entry['seconds']} s")
            time.sleep(pause)  # stay under the free tier's requests per minute


def score_run(question: Question, run: dict, gold: dict, review_products: dict[str, str]) -> dict:
    entry = gold["questions"][question.id]
    cited = run["cited_review_ids"]
    return {
        "id": question.id, "system": run["system"], "kind": question.kind, "language": question.language,
        "status": run["status"],
        "handled": handled(question, run["status"], run["answer"]),
        "numbers": score_numbers(run["answer"], entry["counts"]) if "counts" in entry else None,
        "chose_tools": chose_tools(question, run["tool_calls"]) if run["system"] == "agent" else None,
        "citations": len(cited),
        "valid_citations": valid_citations(question, cited, review_products),
        "cited_review_ids": cited,
        "tool_calls": [{"tool": call["tool"], "outcome": call["outcome"]} for call in run["tool_calls"]],
        "gemini_requests": run["gemini_requests"],
        "seconds": run["seconds"],
        "model": run["model"],
    }


def sheet_rows(question: Question, run: dict, gold: dict) -> list[dict]:
    """What a person judges: each citation with the claims that use it, and the conclusion of a comparison."""
    base = {"id": question.id, "system": run["system"], "kind": question.kind, "question": question.question}
    rows = [{**base, "item": "citation", "review_id": c["review_id"], "expected": "",
             "claim": claims(run["answer"], c["review_id"]), "excerpt": c["text"]} for c in run["citations"]]
    if question.kind == "compare" and run["status"] in ("answered", "partial"):
        expected = PRODUCTS[gold["questions"][question.id]["expected_product"]]
        rows.append({**base, "item": "conclusion", "review_id": "", "claim": run["answer"], "excerpt": "",
                     "expected": f"names {expected} as the one with the {question.asks} rate"})
    return rows


def write_sheet(path: Path, rows: list[dict]) -> dict[tuple, dict]:
    """Write the sheet, keeping the judgments already made; return them, checked."""
    key = lambda row: (row["id"], row["system"], row["item"], row["review_id"])  # noqa: E731
    old = {}
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as file:
            old = {key(row): row for row in csv.DictReader(file)}
    for row in rows:
        kept = old.get(key(row), {})
        row["verdict"], row["reason"] = kept.get("verdict", "").strip().lower(), kept.get("reason", "")
        if row["verdict"] and row["verdict"] not in VERDICTS[row["item"]]:
            sys.exit(f"{path.name}: '{row['verdict']}' for {key(row)}; use one of {sorted(VERDICTS[row['item']])}")
    with path.open("w", encoding="utf-8-sig", newline="") as file:  # utf-8-sig: Excel shows the text right
        writer = csv.DictWriter(file, SHEET_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return {key(row): row for row in rows if row["verdict"]}


def fraction(part: int, whole: int) -> str:
    return f"{part}/{whole} ({100 * part / whole:.0f}%)" if whole else "n/a"


def summarize(scores: list[dict], judged: dict[tuple, dict]) -> dict:
    summary = {}
    for system in SYSTEMS:
        mine = [s for s in scores if s["system"] == system]
        if not mine:
            continue
        numbers = [s["numbers"] for s in mine if s["numbers"] is not None]
        tools = [s["chose_tools"] for s in mine if s["chose_tools"] is not None]
        verdicts = [row["verdict"] for row in judged.values() if row["system"] == system and row["item"] == "citation"]
        conclusions = [row["verdict"] for row in judged.values()
                       if row["system"] == system and row["item"] == "conclusion"]
        summary[system] = {
            "questions": len(mine),
            "handled": {kind: fraction(sum(s["handled"] for s in mine if s["kind"] == kind),
                                       sum(s["kind"] == kind for s in mine))
                        for kind in dict.fromkeys(s["kind"] for s in mine)},
            "handled_all": fraction(sum(s["handled"] for s in mine), len(mine)),
            "numbers_correct": fraction(numbers.count("correct"), len(numbers)),
            "numbers_wrong": fraction(numbers.count("wrong"), len(numbers)),
            "conclusions_right": fraction(conclusions.count("yes"), len(conclusions)),
            "valid_citations": fraction(sum(s["valid_citations"] for s in mine), sum(s["citations"] for s in mine)),
            "supported_citations": fraction(verdicts.count("supported"), len(verdicts)),
            "not_supported_citations": fraction(verdicts.count("not_supported"), len(verdicts)),
            "chose_tools": fraction(sum(tools), len(tools)) if tools else "n/a",
            "median_seconds": round(statistics.median(s["seconds"] for s in mine), 1),
            "mean_gemini_requests": round(statistics.mean(s["gemini_requests"] for s in mine), 1),
        }
    return summary


def score(settings: Settings, questions: list[Question], runs_path: Path, sheet_path: Path, split: str) -> None:
    gold = load_gold(settings.snapshot_id)
    runs = read_runs(runs_path)
    by_id = {question.id: question for question in questions}
    pairs = [(by_id[qid], runs[(qid, system)]) for qid in by_id for system in SYSTEMS if (qid, system) in runs]
    cited = sorted({review_id for _, run in pairs for review_id in run["cited_review_ids"]})
    with psycopg.connect(settings.reader_url, autocommit=True) as conn:
        review_products = dict(conn.execute(
            "SELECT review_id, parent_asin FROM reviews WHERE review_id = ANY(%s)", (cited,)).fetchall())

    scores = [score_run(question, run, gold, review_products) for question, run in pairs]
    rows = [row for question, run in pairs for row in sheet_rows(question, run, gold)]
    judged = write_sheet(sheet_path, rows)
    result = {"snapshot_id": settings.snapshot_id, "split": split,
              "summary": {language: summarize([s for s in scores if s["language"] == language],
                                              {k: v for k, v in judged.items() if by_id[k[0]].language == language})
                          for language in ("en", "zh") if any(s["language"] == language for s in scores)},
              "judgments": [{"id": k[0], "system": k[1], "item": k[2], "review_id": k[3],
                             "verdict": row["verdict"], "reason": row["reason"]} for k, row in judged.items()],
              "answers": scores}
    path = RESULTS_DIR / f"compare_{settings.snapshot_id}_{split}.json"
    path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(result["summary"], indent=2, ensure_ascii=False))
    print(f"\nSaved {path}\nTo judge by a person: {sheet_path} ({len(rows) - len(judged)} rows without a verdict)")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Compare plain RAG and the agent on the evaluation questions.")
    parser.add_argument("command", choices=["run", "score"])
    parser.add_argument("--split", choices=["dev", "final"], required=True)
    parser.add_argument("--runs-dir", type=Path, required=True, help="a folder outside the repository")
    parser.add_argument("--system", choices=SYSTEMS, help="only this system (run)")
    parser.add_argument("--pause", type=float, default=5, help="seconds between questions (run)")
    args = parser.parse_args()

    repository = Path(__file__).resolve().parent.parent
    runs_dir = args.runs_dir.resolve()
    if runs_dir.is_relative_to(repository):
        sys.exit("--runs-dir must be outside the repository: the answers quote reviews.")
    runs_dir.mkdir(parents=True, exist_ok=True)

    settings = get_settings()
    questions = [q for q in load_questions(settings.snapshot_id) if q.split == args.split]
    runs_path = runs_dir / f"{settings.snapshot_id}-{args.split}.jsonl"
    if args.command == "run":
        run(settings, questions, runs_path, [args.system] if args.system else list(SYSTEMS), args.pause)
    else:
        score(settings, questions, runs_path, runs_dir / f"{settings.snapshot_id}-{args.split}-review.csv", args.split)


if __name__ == "__main__":
    main()
