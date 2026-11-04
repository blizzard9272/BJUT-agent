"""Import explicitly reviewed local JSON snapshots, without any network access."""

import argparse
from contextlib import closing
from datetime import date, datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, field_validator

from persistence.storage import DEFAULT_DB_PATH, DocumentConflict, connect, init_db


class DocumentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str
    body: str
    url: str
    published_at: date | None = None

    @field_validator("title", "body")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value:
            raise ValueError("title/body must not be empty")
        return value

    @field_validator("url")
    @classmethod
    def public_school_url(cls, value: str) -> str:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower()
        if (parts.scheme not in {"https", "http"} or parts.username or parts.password
                or not (host == "bjut.edu.cn" or host.endswith(".bjut.edu.cn"))
                or parts.port not in {None, 80, 443}):
            raise ValueError("expected a public bjut.edu.cn HTTP(S) article URL")
        # Drop browser-only fragments; keep paths/queries intact.
        return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path, parts.query, ""))

    def fingerprint(self) -> str:
        payload = json.dumps(self.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return sha256(payload.encode("utf-8")).hexdigest()


def import_documents(documents: list[DocumentInput], db_path: Path = DEFAULT_DB_PATH) -> list[dict]:
    init_db(db_path)
    outcomes = []
    # Reserve the writer before checking URLs, so concurrent importers cannot race.
    # Any conflict rolls the entire batch back, including earlier new rows.
    with closing(connect(db_path)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        for document in documents:
            fingerprint = document.fingerprint()
            existing = connection.execute(
                "SELECT id, content_fingerprint FROM documents WHERE source_kind = 'web' AND url = ?",
                (document.url,),
            ).fetchone()
            if existing is not None:
                if existing["content_fingerprint"] != fingerprint:
                    raise DocumentConflict(
                        f"URL conflict: {document.url} (id={existing['id']}); batch rolled back, existing data unchanged"
                    )
                outcomes.append({"id": existing["id"], "url": document.url, "status": "skipped"})
                continue
            cursor = connection.execute(
                "INSERT INTO documents (title, body, source_kind, url, published_at, collected_at, content_fingerprint) "
                "VALUES (?, ?, 'web', ?, ?, ?, ?)",
                (document.title, document.body, document.url,
                 document.published_at.isoformat() if document.published_at else None,
                 datetime.now(timezone.utc).isoformat(), fingerprint),
            )
            outcomes.append({"id": cursor.lastrowid, "url": document.url, "status": "inserted"})
    return outcomes


def main() -> int:
    parser = argparse.ArgumentParser(description="Import reviewed school document JSON; duplicate URLs never overwrite.")
    parser.add_argument("snapshot", type=Path, help="UTF-8 JSON array of title, body, url, published_at (nullable)")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite file (default: backend/data/bjut.sqlite3)")
    args = parser.parse_args()
    try:
        payload = json.loads(args.snapshot.read_text(encoding="utf-8-sig"))
        if not isinstance(payload, list) or not payload:
            raise ValueError("snapshot must be a nonempty JSON array")
        documents = [DocumentInput.model_validate(row) for row in payload]
        outcomes = import_documents(documents, args.db.resolve())
    except (ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps({"database": str(args.db.resolve()), "results": outcomes}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
