import asyncio
import aiosqlite

async def check():
    async with aiosqlite.connect("internal.db") as db:
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = await cursor.fetchall()
        print("Tables in internal.db:", [t[0] for t in tables])

asyncio.run(check())
