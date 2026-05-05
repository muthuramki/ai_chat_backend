import asyncio
import aiomysql
from app.core.database import get_connection_pool
from app.core.internal_db import init_db

async def test():
    await init_db()
    try:
        pool = await get_connection_pool(2)
        async with pool.acquire() as conn:
            print("Successfully connected to MySQL!")
    except Exception as e:
        print(f"Error: {e}")

if __name__ == "__main__":
    asyncio.run(test())
