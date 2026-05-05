from pydantic import BaseModel, Field
from typing import Any, List, Dict, Optional, Literal

# 🔹 Manual SQL Execution
class QueryRequest(BaseModel):
    sql: str = Field(..., example="SELECT * FROM users LIMIT 10")

class QueryResponse(BaseModel):
    rows: List[Dict[str, Any]]
    row_count: int
    sql: str


# 🔹 AI Prompt Request
class AIPromptRequest(BaseModel):
    prompt: str = Field(..., example="Show all users")
    history: List[Dict[str, str]] = []
    confirm: Optional[bool] = False   # 🔥 NEW (important)


# 🔹 AI Response (Enhanced)
class AIPromptResponse(BaseModel):
    explanation: str
    sql: str

    # 🔥 NEW FIELDS
    type: Optional[Literal["select", "insert", "update", "delete", "truncate"]] = None
    message: Optional[str] = None
    needs_confirmation: Optional[bool] = False

    rows: List[Dict[str, Any]] = []
    row_count: int = 0
    columns: Optional[List[str]] = None
    queries: Optional[List[str]] = None  # List of SQL strings for cascade actions
    form_fields: Optional[List[str]] = None # List of columns for a dynamic form
    table_hint: Optional[str] = None # Hint for which table the form is for


# 🔹 Schema API
class SchemaResponse(BaseModel):
    tables: List[str]
    db_schema: Dict[str, List[str]] = Field(..., alias="schema")

# 🔹 Database Connections
class ConnectionConfig(BaseModel):
    name: str
    host: str
    port: int = 3306
    username: str
    password: str
    database_name: str
    role: Literal["admin", "read_only"] = "read_only"

class ConnectionResponse(BaseModel):
    id: int
    name: str
    host: str
    port: int
    username: str
    database_name: str
    role: str

class ConnectionTestRequest(BaseModel):
    host: str
    port: int = 3306
    username: str
    password: str
    database_name: str

# ✅ Audit log entry response model
from datetime import datetime
class AuditLogResponse(BaseModel):
    id: int
    connection_id: int
    action: str
    query_text: Optional[str] = None
    status: str
    created_at: datetime
