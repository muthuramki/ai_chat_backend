from fastapi import APIRouter, HTTPException, Depends, Header
from app.core.dependencies import get_db_pool, get_db_role
from app.core.internal_db import log_audit, get_connection_by_id
from app.core.config import settings
from app.schemas.db_schema import AIPromptRequest, AIPromptResponse
import aiomysql
import json
import re
from groq import Groq

router = APIRouter(prefix="/ai", tags=["ai"])

# Blocks destructive DDL for all roles.
# ALTER TABLE ... DROP COLUMN is still permitted (doesn't match this pattern).
BLOCKED = re.compile(
    r"\b(drop\s+table|drop\s+database|drop\s+schema|grant|revoke)\b",
    re.IGNORECASE,
)

_groq_client: Groq | None = None


def get_groq_client() -> Groq:
    global _groq_client
    if _groq_client is None:
        _groq_client = Groq(api_key=settings.GROQ_API_KEY)
    return _groq_client


GROQ_MODELS = [
    "llama-3.3-70b-versatile",
    "llama-3.1-8b-instant",
    "gemma2-9b-it",
]


async def fetch_schema_context(pool, conn_name: str):
    if isinstance(pool, dict) and pool.get("type") == "sqlite":
        import aiosqlite
        async with aiosqlite.connect(pool["path"]) as conn:
            async with conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ) as cur:
                tables = [r[0] for r in await cur.fetchall()]

            lines = [f"Database: {conn_name}\nTables:"]
            for table in tables:
                async with conn.execute(f"PRAGMA table_info('{table}')") as col_cur:
                    cols = await col_cur.fetchall()
                    col_text = ", ".join(
                        f"{c[1]} ({c[2]}{' [MANDATORY]' if c[3] else ''})" for c in cols
                    )
                    lines.append(f"{table}: {col_text}")
        return "\n".join(lines), tables

    async with pool.acquire() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SHOW TABLES")
            tables = [row[0] for row in await cur.fetchall()]
            lines = [f"Database: {conn_name}\nTables:"]
            for table in tables:
                await cur.execute(f"DESCRIBE `{table}`")
                cols = await cur.fetchall()

                def is_required(c):
                    return c[2] == "NO" and c[4] is None and "auto_increment" not in c[5].lower()

                col_text = ", ".join(
                    f"{c[0]} ({c[1]}{' [MANDATORY]' if is_required(c) else ''})" for c in cols
                )
                lines.append(f"{table}: {col_text}")
    return "\n".join(lines), tables


def _call_groq(messages: list, temperature: float = 0.1) -> str:
    """Call Groq with automatic model fallback on rate-limit errors."""
    client = get_groq_client()
    last_err = None
    for model in GROQ_MODELS:
        try:
            res = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=temperature,
            )
            return res.choices[0].message.content
        except Exception as e:
            if "rate_limit" in str(e).lower() and model != GROQ_MODELS[-1]:
                last_err = e
                continue
            raise
    raise last_err


# ── Helper: extract table name from CREATE TABLE sql ─────────────────────────
def _extract_create_table_name(sql: str) -> str | None:
    """
    Extracts table name from:
      CREATE TABLE `son` (...)
      CREATE TABLE IF NOT EXISTS sathish.`son` (...)
      CREATE TABLE sathish.son (...)
    """
    match = re.search(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:\w+\.)?[`\"]?(\w+)[`\"]?\s*\(",
        sql,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


# ── Helper: extract database/schema name from CREATE DATABASE/SCHEMA sql ──────
def _extract_create_db_name(sql: str) -> str | None:
    """
    Extracts db name from:
      CREATE DATABASE `murugan`
      CREATE DATABASE IF NOT EXISTS murugan
      CREATE SCHEMA IF NOT EXISTS `chinna`
    """
    match = re.search(
        r"CREATE\s+(?:DATABASE|SCHEMA)\s+(?:IF\s+NOT\s+EXISTS\s+)?[`\"]?(\w+)[`\"]?",
        sql,
        re.IGNORECASE,
    )
    return match.group(1) if match else None


# ── Helper: rewrite CREATE TABLE to always use IF NOT EXISTS ─────────────────
def _ensure_if_not_exists(sql: str) -> str:
    """
    Rewrites:
      CREATE TABLE `son` (...)
    to:
      CREATE TABLE IF NOT EXISTS `son` (...)
    """
    return re.sub(
        r"(CREATE\s+TABLE\s+)(?!IF\s+NOT\s+EXISTS\s+)",
        r"\1IF NOT EXISTS ",
        sql,
        count=1,
        flags=re.IGNORECASE,
    )


# ── Helper: rewrite CREATE DATABASE/SCHEMA to always use IF NOT EXISTS ────────
def _ensure_db_if_not_exists(sql: str) -> str:
    """
    Rewrites:
      CREATE DATABASE `murugan`
      CREATE SCHEMA chinna
    to:
      CREATE DATABASE IF NOT EXISTS `murugan`
      CREATE SCHEMA IF NOT EXISTS `chinna`
    """
    return re.sub(
        r"(CREATE\s+(?:DATABASE|SCHEMA)\s+)(?!IF\s+NOT\s+EXISTS\s+)",
        r"\1IF NOT EXISTS ",
        sql,
        count=1,
        flags=re.IGNORECASE,
    )


@router.post("", response_model=AIPromptResponse)
async def ai_query(
    req: AIPromptRequest,
    pool=Depends(get_db_pool),
    role=Depends(get_db_role),
    x_connection_id: int = Header(..., alias="X-Connection-ID"),
):
    if not settings.GROQ_API_KEY:
        raise HTTPException(status_code=500, detail="Missing GROQ API Key")

    conn_config = await get_connection_by_id(x_connection_id)
    db_name = conn_config["database_name"]
    schema_ctx, table_list = await fetch_schema_context(pool, db_name)

    # Fast-path: "show tables" — no AI call needed
    show_tables_pattern = re.compile(
        r"^(show|list|get|display|what(\s+are)?)\s+(all\s+)?(the\s+)?(tables?|databases?)\s*(in\s+\w+)?\s*$",
        re.IGNORECASE,
    )
    if show_tables_pattern.search(req.prompt.strip()):
        try:
            if isinstance(pool, dict) and pool.get("type") == "sqlite":
                import aiosqlite
                async with aiosqlite.connect(pool["path"]) as conn:
                    conn.row_factory = aiosqlite.Row
                    async with conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ) as cur:
                        rows = [dict(r) for r in await cur.fetchall()]
                        columns = ["name"]
            else:
                async with pool.acquire() as conn:
                    async with conn.cursor(aiomysql.DictCursor) as cur:
                        await cur.execute("SHOW TABLES")
                        rows = await cur.fetchall()
                        columns = [d[0] for d in cur.description] if cur.description else []

            await log_audit(x_connection_id, "AI_QUERY", "SHOW TABLES", "SUCCESS")
            return AIPromptResponse(
                explanation=f"Here are all the tables in the '{db_name}' database.",
                sql="SHOW TABLES",
                type="select",
                rows=rows,
                columns=columns,
                row_count=len(rows),
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    table_names_str = ", ".join(f"`{t}`" for t in table_list)

    system_prompt = f"""
You are an expert MySQL assistant embedded in a database management tool.
Active Database: `{db_name}`
Available Tables: {table_names_str}

{schema_ctx}

═══════════════════════════════════════════════════════
CONVERSATION CONTEXT
═══════════════════════════════════════════════════════
You have access to the full conversation history. Always use it to resolve ambiguous references:
- If the user says "delete id 3" after viewing the student table → DELETE FROM `student` WHERE id=3
- If the user says "sort by name" → apply ORDER BY to the last discussed table
- If the user says "add one more" → INSERT into the last discussed table
- If the user says "update that record" → UPDATE the last mentioned table and record
- If the user says "filter by age > 20" → apply WHERE to the last discussed table
- Always infer the missing table name or condition from prior messages

═══════════════════════════════════════════════════════
INTENT & COMMAND RECOGNITION
═══════════════════════════════════════════════════════

── SELECT ──────────────────────────────────────────────
"show students" / "get all students" / "list students" / "fetch student records" / "display student table" / "view students"
→ SELECT * FROM `student` LIMIT 100

"show student with id 5" / "get student where id = 5" / "find student id 5"
→ SELECT * FROM `student` WHERE id=5 LIMIT 100

"how many students" / "count students" / "total number of students"
→ SELECT COUNT(*) AS total FROM `student`

"find students named Ram" / "search for Ram in students" / "students where name is Ram"
→ SELECT * FROM `student` WHERE name LIKE '%Ram%' LIMIT 100

"sort students by name" / "order students alphabetically"
→ SELECT * FROM `student` ORDER BY name ASC LIMIT 100

"students older than 20" / "filter students where age > 20"
→ SELECT * FROM `student` WHERE age > 20 LIMIT 100

"latest students" / "most recently added students" / "last added records"
→ SELECT * FROM `student` ORDER BY id DESC LIMIT 100

"show first 5 students" / "get 5 students"
→ SELECT * FROM `student` LIMIT 5

── INSERT ──────────────────────────────────────────────
"add student Ram with email ram@gmail.com" / "insert student name Ram email ram@gmail.com"
→ INSERT INTO `student` (name, email) VALUES ('Ram', 'ram@gmail.com')

"add a new student" / "create a student record" / "insert into student"
→ return form_fields with ALL [MANDATORY] columns

── UPDATE ──────────────────────────────────────────────
"update student id 1 set name to Ravi" / "change name of student 1 to Ravi"
→ UPDATE `student` SET name='Ravi' WHERE id=1

"update student id 2 email to new@gmail.com"
→ UPDATE `student` SET email='new@gmail.com' WHERE id=2

── DELETE ──────────────────────────────────────────────
"delete student with id 5" / "remove student id 5"
→ DELETE FROM `student` WHERE id=5

── ALTER TABLE ─────────────────────────────────────────
"add phone column to student table" / "add a new column phone to student"
→ ALTER TABLE `student` ADD COLUMN phone VARCHAR(20)

"remove phone column from student" / "delete the phone field from student table"
→ ALTER TABLE `student` DROP COLUMN phone

"rename phone to mobile in student table"
→ ALTER TABLE `student` CHANGE phone mobile VARCHAR(20)

"change type of phone column to INT in student"
→ ALTER TABLE `student` MODIFY COLUMN phone INT

── CREATE TABLE ────────────────────────────────────────
"create a table named orders with id, name, amount"
→ CREATE TABLE IF NOT EXISTS `orders` (id INT AUTO_INCREMENT, name VARCHAR(255), amount DECIMAL(10,2), PRIMARY KEY (id))

IMPORTANT: ALWAYS use CREATE TABLE IF NOT EXISTS — never plain CREATE TABLE.
Use type "create_table" for CREATE TABLE statements.

── CREATE DATABASE / SCHEMA ────────────────────────────
"create schema murugan" / "create new schema murugan" / "create database murugan"
/ "make a new database called murugan" / "new schema murugan"
→ CREATE DATABASE IF NOT EXISTS `murugan`

"create schema chinna" / "create new schema chinna" / "create database named chinna"
→ CREATE DATABASE IF NOT EXISTS `chinna`

CRITICAL RULES FOR DATABASE/SCHEMA CREATION:
1. The word "schema" means DATABASE in MySQL context — always generate CREATE DATABASE, never CREATE TABLE.
2. ALWAYS use CREATE DATABASE IF NOT EXISTS — never plain CREATE DATABASE.
3. Use type "create_db" for all CREATE DATABASE / CREATE SCHEMA statements.
4. NEVER generate CREATE TABLE when the user says "schema" or "database" without specifying columns/fields.
5. If the user says "create schema X" or "create new schema X" → the SQL must be:
   CREATE DATABASE IF NOT EXISTS `X`
   NOT: CREATE TABLE IF NOT EXISTS `X` (...)

── AGGREGATE ───────────────────────────────────────────
"average age of students"
→ SELECT AVG(age) AS average_age FROM `student`

"group students by city" / "how many students per city"
→ SELECT city, COUNT(*) AS count FROM `student` GROUP BY city LIMIT 100

═══════════════════════════════════════════════════════
MANDATORY RULES
═══════════════════════════════════════════════════════
1. Always use EXACT table names from the schema: {table_names_str}
2. Every SELECT must include LIMIT 100 unless the user specifies a different limit
3. Every UPDATE and DELETE must include a WHERE clause — never omit it
4. If the user requests an INSERT but provides no data, return form_fields with ALL [MANDATORY] columns
5. DATE / TIMESTAMP fields marked [MANDATORY] (e.g. created_at, date_joined) must use NOW() in the SQL — do NOT include them in form_fields
6. For cascade deletes, use the queries array to return multiple SQL statements in order
7. ALTER statements are permitted for schema changes (ADD COLUMN, DROP COLUMN, MODIFY COLUMN, CHANGE)
8. Return JSON only — no markdown, no extra text outside the JSON object
9. NEVER generate DROP TABLE, DROP DATABASE, or DROP SCHEMA statements under any circumstances.
   If the user asks to drop a table or database, respond with:
   {{"sql": "", "type": "select", "explanation": "DROP TABLE and DROP DATABASE are disabled for safety. Use the database management UI to delete tables or databases."}}
10. ALL CREATE TABLE statements MUST use CREATE TABLE IF NOT EXISTS — never plain CREATE TABLE.
11. ALL CREATE DATABASE/SCHEMA statements MUST use CREATE DATABASE IF NOT EXISTS — never plain CREATE DATABASE.
12. Use type "create_table" for CREATE TABLE statements.
13. Use type "create_db" for CREATE DATABASE / CREATE SCHEMA statements.

═══════════════════════════════════════════════════════
RESPONSE FORMAT
═══════════════════════════════════════════════════════

Single SQL statement:
{{"sql": "YOUR_SQL_HERE", "type": "select|insert|update|delete|truncate|alter|create_table|create_db", "explanation": "One concise sentence."}}

Multiple SQL statements:
{{"sql": "", "queries": ["SQL_1", "SQL_2"], "type": "delete", "explanation": "One concise sentence."}}

Form request:
{{"form_fields": ["column1", "column2"], "table_hint": "exact_table_name", "type": "insert", "explanation": "Fill in the details to add a new record."}}
"""

    messages = [{"role": "system", "content": system_prompt}]

    if req.history:
        for h in req.history[-10:]:
            if h.get("role") in ("user", "assistant") and h.get("content", "").strip():
                messages.append({"role": h["role"], "content": h["content"]})

    messages.append({"role": "user", "content": req.prompt})

    # ── AI Call ───────────────────────────────────────────────────────────────
    try:
        raw = _call_groq(messages, temperature=0.1)
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))

    # ── Parse JSON ────────────────────────────────────────────────────────────
    try:
        match = re.search(r"(\{.*\})", raw, re.DOTALL)
        if match:
            parsed = json.loads(match.group(1))
        else:
            clean = raw.replace("```json", "").replace("```", "").strip()
            start, end = clean.find("{"), clean.rfind("}")
            parsed = json.loads(clean[start : end + 1] if start != -1 else clean)
    except Exception as e:
        print(f"DEBUG JSON Parse Error: {e} | Raw: {raw[:200]}")
        raise HTTPException(status_code=500, detail="Invalid AI response. Please try again.")

    sql         = parsed.get("sql", "").strip()
    queries     = parsed.get("queries", [])
    form_fields = parsed.get("form_fields", [])
    table_hint  = parsed.get("table_hint", "")
    explanation = parsed.get("explanation", "")

    raw_type = parsed.get("type", "")
    raw_type = raw_type.lower() if isinstance(raw_type, str) else ""
    allowed_types = {"select", "insert", "update", "delete", "truncate", "alter", "create_table", "create_db"}
    query_type = raw_type if raw_type in allowed_types else ("select" if sql else None)

    # ── Safety: enforce IF NOT EXISTS on any CREATE DATABASE/SCHEMA ───────────
    if sql and re.search(r"\bCREATE\s+(DATABASE|SCHEMA)\b", sql, re.IGNORECASE):
        sql = _ensure_db_if_not_exists(sql)
        query_type = "create_db"

    # ── Safety: enforce IF NOT EXISTS on any CREATE TABLE that slipped through ─
    # Also: if AI wrongly generated CREATE TABLE for a "create schema" prompt, fix it
    if sql and re.search(r"\bCREATE\s+TABLE\b", sql, re.IGNORECASE):
        # Detect if the original prompt was asking for a schema/database, not a table
        schema_intent = re.search(
            r"\b(schema|database|db)\b", req.prompt, re.IGNORECASE
        )
        if schema_intent and not re.search(
            r"\b(column|field|row|record|with\s+id|varchar|int|primary\s+key)\b",
            req.prompt,
            re.IGNORECASE,
        ):
            # The AI hallucinated a CREATE TABLE — convert to CREATE DATABASE
            table_name_match = re.search(
                r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?(?:\w+\.)?[`\"]?(\w+)[`\"]?",
                sql,
                re.IGNORECASE,
            )
            if table_name_match:
                db_name_extracted = table_name_match.group(1)
                sql = f"CREATE DATABASE IF NOT EXISTS `{db_name_extracted}`"
                query_type = "create_db"
        else:
            sql = _ensure_if_not_exists(sql)
            query_type = "create_table"

    if not sql and not queries and not form_fields:
        return AIPromptResponse(
            explanation=explanation or "No query generated.", sql="", type=query_type
        )

    # ── Safety: block dangerous queries for ALL roles ─────────────────────────
    all_queries = queries or ([sql] if sql else [])
    for q in all_queries:
        if BLOCKED.search(q):
            await log_audit(x_connection_id, "AI_QUERY", q, "BLOCKED (UNSAFE)")
            raise HTTPException(
                status_code=400,
                detail="Dangerous query blocked. DROP TABLE, DROP DATABASE, GRANT, and REVOKE are not permitted.",
            )

    # ── RBAC: read_only may only SELECT ───────────────────────────────────────
    if role == "read_only" and query_type not in ("select",):
        await log_audit(x_connection_id, "AI_QUERY", sql or "MULTI/FORM", "BLOCKED (RBAC)")
        raise HTTPException(
            status_code=403, detail="Only SELECT is allowed for Read-Only role."
        )

    # ── Form response ─────────────────────────────────────────────────────────
    if form_fields:
        return AIPromptResponse(
            explanation=explanation,
            sql="",
            form_fields=form_fields,
            table_hint=table_hint,
            type=query_type,
            needs_confirmation=False,
        )

    # ── Truncate: require confirmation ────────────────────────────────────────
    if query_type == "truncate" and not req.confirm:
        return AIPromptResponse(
            explanation=explanation,
            sql=sql,
            queries=queries,
            type=query_type,
            message="CAUTION: This will permanently remove ALL rows from the table. Confirm to proceed.",
            needs_confirmation=True,
        )

    # ── Execute ───────────────────────────────────────────────────────────────
    try:
        target_queries = queries if queries else [sql]
        last_rows = []
        columns = []
        rowcount = 0

        if isinstance(pool, dict) and pool.get("type") == "sqlite":
            import aiosqlite
            async with aiosqlite.connect(pool["path"]) as conn:
                conn.row_factory = aiosqlite.Row
                for q in target_queries:
                    async with conn.execute(q) as cur:
                        if query_type == "select":
                            last_rows = [dict(r) for r in await cur.fetchall()]
                            columns = [d[0] for d in cur.description] if cur.description else []
                        rowcount = cur.rowcount
                await conn.commit()
        else:
            async with pool.acquire() as conn:
                async with conn.cursor(aiomysql.DictCursor) as cur:
                    for q in target_queries:
                        await cur.execute(q)
                        if query_type == "select":
                            last_rows = await cur.fetchall()
                            columns = [d[0] for d in cur.description] if cur.description else []
                        rowcount = cur.rowcount

        # SELECT
        if query_type == "select":
            await log_audit(x_connection_id, "AI_QUERY", sql, "SUCCESS")
            return AIPromptResponse(
                explanation=explanation,
                sql=sql,
                type=query_type,
                rows=last_rows,
                columns=columns,
                row_count=len(last_rows),
            )

        # CREATE DATABASE / SCHEMA
        if query_type == "create_db":
            new_db = _extract_create_db_name(sql) or "new database"
            await log_audit(x_connection_id, "AI_QUERY", sql, f"SUCCESS (CREATE DB: {new_db})")
            return AIPromptResponse(
                explanation=explanation or f"Created a new database named {new_db}.",
                sql=sql,
                type="create_db",
                message=f"✅ Database/Schema `{new_db}` created successfully.",
                row_count=0,
            )

        # CREATE TABLE — execute then show the new empty table
        if query_type == "create_table":
            table_name = _extract_create_table_name(sql)
            await log_audit(x_connection_id, "AI_QUERY", sql, "SUCCESS (CREATE TABLE)")
            try:
                if table_name:
                    if isinstance(pool, dict) and pool.get("type") == "sqlite":
                        import aiosqlite
                        async with aiosqlite.connect(pool["path"]) as conn2:
                            conn2.row_factory = aiosqlite.Row
                            async with conn2.execute(
                                f"SELECT * FROM `{table_name}` LIMIT 100"
                            ) as cur2:
                                created_rows = [dict(r) for r in await cur2.fetchall()]
                                created_cols = (
                                    [d[0] for d in cur2.description] if cur2.description else []
                                )
                    else:
                        async with pool.acquire() as conn2:
                            async with conn2.cursor(aiomysql.DictCursor) as cur2:
                                await cur2.execute(f"SELECT * FROM `{table_name}` LIMIT 100")
                                created_rows = await cur2.fetchall()
                                created_cols = (
                                    [d[0] for d in cur2.description] if cur2.description else []
                                )

                    return AIPromptResponse(
                        explanation=explanation,
                        sql=sql,
                        type="select",
                        rows=created_rows,
                        columns=created_cols,
                        row_count=len(created_rows),
                        message=f"✅ Table `{table_name}` created successfully.",
                    )
            except Exception as ct_err:
                print(f"DEBUG CREATE TABLE post-fetch error: {ct_err}")

            # Fallback if post-fetch fails
            return AIPromptResponse(
                explanation=explanation,
                sql=sql,
                type="create_table",
                message="✅ Table created successfully.",
                row_count=0,
            )

        # ALTER — execute then show updated table
        if query_type == "alter":
            await log_audit(x_connection_id, "AI_QUERY", sql, "SUCCESS (ALTER)")
            try:
                table_match = re.search(
                    r"ALTER\s+TABLE\s+[`\"]?(\w+)[`\"]?", sql, re.IGNORECASE
                )
                if table_match:
                    altered_table = table_match.group(1)
                    if isinstance(pool, dict) and pool.get("type") == "sqlite":
                        import aiosqlite
                        async with aiosqlite.connect(pool["path"]) as conn2:
                            conn2.row_factory = aiosqlite.Row
                            async with conn2.execute(
                                f"SELECT * FROM `{altered_table}` LIMIT 100"
                            ) as cur2:
                                updated_rows = [dict(r) for r in await cur2.fetchall()]
                                updated_cols = (
                                    [d[0] for d in cur2.description] if cur2.description else []
                                )
                    else:
                        async with pool.acquire() as conn2:
                            async with conn2.cursor(aiomysql.DictCursor) as cur2:
                                await cur2.execute(f"SELECT * FROM `{altered_table}` LIMIT 100")
                                updated_rows = await cur2.fetchall()
                                updated_cols = (
                                    [d[0] for d in cur2.description] if cur2.description else []
                                )

                    return AIPromptResponse(
                        explanation=explanation,
                        sql=sql,
                        type="select",
                        rows=updated_rows,
                        columns=updated_cols,
                        row_count=len(updated_rows),
                        message="✅ Table structure updated successfully.",
                    )
            except Exception as alter_err:
                print(f"DEBUG ALTER post-fetch error: {alter_err}")

            return AIPromptResponse(
                explanation=explanation,
                sql=sql,
                type="alter",
                message="✅ Table structure updated successfully.",
                row_count=0,
            )

        # INSERT / UPDATE / DELETE / TRUNCATE
        await log_audit(
            x_connection_id,
            "AI_QUERY",
            str(target_queries),
            f"SUCCESS ({query_type.upper()})",
        )
        return AIPromptResponse(
            explanation=explanation,
            sql=sql,
            queries=queries,
            type=query_type,
            message=f"✅ {query_type.upper()} executed successfully. ({rowcount} row(s) affected)",
            row_count=rowcount,
        )

    except Exception as e:
        await log_audit(
            x_connection_id, "AI_QUERY", sql or str(queries), f"FAILED: {str(e)}"
        )
        # Try to get an AI explanation of the DB error
        try:
            err_explanation = _call_groq(
                messages=[
                    {
                        "role": "user",
                        "content": (
                            f"The following MySQL query failed:\n`{sql or queries}`\n"
                            f"Error: `{str(e)}`\n"
                            f"Explain in simple terms why it failed and what the user should do to fix it."
                        ),
                    }
                ],
                temperature=0.1,
            )
            return AIPromptResponse(
                explanation=f"❌ Database Error: {str(e)}",
                message=err_explanation,
                sql=sql,
                type=query_type,
                needs_confirmation=False,
            )
        except Exception as groq_err:
            print(f"DEBUG Groq error-explanation failed: {groq_err}")
            raise HTTPException(status_code=500, detail=f"Database Error: {str(e)}")