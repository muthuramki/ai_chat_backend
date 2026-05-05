from fastapi import APIRouter, Depends, Header, HTTPException
from app.core.dependencies import get_db_pool
from app.core.internal_db import log_audit
from app.schemas.db_schema import AuditLogResponse
from typing import List

router = APIRouter(prefix="/audit", tags=["audit"])

@router.get("", response_model=List[AuditLogResponse])
async def get_audit_logs(
    pool = Depends(get_db_pool),
    x_connection_id: int = Header(..., alias="X-Connection-ID"),
):
    """Return audit log entries for the given connection.
    
    The logs are stored in the internal SQLite DB. We query the `audit_logs` table
    filtered by `connection_id` and order by `created_at` descending.
    """
    # Use aiosqlite directly, because pools for MySQL won't be used here.
    if isinstance(pool, dict) and pool.get("type") == "sqlite":
        import aiosqlite
        async with aiosqlite.connect(pool["path"]) as db:
            db.row_factory = aiosqlite.Row
            cursor = await db.execute(
                "SELECT id, connection_id, action, query_text, status, created_at FROM audit_logs WHERE connection_id = ? ORDER BY created_at DESC",
                (x_connection_id,)
            )
            rows = await cursor.fetchall()
            return [AuditLogResponse(**dict(row)) for row in rows]
    else:
        # For MySQL pools we can run a simple query.
        async with pool.acquire() as conn:
            async with conn.cursor() as cur:
                await cur.execute(
                    "SELECT id, connection_id, action, query_text, status, created_at FROM audit_logs WHERE connection_id = %s ORDER BY created_at DESC",
                    (x_connection_id,)
                )
                rows = await cur.fetchall()
                # rows are tuples, map to dict
                keys = ["id", "connection_id", "action", "query_text", "status", "created_at"]
                return [AuditLogResponse(**dict(zip(keys, row))) for row in rows]
