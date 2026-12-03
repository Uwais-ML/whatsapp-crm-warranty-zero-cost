import os
from collections.abc import Iterator
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from fastapi import HTTPException

from Database.DB_initiate import DBInititate

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

_initialized_database_url: str | None = None


def get_db_connection() -> Iterator[psycopg2.extensions.connection]:
    global _initialized_database_url

    db_url = os.getenv("DATABASE_URL") or os.getenv("Database_URL")
    if not db_url:
        raise HTTPException(status_code=503, detail="DATABASE_URL is not configured.")

    if _initialized_database_url != db_url:
        if not DBInititate(db_url).define_schema():
            raise HTTPException(status_code=503, detail="Could not initialize the database.")
        _initialized_database_url = db_url

    try:
        connection = psycopg2.connect(db_url)
    except psycopg2.Error as error:
        raise HTTPException(status_code=503, detail="Database connection failed.") from error

    try:
        yield connection
    finally:
        connection.close()
