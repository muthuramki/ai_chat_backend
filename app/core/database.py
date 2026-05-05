import aiomysql
from app.core.security import decrypt_password
from app.core.internal_db import get_connection_by_id
from fastapi import HTTPException

# Cache for connection pools: {connection_id: pool}
_pools = {}

async def get_connection_pool(connection_id: int):
    global _pools
    
    if connection_id in _pools:
        return _pools[connection_id]
    
    # Fetch config from internal DB
    config = await get_connection_by_id(connection_id)
    if not config:
        raise HTTPException(status_code=404, detail="Database connection configuration not found.")
    
    try:
        if config.get('db_type') == 'sqlite':
            # For SQLite, 'database_name' is the filename. We'll store them in a 'data' folder.
            import os
            if not os.path.exists('data'): os.makedirs('data')
            db_path = os.path.join('data', config['database_name'])
            
            # Since SQLite doesn't really have pools in the same way as MySQL for aiosqlite,
            # we'll return a mock pool-like object or just handle it in the query logic.
            # Actually, let's just return the path or a connection creator.
            # To keep it consistent, we'll store a special marker.
            _pools[connection_id] = {"type": "sqlite", "path": db_path}
            return _pools[connection_id]

        pool = await aiomysql.create_pool(
            host=config['host'],
            port=config['port'],
            db=config['database_name'],
            user=config['username'],
            password=decrypt_password(config['password']),
            autocommit=True,
            minsize=1,
            maxsize=5,
        )
        _pools[connection_id] = pool
        return pool
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to connect to database: {str(e)}")

async def close_all_pools():
    global _pools
    for pool in _pools.values():
        if isinstance(pool, dict) and pool.get("type") == "sqlite":
            continue
        pool.close()
        await pool.wait_closed()
    _pools = {}

# Legacy support (can be removed later)
async def get_pool():
    # This could either return a default pool or raise error
    # For now, let's just raise error to find where it's still used
    raise RuntimeError("Use get_connection_pool(connection_id) instead of get_pool()")
