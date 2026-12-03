# Document Loaders & Core
from contextlib import closing
import hashlib
import math
import os
import re
from collections.abc import Sequence
from pathlib import Path

from pypdf import PdfReader
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from google import genai
from dotenv import load_dotenv

import psycopg2

from Database.DB_initiate import DBInititate


class Chunking:
    def __init__(
        self,
        db_url: str,
        chunk_size: int = 1000,
        chunk_overlap: int = 50,
        parent_chunk_size: int = 2000,
    ):
        if parent_chunk_size < chunk_size:
            raise ValueError("parent_chunk_size must be at least chunk_size.")
        if chunk_overlap >= chunk_size:
            raise ValueError("chunk_overlap must be smaller than chunk_size.")
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.parent_chunk_size = parent_chunk_size
        self.db_url = db_url
        self._schema_ready = False

    def embedding(self, text:str)-> Sequence[float]:
        load_dotenv(Path(__file__).resolve().parents[1] / ".env")
        api_key = (
            os.getenv("GEMINI_API_KEY")
            or os.getenv("GOOGLE_API_KEY")
            or os.getenv("EMBEDDING")
        )
        client = genai.Client(api_key=api_key) if api_key else genai.Client()

        result = client.models.embed_content(
        model="gemini-embedding-2",
        contents=text
        )
        return result.embeddings[0].values

    def ensure_schema(self) -> None:
        if not self._schema_ready:
            if not DBInititate(self.db_url).define_schema():
                raise RuntimeError("Could not initialize the PostgreSQL schema.")
            self._schema_ready = True

    def hash(self, text: str) -> str:
        normalized_text = re.sub(r"\s+", " ", text).strip()
        return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()

    def hash_measure(self, text1: str, text2: str) -> bool:
        return self.hash(text1) == self.hash(text2)

    def is_duplicate(self, conn, document_key: str, document_hash: str) -> bool:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM pdf_parents
                    WHERE document_key = %s AND document_hash = %s
                );
                """,
                (document_key, document_hash),
            )
            result = cursor.fetchone()
        if result is None:
            raise RuntimeError("Could not check for a duplicate document.")
        return result[0]

    def load(self, file_path: str, document_key: str) -> list[Document]:
        if not document_key.strip():
            raise ValueError("document_key must not be empty.")

        if file_path.lower().endswith(".pdf"):
            reader = PdfReader(file_path)
            documents = [
                Document(
                    page_content=page.extract_text() or "",
                    metadata={"source": file_path, "page": idx},
                )
                for idx, page in enumerate(reader.pages)
            ]
        elif file_path.lower().endswith(".txt"):
            documents = [
                Document(
                    page_content=Path(file_path).read_text(encoding="utf-8"),
                    metadata={"source": file_path},
                )
            ]
        else:
            raise ValueError("Unsupported file format. Please provide a PDF or TXT File.")

        document_text = "\n".join(document.page_content for document in documents)
        document_hash = self.hash(document_text)

        self.ensure_schema()
        with closing(psycopg2.connect(self.db_url)) as conn:
            if self.is_duplicate(conn, document_key, document_hash):
                return []

        for document in documents:
            document.metadata["document_key"] = document_key
            document.metadata["document_hash"] = document_hash
        return documents

    def split_documents(
        self,
        documents: Sequence[Document],
    ) -> tuple[list[Document], list[Document]]:
        parent_splitter = RecursiveCharacterTextSplitter(
            chunk_size=self.parent_chunk_size,
            chunk_overlap=self.chunk_overlap,
        )
        child_splitter = RecursiveCharacterTextSplitter(
            chunk_size=self.chunk_size,
            chunk_overlap=self.chunk_overlap,
        )

        parents = []
        children = []
        for document in documents:
            for parent in parent_splitter.split_documents([document]):
                parent_index = len(parents)
                parent.metadata["parent_index"] = parent_index
                parents.append(parent)
                for child in child_splitter.split_documents([parent]):
                    child.metadata["parent_index"] = parent_index
                    children.append(child)

        return parents, children

    def replace_document_hierarchy(
        self,
        document_key: str,
        document_hash: str,
        parents: Sequence[Document],
        children: Sequence[tuple[Document, Sequence[float]]],
    ) -> bool:
        if not document_key.strip():
            raise ValueError("document_key must not be empty.")
        if not parents or not children:
            raise ValueError("Refusing to replace a document with no parent or child chunks.")

        child_rows = []
        for child, embedding in children:
            parent_index = child.metadata.get("parent_index")
            if not isinstance(parent_index, int) or not 0 <= parent_index < len(parents):
                raise ValueError("Each child must reference a valid parent_index.")
            vector_values = [float(value) for value in embedding]
            if not vector_values or not all(map(math.isfinite, vector_values)):
                raise ValueError("Each chunk must have a non-empty, finite embedding.")
            vector = "[" + ",".join(format(value, ".17g") for value in vector_values) + "]"
            child_rows.append(
                (document_key, document_hash, parent_index, child.page_content, vector)
            )

        self.ensure_schema()
        with closing(psycopg2.connect(self.db_url)) as conn:
            with conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        """
                        SELECT EXISTS (
                            SELECT 1
                            FROM pdf_parents
                            WHERE document_key = %s AND document_hash = %s
                        );
                        """,
                        (document_key, document_hash),
                    )
                    result = cursor.fetchone()
                    if result is None:
                        raise RuntimeError("Could not check the current document version.")
                    if result[0]:
                        return False

                    cursor.execute(
                        "DELETE FROM pdf_chunks WHERE document_key = %s;",
                        (document_key,),
                    )
                    cursor.execute(
                        "DELETE FROM pdf_parents WHERE document_key = %s;",
                        (document_key,),
                    )

                    parent_ids = []
                    for parent_index, parent in enumerate(parents):
                        cursor.execute(
                            """
                            INSERT INTO pdf_parents
                                (document_key, document_hash, parent_index, content)
                            VALUES (%s, %s, %s, %s)
                            RETURNING id;
                            """,
                            (
                                document_key,
                                document_hash,
                                parent_index,
                                parent.page_content,
                            ),
                        )
                        result = cursor.fetchone()
                        if result is None:
                            raise RuntimeError("Could not save a parent chunk.")
                        parent_ids.append(result[0])

                    cursor.executemany(
                        """
                        INSERT INTO pdf_chunks
                            (document_key, document_hash, parent_id, chunk, embedding)
                        VALUES (%s, %s, %s, %s, %s::vector);
                        """,
                        [
                            (
                                document_key,
                                document_hash,
                                parent_ids[parent_index],
                                chunk_text,
                                vector,
                            )
                            for (
                                document_key,
                                document_hash,
                                parent_index,
                                chunk_text,
                                vector,
                            ) in child_rows
                        ],
                    )
        return True