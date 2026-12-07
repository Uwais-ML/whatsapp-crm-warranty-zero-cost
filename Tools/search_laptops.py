import re
from typing import Any

from Backend.database import get_db_connection
from Database.seed_catalog import ensure_laptop_catalog

_STOP_WORDS = {
    "a", "an", "and", "available", "below", "best", "budget", "for", "i",
    "in", "inr", "laptop", "laptops", "max", "me", "need", "of", "or",
    "please", "price", "rs", "rupees", "show", "stock", "under", "upto",
    "want", "with",
}


def search_laptops(
    query: str = "",
    brand: str = "",
    min_price: int | None = None,
    max_price: int | None = None,
    limit: int = 6,
) -> dict[str, Any]:
    """Search live laptop stock and 6M/18M/36M warranty pricing in laptop_catalog."""
    connection_iterator = get_db_connection()
    conn = next(connection_iterator)
    try:
        ensure_laptop_catalog(conn)
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT brand, model, processor, ram, ssd, screen, graphics,
                       SUM(qty)::int AS qty, rate_6m, rate_18m, rate_36m
                FROM laptop_catalog
                WHERE qty > 0
                GROUP BY brand, model, processor, ram, ssd, screen, graphics,
                         rate_6m, rate_18m, rate_36m
                ORDER BY rate_6m ASC, brand ASC, model ASC;
                """
            )
            rows = cursor.fetchall()
    finally:
        connection_iterator.close()

    normalized_brand = brand.strip().lower()
    tokens = [
        tok
        for tok in re.sub(r"[^\w\s]", " ", query.lower()).split()
        if tok
        and tok not in _STOP_WORDS
        and not re.fullmatch(r"\d+k", tok)
        and not (tok.isdigit() and int(tok) >= 1000)
    ]

    matches: list[dict[str, Any]] = []
    for row in rows:
        row_brand, model, processor, ram, ssd, screen, graphics, qty, r6, r18, r36 = row
        if normalized_brand and normalized_brand not in row_brand.lower():
            continue
        if min_price is not None and r6 < min_price:
            continue
        if max_price is not None and r6 > max_price:
            continue
        if tokens:
            compact = f"{row_brand} {model} {processor} {ram} {ssd} {screen} {graphics}".lower().replace(" ", "")
            if not all(tok in compact for tok in tokens):
                continue
        matches.append(
            {
                "brand": row_brand,
                "model": model,
                "processor": processor,
                "ram": ram,
                "ssd": ssd,
                "screen": screen,
                "graphics": graphics,
                "qty": qty,
                "rate_6m": r6,
                "rate_18m": r18,
                "rate_36m": r36,
            }
        )

    capped_limit = max(1, min(limit, 12))
    return {
        "total_matches": len(matches),
        "laptops": matches[:capped_limit],
    }
