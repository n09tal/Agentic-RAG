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

## How the answers will be scored
| Measure | Checked by | Reported as |
|---|---|---|
| Counts and rates | program: the answer states the gold count and denominator, or the rate to one decimal; a rate that is not in the gold answer counts as wrong | correct answers / questions of the kind |
| Comparison | person: the answer names the expected product | correct / compare questions |
| Citations exist | program: each cited review exists and belongs to a product of the question | valid citations / all citations |
| Citations support the answer | person: reads each claim with its quote; supported, not supported or not enough | supported / judged citations, with the reasons |
| Handling | program: the run ends with a status from the table above; for `out_of_scope`, without a rate | correct / questions of the kind |
| Tool choice (agent only) | program: `get_aspect_stats` for every product of a rate, `search_reviews` for a quote | questions with the needed calls / questions |
| Cost | program | seconds, Gemini requests per question |

Every percentage is reported with its numerator and denominator. With this few questions, a difference of
one or two answers is within chance; the results say so where it matters.

**Plain RAG** answers about one product the user picked from a list. It is given the product of the
question, and for a comparison it searches both products. It cannot meet an ambiguous or unknown name,
so those two kinds are scored for the agent only.
