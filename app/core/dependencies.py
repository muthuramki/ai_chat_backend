from fastapi import Header, HTTPException
from app.core.database import get_connection_pool
from app.core.internal_db import get_connection_by_id

async def get_db_pool(x_connection_id: int = Header(..., alias="X-Connection-ID")):
    try:
        pool = await get_connection_pool(x_connection_id)
        return pool
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))

async def get_db_role(x_connection_id: int = Header(..., alias="X-Connection-ID")):
    config = await get_connection_by_id(x_connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Connection not found")
    return config['role']
