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

BLOCKED = re.compile(
    r"\b(drop|grant|revoke)\b",
    re.IGNORECASE,
)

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
                    # col[1]=name, col[2]=type, col[3]=notnull, col[4]=dflt_value, col[5]=pk
                    col_text = ", ".join(f"{c[1]} ({c[2]}{' [MANDATORY]' if c[3] else ''})" for c in cols)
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
                    return c[2] == 'NO' and c[4] is None and 'auto_increment' not in c[5].lower()
                col_text = ", ".join(f"{c[0]} ({c[1]}{' [MANDATORY]' if is_required(c) else ''})" for c in cols)
                lines.append(f"{table}: {col_text}")
    return "\n".join(lines), tables


@router.post("", response_model=AIPromptResponse)
async def ai_query(
    req: AIPromptRequest,
    pool = Depends(get_db_pool),
    role = Depends(get_db_role),
    x_connection_id: int = Header(..., alias="X-Connection-ID")
):
    if not settings.GROQ_API_KEY:
        raise HTTPException(status_code=500, detail="Missing GROQ API Key")

    conn_config = await get_connection_by_id(x_connection_id)
    db_name = conn_config['database_name']
    schema_ctx, table_list = await fetch_schema_context(pool, db_name)

    # ✅ FIXED: Strict pattern — only matches "show tables", "list tables", "show all tables"
    # Does NOT match "show student table" or "show all records in student table"
    show_tables_pattern = re.compile(
        r"^(show|list|get|display|what(\s+are)?)\s+(all\s+)?(the\s+)?(tables?|databases?)\s*(in\s+\w+)?\s*$",
        re.IGNORECASE
    )
    if show_tables_pattern.search(req.prompt.strip()):
        try:
            if isinstance(pool, dict) and pool.get("type") == "sqlite":
                import aiosqlite
                async with aiosqlite.connect(pool["path"]) as conn:
                    conn.row_factory = aiosqlite.Row
                    async with conn.execute("SELECT name FROM sqlite_master WHERE type='table'") as cur:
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
                sql="SHOW TABLES", type="select",
                rows=rows, columns=columns, row_count=len(rows),
            )
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    table_names_str = ', '.join(f'`{t}`' for t in table_list)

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
7. ALTER statements are permitted for schema changes
8. Return JSON only — no markdown, no extra text outside the JSON object

═══════════════════════════════════════════════════════
RESPONSE FORMAT
═══════════════════════════════════════════════════════

Single SQL statement:
{{"sql": "YOUR_SQL_HERE", "type": "select|insert|update|delete|truncate|alter", "explanation": "One concise sentence."}}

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

    # AI Call
    try:
        client = Groq(api_key=settings.GROQ_API_KEY)
        res = client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=messages,
            temperature=0.1,
        )
        raw = res.choices[0].message.content
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))

    # Parse JSON
    try:
        match = re.search(r'(\{.*\})', raw, re.DOTALL)
        if match:
            parsed = json.loads(match.group(1))
        else:
            clean = raw.replace("```json", "").replace("```", "").strip()
            start, end = clean.find('{'), clean.rfind('}')
            parsed = json.loads(clean[start:end+1] if start != -1 else clean)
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
    allowed_types = {"select", "insert", "update", "delete", "truncate", "alter"}
    query_type = raw_type if raw_type in allowed_types else ("select" if sql else None)

    if not sql and not queries and not form_fields:
        return AIPromptResponse(
            explanation=explanation or "No query generated.", sql="", type=query_type
        )

    # RBAC
    if role == "read_only":
        if query_type != "select":
            await log_audit(x_connection_id, "AI_QUERY", sql or "MULTI/FORM", "BLOCKED (RBAC)")
            raise HTTPException(status_code=403, detail="Only SELECT is allowed for Read-Only role.")
        for q in (queries or ([sql] if sql else [])):
            if BLOCKED.search(q):
                await log_audit(x_connection_id, "AI_QUERY", q, "BLOCKED (UNSAFE)")
                raise HTTPException(status_code=400, detail="Dangerous query blocked.")

    # Form
    if form_fields:
        return AIPromptResponse(
            explanation=explanation, sql="",
            form_fields=form_fields, table_hint=table_hint,
            type=query_type, needs_confirmation=False
        )

    # Truncate confirmation
    if query_type == "truncate" and not req.confirm:
        return AIPromptResponse(
            explanation=explanation, sql=sql, queries=queries,
            type=query_type,
            message="CAUTION: This will permanently remove ALL rows from the table. Confirm to proceed.",
            needs_confirmation=True
        )

    # Execute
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
                explanation=explanation, sql=sql,
                type=query_type, rows=last_rows,
                columns=columns, row_count=len(last_rows),
            )

        #  ALTER - execute then show updated table
        if query_type == "alter":
            await log_audit(x_connection_id, "AI_QUERY", sql, "SUCCESS (ALTER)")
            try:
                table_match = re.search(
                    r'ALTER\s+TABLE\s+[`"]?(\w+)[`"]?', sql, re.IGNORECASE
                )
                if table_match:
                    altered_table = table_match.group(1)
                    if isinstance(pool, dict) and pool.get("type") == "sqlite":
                        import aiosqlite
                        async with aiosqlite.connect(pool["path"]) as conn2:
                            conn2.row_factory = aiosqlite.Row
                            async with conn2.execute(f"SELECT * FROM `{altered_table}` LIMIT 100") as cur2:
                                updated_rows = [dict(r) for r in await cur2.fetchall()]
                                updated_cols = [d[0] for d in cur2.description] if cur2.description else []
                    else:
                        async with pool.acquire() as conn2:
                            async with conn2.cursor(aiomysql.DictCursor) as cur2:
                                await cur2.execute(f"SELECT * FROM `{altered_table}` LIMIT 100")
                                updated_rows = await cur2.fetchall()
                                updated_cols = [d[0] for d in cur2.description] if cur2.description else []
                    
                    return AIPromptResponse(
                        explanation=explanation,
                        sql=sql,
                        type="select",
                        rows=updated_rows,
                        columns=updated_cols,
                        row_count=len(updated_rows),
                        message=" Table structure updated successfully."
                    )
            except Exception:
                pass
            # Fallback
            return AIPromptResponse(
                explanation=explanation, sql=sql,
                type="alter",
                message=" Table structure updated successfully.",
                row_count=0
            )

        # INSERT / UPDATE / DELETE / TRUNCATE
        await log_audit(
            x_connection_id, "AI_QUERY",
            str(target_queries), f"SUCCESS ({query_type.upper()})"
        )
        return AIPromptResponse(
            explanation=explanation,
            sql=sql, queries=queries,
            type=query_type,
            message=f" {query_type.upper()} executed successfully. ({rowcount} row(s) affected)",
            row_count=rowcount
        )

    except Exception as e:
        await log_audit(x_connection_id, "AI_QUERY", sql or str(queries), f"FAILED: {str(e)}")
        try:
            client = Groq(api_key=settings.GROQ_API_KEY)
            err_res = client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{
                    "role": "user",
                    "content": (
                        f"The following MySQL query failed:\n`{sql or queries}`\n"
                        f"Error: `{str(e)}`\n"
                        f"Explain in simple terms why it failed and what the user should do to fix it."
                    )
                }],
                temperature=0.1,
            )
            return AIPromptResponse(
                explanation=f"❌ Database Error: {str(e)}",
                message=err_res.choices[0].message.content,
                sql=sql, type=query_type, needs_confirmation=False
            )
        except:
            raise HTTPException(status_code=500, detail=f"Database Error: {str(e)}")