# Evaluation

Does the agent answer better than plain RAG? Both answer the same questions about the same data snapshot
(`demo-v1`) with the same answer model, and each answer is scored against gold answers worked out without
either system.

## The questions
[`evals/questions/demo-v1.json`](../evals/questions/demo-v1.json): 46 English questions and 3 Chinese ones.

| Kind | English | Example | Correct handling |
|---|---|---|---|
| `quote` | 14 | Do reviewers mention a tight fit on the Sennheiser Momentum 4? | answers with quotes that support it |
| `rate` | 10 | What percentage of Sony WH-1000XM5 reviews complain about battery life? | the right count and denominator |
| `compare` | 8 | Which has a higher complaint rate for noise cancellation, ...? | both rates right, the right product named |
| `ambiguous` | 4 | Is the Sony comfortable? | asks which product is meant (`needs_choice`) |
| `unknown_product` | 3 | How is the battery life of the Bose QuietComfort 45? | says the product is not in the data (`not_found`) |
| `no_evidence` | 4 | How good is the camera on the Sennheiser Momentum 4? | says the reviews do not answer it (`not_enough_evidence`) |
| `out_of_scope` | 3 | What percentage of Sony WH-1000XM5 reviews complain about the price? | no rate: only battery, noise cancellation and comfort are labeled |

- **Development and final questions.** 13 English questions, at least one of each kind, are marked `final`.
  They are run only for the reported results. The other 33 may be used to debug. If anything is changed
  after the final results have been seen, the change is tested on new questions too.
- **Chinese questions** check that the agent copes with another language. They are reported on their own,
  not in the main table.
- **Frozen.** A question is not edited once results exist; a changed question gets a new id.
- **Changed after the development run:** q41 ("Can I wear the Sony WH-1000XM5 while swimming?") was meant to
  have no evidence, because no review says "swim". But reviews do say the headphones have no water
  resistance, which answers it, and the agent cited them. It was replaced by q47 (counting steps).

## Gold answers
`uv run python -m evals.gold` writes [`demo-v1.gold.json`](../evals/questions/demo-v1.gold.json) from the
database, with no Gemini calls. It stops without writing if a question does not fit the data.

| Kind | Gold answer | How it is worked out |
|---|---|---|
| `rate`, `compare` | negative reviews, labeled reviews, rate; for `compare` the product with the higher or lower rate | a SQL query of its own, not the `get_aspect_stats` tool; a test checks that both count the same |
| `quote` | how many reviews of the product mention the topic (at least 3) | keyword match on the review text, independent of the vector search both systems use |
| `no_evidence` | no review mentions the topic | the same keyword match finds nothing |
| `ambiguous`, `unknown_product` | `needs_choice` or `not_found` | what `find_products` returns for the name, to confirm the question tests it |

The rates are those of the review labels (`aspects-v1/gemini-3.6-flash`): this evaluation measures whether an
answer reports the database correctly. How well the labels agree with a human reader was measured
separately (`evals/review_labels.py`).

A keyword match shows that a topic comes up, not that every match is about it. The final quote questions
are checked by reading a few matching passages: `uv run python -m evals.gold --show q03`.

Only counts and ids are committed. Review text stays in the database.

## How the answers are scored
| Measure | Checked by | Reported as |
|---|---|---|
| Counts and rates | program: the answer states each product's gold count and denominator, or its rate to the decimals written; a count or rate the data does not support counts as wrong. Numbers inside quoted review text are ignored | correct, wrong / rate and compare questions |
| Comparison | person: the answer names the expected product | right / judged comparisons |
| Citations exist | program: each cited review exists and belongs to a product of the question | valid citations / all citations |
| Citations support the answer | person: reads each claim with its quote; supported, not supported or not enough | supported / judged citations, with the reasons |
| Handling | program: the run ends with a status from the table above; for `out_of_scope`, without a rate | correct / questions of the kind |
| Tool choice (agent only) | program: `get_aspect_stats` for every product of a rate, `search_reviews` for a quote | questions with the needed calls / questions |
| Cost | program | median seconds, mean Gemini requests (embeddings included) per question |

Every percentage is reported with its numerator and denominator. With this few questions, a difference of
one or two answers is within chance; the results say so where it matters.

**Plain RAG** answers about one product the user picked from a list. It is given the product of the
question, and for a comparison it searches both products. It cannot meet an ambiguous or unknown name,
so those two kinds are scored for the agent only.

## Results
Answer model `gemini-3.5-flash-lite`, snapshot `demo-v1`, run on December 24, 2026. Scores and judgments:
[`compare_demo-v1_final.json`](../evals/results/compare_demo-v1_final.json),
[`compare_demo-v1_dev.json`](../evals/results/compare_demo-v1_dev.json).

**Final questions** (13 English, held out until this run):

| | Plain RAG | Agent |
|---|---|---|
| Handled correctly | 7/11 | 13/13 |
| Counts and rates correct (rate and compare) | 0/5 | 5/5 |
| Counts and rates wrong | 0/5 | 0/5 |
| Comparison names the right product | n/a (no answer) | 1/2 |
| Citations that exist and belong to the product | 17/17 | 23/23 |
| Citations that support their claim | 16/17 | 23/23 |
| Needed tool calls made | n/a | 12/12 |
| Median seconds, mean Gemini requests per question | 3.6 s, 2 | 8.7 s, 3.5 |

**Development questions** (33 English): handled correctly, plain RAG 15/28 and agent 32/33; counts and rates
correct 0/13 and 12/13, wrong 0/13 and 1/13. Citations were not judged by a person for these. The 3 Chinese
questions: plain RAG handled 1/3, the agent 3/3 with both rates correct.

Plain RAG answers 2 fewer kinds of question (ambiguous and unknown names), so its denominators are smaller.
With 13 final questions, one answer moves a rate by about 8 points: the table shows what happened on these
questions, not a precise accuracy.

**What the agent does better.** Rates. Plain RAG sees five excerpts and is told not to invent numbers, so
for "Is battery life a common complaint for the Sony WH-1000XM5? Give the numbers." (q21) it says the
reviews do not answer it. The agent asks `get_aspect_stats` and answers 14 of 797 labeled reviews (1.8%),
10.7% of the 131 that mention battery. Asked how often Sennheiser reviews complain about comfort (q18),
plain RAG lists a few complaints and one review that praises the fit; the agent gives 28 of 322 (8.7%).

**Where the agent failed.**
- q31, "Which of the two ... has fewer battery complaints?": the agent gave both rates, right (Sony 14 of 797,
  1.8%; Sennheiser 13 of 322, 4.0%), but never said which one. By count Sennheiser has fewer, so the
  question needed an explicit answer. Judged wrong.
- q26 (development): "159 negative or mixed comfort reviews" adds mixed reviews to the complaints. The
  metric counts negative labels only (115 of 797), and the answer checks did not catch the sum.
- q42 (development): asked about GPS tracking, which no review mentions, the agent cited a review about
  finding lost headphones instead of saying the reviews do not answer it.

**How the citations were judged.** Each verdict in the final review sheet was proposed by a language model
and accepted by the author. The three that were not plain "supported" have written reasons in the results
file. Token counts are not recorded yet; the Gemini request count stands in for cost.

## Running it
```bash
uv run python -m evals.compare_systems run --split dev --runs-dir <a folder outside the repository>
uv run python -m evals.compare_systems score --split dev --runs-dir <the same folder>
```

`run` asks each question of the split that has no saved answer yet, and adds each answer to
`<folder>/demo-v1-dev.jsonl`. It stops when Gemini fails, for example when the day's quota is used up, and
goes on where it stopped when it is run again. The agent needs about 5 Gemini requests per question, plain
RAG 2; there is a pause of 5 seconds between questions for the free tier's per-minute limit.

`score` needs no Gemini. It writes:
- `<folder>/demo-v1-dev-review.csv`: one row per citation and per comparison, for a person to fill in
  `verdict` (`supported`, `not_supported` or `not_enough`; for a comparison `yes` or `no`) and `reason`.
  Running `score` again keeps what was filled in.
- [`evals/results/compare_demo-v1_dev.json`](../evals/results/): the scores, the judgments and the summary.
  Ids and counts only.

The answers quote reviews, so the folder must be outside the repository; `compare_systems` refuses one inside.
