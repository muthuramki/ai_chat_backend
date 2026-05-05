import aiosqlite

DB_PATH = "internal.db"

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:

        # Create table if not exists
        await db.execute("""
            CREATE TABLE IF NOT EXISTS connections (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                host TEXT NOT NULL,
                port INTEGER NOT NULL,
                username TEXT NOT NULL,
                password TEXT NOT NULL,
                database_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'read_only'
            )
        """)

        # ✅ Add owner_id column if missing
        cursor = await db.execute("PRAGMA table_info(connections)")
        columns = [col[1] for col in await cursor.fetchall()]

        if "owner_id" not in columns:
            await db.execute("ALTER TABLE connections ADD COLUMN owner_id INTEGER")
        
        if "db_type" not in columns:
            await db.execute("ALTER TABLE connections ADD COLUMN db_type TEXT DEFAULT 'mysql'")

        # Users table
        await db.execute("""
            CREATE TABLE IF NOT EXISTS app_users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT DEFAULT 'admin',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Audit Logs table
        await db.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                connection_id INTEGER,
                action TEXT NOT NULL,
                query_text TEXT,
                status TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        await db.commit()

# ---------------- USERS ----------------

async def create_app_user(username, password_hash, role='admin'):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO app_users (username, password_hash, role) VALUES (?, ?, ?)",
            (username, password_hash, role)
        )
        await db.commit()

async def get_app_user(username):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM app_users WHERE username = ?",
            (username,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

# ---------------- CONNECTIONS ----------------

async def add_connection(config: dict, owner_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO connections (
                name, host, port, username, password, database_name, role, owner_id, db_type
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            config['name'],
            config['host'],
            config.get('port', 3306),
            config['username'],
            config['password'],
            config['database_name'],
            config.get('role', 'read_only'),
            owner_id,
            config.get('db_type', 'mysql')
        ))
        await db.commit()

async def get_connections(owner_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("""
            SELECT id, name, host, port, username, database_name, role, db_type
            FROM connections
            WHERE owner_id = ?
        """, (owner_id,))
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]

async def delete_connection(conn_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM connections WHERE id = ?", (conn_id,))
        await db.commit()


async def get_connection_by_id(conn_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM connections WHERE id = ?",
            (conn_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None
async def log_audit(connection_id: int, action: str, query_text: str, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO audit_logs (connection_id, action, query_text, status)
            VALUES (?, ?, ?, ?)
        """, (connection_id, action, query_text, status))
        await db.commit()