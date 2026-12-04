"""Record each ingested message or daily copy once, in the transaction that creates its task."""
from sqlalchemy import insert, literal, select
from sqlalchemy.orm import Session

from app.models.task import Task, TaskSourceReceipt


def claim_task_source(db: Session, key: str, copy_source_id: int | None = None) -> bool:
    statement = insert(TaskSourceReceipt)
    if copy_source_id is None:
        statement = statement.values(source_key=key)
    else:
        # A concurrently deleted source must not produce a copy from stale ORM data.
        statement = statement.from_select(
            ["source_key", "copy_source_id"],
            select(literal(key), Task.id).where(Task.id == copy_source_id),
        )
    # Only a successful insert claims the primary key. The receipt and new task
    # commit together, or both roll back so a later retry can finish the work.
    statement = statement.prefix_with("OR IGNORE", dialect="sqlite").prefix_with("IGNORE", dialect="mysql")
    return db.execute(statement).rowcount == 1
