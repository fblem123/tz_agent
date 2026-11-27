from uuid import uuid4

from database import workspace_session
from models import AssistantChunk, AssistantDocument
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError


class DuplicateDocument(Exception):
    pass


class DocumentNotFound(Exception):
    pass


def _metadata(row):
    return {"id": row.id, "title": row.title, "filename": row.filename, "digest": row.digest,
            "created_at": row.created_at, "updated_at": row.updated_at}


def list_documents():
    with workspace_session() as db:
        rows = db.scalars(select(AssistantDocument).order_by(AssistantDocument.updated_at.desc(), AssistantDocument.id))
        return [_metadata(row) for row in rows]


def get_document(document_id):
    with workspace_session() as db:
        row = db.get(AssistantDocument, document_id)
        if row is None:
            raise DocumentNotFound()
        return {**_metadata(row), "content": row.content}


def _lock_document(db, document_id):
    # SQLite has no SELECT FOR UPDATE. Acquire its write lock before reading.
    if db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    row = db.get(AssistantDocument, document_id, with_for_update=True)
    if row is None:
        raise DocumentNotFound()
    return row


def save_document(title, filename, content, digest, chunks, document_id=None):
    try:
        with workspace_session() as db, db.begin():
            if document_id is None:
                row = AssistantDocument(id=str(uuid4()))
                db.add(row)
            else:
                row = _lock_document(db, document_id)
                db.execute(delete(AssistantChunk).where(AssistantChunk.document_id == document_id))
            row.title, row.filename, row.content, row.digest = title, filename, content, digest
            db.flush()
            for ordinal, chunk in enumerate(chunks):
                db.add(AssistantChunk(document_id=row.id, ordinal=ordinal, **chunk))
            return _metadata(row)
    except IntegrityError as exc:
        if (getattr(getattr(exc.orig, "diag", None), "constraint_name", None) == "uq_assistant_documents_digest"
                or str(exc.orig) == "UNIQUE constraint failed: assistant_documents.digest"):
            raise DuplicateDocument() from None
        raise


def delete_document(document_id):
    with workspace_session() as db, db.begin():
        row = _lock_document(db, document_id)
        db.execute(delete(AssistantChunk).where(AssistantChunk.document_id == document_id))
        db.delete(row)


def search_chunks(query_terms=None):
    statement = (select(AssistantChunk, AssistantDocument.title, AssistantDocument.filename, AssistantDocument.digest)
                 .join(AssistantDocument))
    if query_terms is not None:
        statement = statement.where(or_(*(
            AssistantChunk.terms.contains(f" {term} ") for term in sorted(query_terms)
        )))
    with workspace_session() as db:
        yield from db.execute(statement.execution_options(yield_per=64))


def neighboring_chunks(seeds):
    if not seeds:
        return []
    with workspace_session() as db:
        return db.execute(
            select(AssistantChunk, AssistantDocument.title, AssistantDocument.filename, AssistantDocument.digest)
            .join(AssistantDocument)
            .where(or_(*(
                (AssistantChunk.document_id == document_id)
                & (AssistantDocument.digest == digest)
                & (AssistantChunk.heading == heading)
                & (AssistantChunk.ordinal.in_([ordinal - 1, ordinal + 1]))
                for document_id, digest, heading, ordinal in seeds
            )))
        ).all()
