import uuid  # Standard library type for unique conversation IDs
from app.db import connection  # Database connection context manager
from app.config import settings  # Cached application settings


def history(tenant: str, conversation_id: uuid.UUID):
    # Fetch the most recent chat messages for a conversation, then re-order them oldest-to-newest
    # Multiply memory_turns by 2 because each turn has both a 'user' and an 'assistant' message
    with connection() as conn:
        rows = conn.execute(
            """SELECT role,content FROM (
            SELECT id,role,content,created_at FROM chat_messages
            WHERE tenant_id=%s AND conversation_id=%s ORDER BY id DESC LIMIT %s
        ) recent ORDER BY id ASC""",
            (tenant, conversation_id, settings().memory_turns * 2),
        ).fetchall()
    return rows


def save_turn(tenant: str, conversation_id: uuid.UUID, question: str, response: str):
    # Save both the user's question and the assistant's reply in one insert statement
    with connection() as conn:
        conn.execute(
            """INSERT INTO chat_messages(tenant_id,conversation_id,role,content)
                        VALUES (%s,%s,'user',%s),(%s,%s,'assistant',%s)""",
            (tenant, conversation_id, question, tenant, conversation_id, response),
        )


def list_messages(tenant: str, conversation_id: uuid.UUID):
    # Return up to 100 messages in a conversation in chronological (oldest-to-newest) order
    with connection() as conn:
        return conn.execute(
            """SELECT role,content,created_at FROM chat_messages
          WHERE tenant_id=%s AND conversation_id=%s ORDER BY id ASC LIMIT 100""",
            (tenant, conversation_id),
        ).fetchall()