"""Find which product the user means: exact model first, then similar titles as candidates.

Only an unambiguous name is returned as 'matched'. Anything less certain is returned as candidates
for the user to choose from, so a missing model (WH-1000XM4) never silently becomes another one.
"""

import re
from typing import Literal

import psycopg
from psycopg.rows import class_row
from pydantic import BaseModel

from backend.config import Settings

MAX_CANDIDATES = 5
# Measured on the demo titles: real names score 0.56 or more, other brands 0.15 or less.
MIN_SIMILARITY = 0.45
GENERIC_WORDS = {"headphone", "headphones", "headset", "earphones", "wireless", "bluetooth", "the", "amazon"}

CATALOG = """
SELECT p.parent_asin, p.title, p.brand, p.model_number, p.recorded_price,
       count(r.review_id) AS review_count,
       word_similarity(%(name)s, lower(p.title)) AS similarity
FROM products p
LEFT JOIN reviews r ON r.parent_asin = p.parent_asin AND r.snapshot_id = %(snapshot_id)s
GROUP BY p.parent_asin
ORDER BY similarity DESC, p.parent_asin
"""


class ProductMatch(BaseModel):
    parent_asin: str
    title: str
    brand: str | None
    model_number: str | None
    recorded_price: float | None
    review_count: int
    similarity: float


class ProductMatches(BaseModel):
    status: Literal["matched", "needs_choice", "not_found"]
    products: list[ProductMatch]


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", text.lower())


def names_model(query: str, model_number: str | None) -> bool:
    """True if the query contains the whole model number, whatever its case, spaces and hyphens."""
    code = "".join(words((model_number or "").split("/")[0]))  # WH1000XM5/L: the part after "/" is the color
    if len(code) < 4:
        return False
    pattern = r"[\s_-]*".join(code)
    return re.search(rf"(?<![a-z0-9]){pattern}(?![a-z0-9])", query.lower()) is not None


def names_title(name: list[str], title: str) -> bool:
    """True if every word of a numbered name ("Momentum 4") is in the title."""
    has_number = any(char.isdigit() for char in "".join(name))
    return len(name) >= 2 and has_number and set(name) <= set(words(title))


def find_products(conn: psycopg.Connection, settings: Settings, query: str) -> ProductMatches:
    name = [word for word in words(query) if word not in GENERIC_WORDS] or words(query)
    params = {"name": " ".join(name), "snapshot_id": settings.snapshot_id}
    with conn.cursor(row_factory=class_row(ProductMatch)) as cursor:
        catalog = cursor.execute(CATALOG, params).fetchall()

    exact = [product for product in catalog if names_model(query, product.model_number)]
    exact = exact or [product for product in catalog if names_title(name, product.title)]
    if len(exact) == 1:
        return ProductMatches(status="matched", products=exact)

    candidates = exact or [product for product in catalog if product.similarity >= MIN_SIMILARITY]
    return ProductMatches(status="needs_choice" if candidates else "not_found", products=candidates[:MAX_CANDIDATES])
