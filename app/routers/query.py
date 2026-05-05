from fastapi import APIRouter, HTTPException, Depends, Header
from app.core.dependencies import get_db_pool, get_db_role
from app.core.internal_db import log_audit
from app.schemas.db_schema import QueryRequest, QueryResponse
import re
import aiomysql

router = APIRouter(prefix="/query", tags=["query"])

BLOCKED = re.compile(
    r"\b(insert|update|delete|drop|alter|truncate|create|grant|revoke|exec|execute)\b",
    re.IGNORECASE,
)

@router.post("", response_model=QueryResponse)
async def run_query(
    req: QueryRequest, 
    pool = Depends(get_db_pool), 
    role = Depends(get_db_role),
    x_connection_id: int = Header(..., alias="X-Connection-ID")
):
    sql = req.sql.strip()
    
    # RBAC check
    if role == "read_only":
        if not sql.lower().startswith("select"):
            await log_audit(x_connection_id, "RAW_QUERY", sql, "BLOCKED (RBAC)")
            raise HTTPException(status_code=403, detail="Only SELECT queries allowed for Read-Only role.")
        
        # Additional safety for Read-Only: block destructive keywords even in complex queries
        if BLOCKED.search(sql):
            await log_audit(x_connection_id, "RAW_QUERY", sql, "BLOCKED (UNSAFE)")
            raise HTTPException(status_code=400, detail="Potentially unsafe query blocked for Read-Only access.")
    
    # Determine if the pool is SQLite or MySQL
    if isinstance(pool, dict) and pool.get('type') == 'sqlite':
        # Use aiosqlite directly
        import aiosqlite
        async with aiosqlite.connect(pool['path']) as conn:
            async with conn.execute(sql) as cur:
                rows = await cur.fetchmany(200)
        # Convert rows to dicts
        serialized = [dict(row) for row in rows]
        await log_audit(x_connection_id, "RAW_QUERY", sql, "SUCCESS (SQLITE)")
        return QueryResponse(rows=serialized, row_count=len(serialized), sql=sql)
    # Existing MySQL logic below
