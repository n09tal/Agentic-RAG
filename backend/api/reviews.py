"""Read-only endpoints for the web page: which products can be asked about, and the original reviews."""

from collections.abc import Iterator
from datetime import datetime
from typing import Annotated

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from psycopg.rows import class_row
from pydantic import BaseModel

from backend.config import Settings, get_settings

router = APIRouter()

LIST_PRODUCTS = """
SELECT p.parent_asin, p.title, count(*) AS review_count
FROM products p
JOIN reviews r USING (parent_asin)
WHERE r.snapshot_id = %(snapshot_id)s
GROUP BY p.parent_asin, p.title
ORDER BY p.title
"""

GET_REVIEW = """
SELECT review_id, parent_asin, rating, title, body, reviewed_at, verified_purchase, helpful_vote
FROM reviews
WHERE review_id = %(review_id)s AND snapshot_id = %(snapshot_id)s
"""


class Product(BaseModel):
    parent_asin: str
    title: str
    review_count: int


class Review(BaseModel):
    review_id: str
    parent_asin: str
    rating: int
    title: str
    body: str
    reviewed_at: datetime
    verified_purchase: bool
    helpful_vote: int


SettingsDep = Annotated[Settings, Depends(get_settings)]


def get_connection(settings: SettingsDep) -> Iterator[psycopg.Connection]:
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        yield conn


ConnectionDep = Annotated[psycopg.Connection, Depends(get_connection)]


@router.get("/products")
def list_products(conn: ConnectionDep, settings: SettingsDep) -> list[Product]:
    with conn.cursor(row_factory=class_row(Product)) as cursor:
        return cursor.execute(LIST_PRODUCTS, {"snapshot_id": settings.snapshot_id}).fetchall()


@router.get("/reviews/{review_id}")
def get_review(review_id: str, conn: ConnectionDep, settings: SettingsDep) -> Review:
    params = {"review_id": review_id, "snapshot_id": settings.snapshot_id}
    with conn.cursor(row_factory=class_row(Review)) as cursor:
        review = cursor.execute(GET_REVIEW, params).fetchone()
    if review is None:
        raise HTTPException(status_code=404, detail="Review not found")
    return review