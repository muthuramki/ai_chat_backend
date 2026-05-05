from fastapi import APIRouter, HTTPException, Depends
from typing import List
import aiomysql
from app.schemas.db_schema import ConnectionConfig, ConnectionResponse, ConnectionTestRequest
from app.core.internal_db import add_connection, get_connections, delete_connection
from app.core.security import encrypt_password, get_current_user

router = APIRouter(prefix="/connections", tags=["connections"])

@router.post("/test")
async def test_connection(req: ConnectionTestRequest):
    try:
        conn = await aiomysql.connect(
            host=req.host,
            port=req.port,
            user=req.username,
            password=req.password,
            db=req.database_name,
            connect_timeout=10
        )
        conn.close()
        return {"status": "success", "message": "Connection successful"}
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Connection failed: {str(e)}")

@router.post("")
async def create_connection(
    config: ConnectionConfig,
    current_user: dict = Depends(get_current_user)
):
    owner_id = current_user.get("user_id")

    if not owner_id:
        raise HTTPException(status_code=401, detail="Invalid user")

    config_dict = config.dict()
    config_dict["password"] = encrypt_password(config.password)

    await add_connection(config_dict, owner_id)

    return {"status": "success", "message": "Connection saved"}

@router.get("", response_model=List[ConnectionResponse])
async def list_connections(current_user: dict = Depends(get_current_user)):
    owner_id = current_user.get("user_id")

    if not owner_id:
        raise HTTPException(status_code=401, detail="Invalid user")

    return await get_connections(owner_id)

@router.delete("/{conn_id}")
async def remove_connection(
    conn_id: int,
    current_user: dict = Depends(get_current_user)
):
    owner_id = current_user.get("user_id")

    if not owner_id:
        raise HTTPException(status_code=401, detail="Invalid user")

    await delete_connection(conn_id)

    return {"status": "success", "message": "Connection deleted"}