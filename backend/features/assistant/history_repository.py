"""Assistant question and answer history scoped to the current ledger."""
from database import workspace_session
from models import AssistantTurn
from sqlalchemy import func, select


def list_conversations():
    with workspace_session() as db:
        groups = select(
            func.min(AssistantTurn.id).label("first_turn"),
            func.max(AssistantTurn.id).label("last_turn"),
            func.max(AssistantTurn.created_at).label("updated_at"),
        ).group_by(AssistantTurn.conversation_id).subquery()
        rows = db.execute(
            select(AssistantTurn.conversation_id, AssistantTurn.question, groups.c.updated_at)
            .join(groups, AssistantTurn.id == groups.c.first_turn)
            .order_by(groups.c.last_turn.desc())
        )
        return [{"id": row.conversation_id, "title": row.question[:80], "updated_at": row.updated_at}
                for row in rows]


def conversation_turns(conversation_id):
    with workspace_session() as db:
        rows = db.scalars(select(AssistantTurn)
                          .where(AssistantTurn.conversation_id == str(conversation_id))
                          .order_by(AssistantTurn.id))
        return [{"id": row.id, "question": row.question, "result": row.result} for row in rows]


def recent_knowledge_context(conversation_id):
    with workspace_session() as db:
        rows = db.execute(select(AssistantTurn.question, AssistantTurn.result)
                          .where(AssistantTurn.conversation_id == str(conversation_id))
                          .order_by(AssistantTurn.id.desc()).limit(4))
        return next(((question, result.get("knowledge_topic", question)) for question, result in rows
                     if result.get("citations")), None)


def save_turn(conversation_id, question, result):
    with workspace_session() as db, db.begin():
        row = AssistantTurn(conversation_id=str(conversation_id), question=question, result=result)
        db.add(row)
        db.flush()
        return row.id
