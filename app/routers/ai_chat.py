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
    r"\b(drop|alter|grant|revoke)\b",
    re.IGNORECASE,
)

async def fetch_schema_context(pool, conn_name: str):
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

    # ✅ DIRECT: "show tables" → AI bypass
    show_tables_pattern = re.compile(
        r"^(show|list|get|display|what|enna|எந்த|எல்ல)\b.{0,30}(tables?|database|db)\s*$",
        re.IGNORECASE
    )
    if show_tables_pattern.search(req.prompt.strip()):
        try:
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

═══════════════════════════════════════════
CONVERSATION CONTEXT (CRITICAL)
═══════════════════════════════════════════
You have access to previous conversation history. Use it to understand references:
- User says "delete id 3" after viewing student table → DELETE FROM `student` WHERE id=3
- User says "now sort by name" → apply ORDER BY to last discussed table
- User says "add one more" → INSERT into last discussed table
- User says "update that" → UPDATE last mentioned table/record
- User says "filter by age" → WHERE clause on last discussed table
- ALWAYS use conversation context to infer missing table names or conditions

═══════════════════════════════════════════
LANGUAGE UNDERSTANDING (CRITICAL)
═══════════════════════════════════════════
User types in English, Tamil, Tanglish, or mixed. Understand ALL styles:

SHOW/SELECT:
- "show student" / "student kaatu" / "student paarunga" / "student data venum" / "student yaarellam irukanga" / "get all students" / "list students"
→ SELECT * FROM `student` LIMIT 100

- "show all tables" / "enna tables iruku" / "yella tables kaatu" / "database la enna iruku"
→ SHOW TABLES

- "id 5 student kaatu" / "show student where id=5" / "student id 5 paarunga"
→ SELECT * FROM `student` WHERE id=5 LIMIT 100

- "evvalavu students iruka" / "how many students" / "student count"
→ SELECT COUNT(*) as total FROM `student`

- "Ram nu student iruka" / "find Ram in student" / "search student Ram" / "Ram pera student kaatu"
→ SELECT * FROM `student` WHERE name LIKE '%Ram%' LIMIT 100

- "name order la kaatu" / "sort students by name" / "students alphabetical order"
→ SELECT * FROM `student` ORDER BY name ASC LIMIT 100

- "age 20 mela student" / "students older than 20" / "20 vayadhu mela"
→ SELECT * FROM `student` WHERE age > 20 LIMIT 100

- "latest students" / "recent records" / "last added"
→ SELECT * FROM `student` ORDER BY id DESC LIMIT 100

- "first 10 students" / "10 students kaatu"
→ SELECT * FROM `student` LIMIT 10

INSERT:
- "add student Ram ram@gmail.com" / "new student Ram" / "student add pannu Ram"
→ INSERT INTO `student` (name, email) VALUES ('Ram', 'ram@gmail.com')

- "add new student" / "student pudhusa add" / "student add pannu" / "new student create"
→ return form_fields with ALL [MANDATORY] columns

UPDATE:
- "id 1 student name Ravi maaththu" / "update student id=1 name=Ravi" / "student 1 name change Ravi"
→ UPDATE `student` SET name='Ravi' WHERE id=1

- "student id 2 email change new@gmail.com"
→ UPDATE `student` SET email='new@gmail.com' WHERE id=2

DELETE:
- "student id 5 delete pannu" / "delete student id=5" / "remove id 5 from student" / "id 5 student pogadittu"
→ DELETE FROM `student` WHERE id=5

AGGREGATE/ANALYSIS:
- "average age of students" / "student age average"
→ SELECT AVG(age) as average_age FROM `student`

- "group students by city" / "city wise students"
→ SELECT city, COUNT(*) as count FROM `student` GROUP BY city LIMIT 100

═══════════════════════════════════════════
MANDATORY RULES
═══════════════════════════════════════════
1. Use EXACT table names from schema: {table_names_str}
2. SELECT → always LIMIT 100 (unless user specifies different limit)
3. UPDATE & DELETE → MUST have WHERE clause, never without
4. INSERT without data → return form_fields with ALL [MANDATORY] columns
5. DATE/TIMESTAMP [MANDATORY] fields (created_at, date_joined, updated_at) → use NOW() in SQL, NOT in form
6. CASCADE DELETE → use queries array for sequence
7. RETURN JSON ONLY — no explanation outside JSON, no markdown

═══════════════════════════════════════════
RESPONSE FORMAT
═══════════════════════════════════════════

SQL query:
{{"sql": "YOUR_SQL_HERE", "type": "select|insert|update|delete|truncate", "explanation": "Simple one-line explanation"}}

Multi-query (cascade):
{{"sql": "", "queries": ["SQL1", "SQL2"], "type": "delete", "explanation": "..."}}

Form (insert without data):
{{"form_fields": ["col1", "col2"], "table_hint": "exact_table_name", "type": "insert", "explanation": "Fill in details to add a new record."}}
"""

    # ✅ History inject பண்ணு
    messages = [{"role": "system", "content": system_prompt}]

    if req.history:
        for h in req.history[-10:]:
            if h.get("role") in ("user", "assistant") and h.get("content", "").strip():
                messages.append({
                    "role": h["role"],
                    "content": h["content"]
                })

    messages.append({"role": "user", "content": req.prompt})

    # 🔥 AI Call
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

    # 🧾 Parse JSON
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

    sql = parsed.get("sql", "").strip()
    queries = parsed.get("queries", [])
    form_fields = parsed.get("form_fields", [])
    table_hint = parsed.get("table_hint", "")
    explanation = parsed.get("explanation", "")

    raw_type = parsed.get("type", "")
    raw_type = raw_type.lower() if isinstance(raw_type, str) else ""
    allowed_types = {"select", "insert", "update", "delete", "truncate"}
    query_type = raw_type if raw_type in allowed_types else ("select" if sql else None)

    if not sql and not queries and not form_fields:
        return AIPromptResponse(explanation=explanation or "No query generated", sql="", type=query_type)

    # 🔐 RBAC
    if role == "read_only":
        if query_type != "select":
            await log_audit(x_connection_id, "AI_QUERY", sql or "MULTI/FORM", "BLOCKED (RBAC)")
            raise HTTPException(status_code=403, detail="Only SELECT allowed for Read-Only role.")
        for q in (queries or ([sql] if sql else [])):
            if BLOCKED.search(q):
                await log_audit(x_connection_id, "AI_QUERY", q, "BLOCKED (UNSAFE)")
                raise HTTPException(status_code=400, detail="Dangerous query blocked.")

    # 📝 Form
    if form_fields:
        return AIPromptResponse(
            explanation=explanation, sql="",
            form_fields=form_fields, table_hint=table_hint,
            type=query_type, needs_confirmation=False
        )

    # ⚠️ Truncate confirmation
    if query_type == "truncate" and not req.confirm:
        return AIPromptResponse(
            explanation=explanation, sql=sql, queries=queries,
            type=query_type,
            message="CAUTION: You are about to TRUNCATE a table. This will remove ALL data. Confirm to proceed.",
            needs_confirmation=True
        )

    # 🚀 Execute
    try:
        async with pool.acquire() as conn:
            async with conn.cursor(aiomysql.DictCursor) as cur:
                target_queries = queries if queries else [sql]
                last_rows = []

                for q in target_queries:
                    await cur.execute(q)
                    if query_type == "select":
                        last_rows = await cur.fetchall()

                if query_type == "select":
                    await log_audit(x_connection_id, "AI_QUERY", sql, "SUCCESS")
                    columns = [d[0] for d in cur.description] if cur.description else []
                    return AIPromptResponse(
                        explanation=explanation, sql=sql,
                        type=query_type, rows=last_rows,
                        columns=columns, row_count=len(last_rows),
                    )

                await log_audit(x_connection_id, "AI_QUERY", str(target_queries), f"SUCCESS ({query_type.upper()})")
                return AIPromptResponse(
                    explanation=explanation, sql=sql, queries=queries,
                    type=query_type,
                    message=f"{query_type.upper()} executed successfully ({cur.rowcount} rows affected)",
                    row_count=cur.rowcount
                )

    except Exception as e:
        await log_audit(x_connection_id, "AI_QUERY", sql or str(queries), f"FAILED: {str(e)}")
        try:
            client = Groq(api_key=settings.GROQ_API_KEY)
            err_res = client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": f"MySQL query failed: `{sql or queries}`\nError: `{str(e)}`\nExplain simply and suggest fix."}],
                temperature=0.1,
            )
            return AIPromptResponse(
                explanation=f"❌ Database Error: {str(e)}",
                message=err_res.choices[0].message.content,
                sql=sql, type=query_type, needs_confirmation=False
            )
        except:
            raise HTTPException(status_code=500, detail=f"Database Error: {str(e)}")