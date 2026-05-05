from fastapi import APIRouter, HTTPException, Depends, Header
from app.core.dependencies import get_db_pool
from app.core.internal_db import log_audit
from app.schemas.db_schema import SchemaResponse

router = APIRouter(prefix="/schema", tags=["schema"])

@router.get("", response_model=SchemaResponse)
async def get_schema(
    pool = Depends(get_db_pool),
    x_connection_id: int = Header(..., alias="X-Connection-ID")
):
    """
    Return list of tables and column names for the selected connection.
    Supports MySQL pools (aiomysql) and local SQLite connections.
    """
    try:
        # SQLite handling
        if isinstance(pool, dict) and pool.get("type") == "sqlite":
            import aiosqlite
            async with aiosqlite.connect(pool["path"]) as conn:
                async with conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ) as cur:
                    rows = await cur.fetchall()
                    tables = [r[0] for r in rows]

                schema = {}
                for table in tables:
                    async with conn.execute(
                        f"PRAGMA table_info('{table}')"
                    ) as col_cur:
                        cols = await col_cur.fetchall()
                        # column name is at index 1
                        schema[table] = [c[1] for c in cols]
        else:
            # MySQL handling
            async with pool.acquire() as conn:
                async with conn.cursor() as cur:
                    await cur.execute("SHOW TABLES")
                    tables = [row[0] for row in await cur.fetchall()]

                    schema = {}
                    for table in tables:
                        await cur.execute(f"DESCRIBE `{table}`")
                        cols = [row[0] for row in await cur.fetchall()]
                        schema[table] = cols

        await log_audit(x_connection_id, "FETCH_SCHEMA", None, "SUCCESS")
        return SchemaResponse(tables=tables, schema=schema)

    except Exception as e:
        await log_audit(
            x_connection_id, "FETCH_SCHEMA", None, f"FAILED: {str(e)}"
        )
        raise HTTPException(status_code=500, detail=f"DB Error: {str(e)}")
