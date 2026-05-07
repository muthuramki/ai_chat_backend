from fastapi import APIRouter, HTTPException, Depends
from typing import List
import aiomysql
from app.schemas.db_schema import ConnectionConfig, ConnectionResponse, ConnectionTestRequest
from app.core.internal_db import add_connection, get_connections, delete_connection as db_delete_connection, get_connection_by_id
from app.core.security import encrypt_password, get_current_user

router = APIRouter(prefix="/connections", tags=["connections"])


async def validate_db_exists(host, port, username, password, database_name, db_type="mysql"):
    """Helper to verify if a database exists on the target server."""
    if db_type == "sqlite":
        return True
        
    conn = None
    try:
        conn = await aiomysql.connect(
            host=host,
            port=port,
            user=username,
            password=password,
            connect_timeout=5
        )
        async with conn.cursor() as cursor:
            await cursor.execute("SHOW DATABASES LIKE %s", (database_name,))
            result = await cursor.fetchone()
            if not result:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown schema: database '{database_name}' does not exist on this server."
                )
        return True
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(
            status_code=400, 
            detail=f"Connection failed: {str(e)}"
        )
    finally:
        if conn:
            conn.close()


@router.post("/test")
async def test_connection(req: ConnectionTestRequest):
    await validate_db_exists(
        req.host, req.port, req.username, req.password, req.database_name, req.db_type
    )
    return {"status": "success", "message": "Connection successful"}


@router.post("")
async def create_connection(
    config: ConnectionConfig,
    current_user: dict = Depends(get_current_user)
):
    owner_id = current_user.get("user_id")
    if not owner_id:
        raise HTTPException(status_code=401, detail="Invalid user")

    # MANDATORY: Validate before saving
    await validate_db_exists(
        config.host, 
        config.port, 
        config.username, 
        config.password, 
        config.database_name,
        config.db_type
    )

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
async def delete_saved_connection(
    conn_id: int, 
    current_user: dict = Depends(get_current_user)
):
    """Delete a saved connection from the internal list."""
    owner_id = current_user.get("user_id")
    if not owner_id:
        raise HTTPException(status_code=401, detail="Invalid user")
    
    # Security: check if the connection belongs to the user
    conn = await get_connection_by_id(conn_id)
    if not conn or conn.get('owner_id') != owner_id:
        raise HTTPException(status_code=404, detail="Connection not found or access denied")

    await db_delete_connection(conn_id)
    return {"status": "success", "message": "Connection removed"}