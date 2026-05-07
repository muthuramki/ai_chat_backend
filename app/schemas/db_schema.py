from pydantic import BaseModel, Field
from typing import Any, List, Dict, Optional, Literal
from datetime import datetime


class QueryRequest(BaseModel):
    sql: str = Field(..., example="SELECT * FROM users LIMIT 10")


class QueryResponse(BaseModel):
    rows: List[Dict[str, Any]]
    row_count: int
    sql: str
    message: Optional[str] = None


class AIPromptRequest(BaseModel):
    prompt: str = Field(..., example="Show all users")
    history: List[Dict[str, str]] = []
    confirm: Optional[bool] = False


class AIPromptResponse(BaseModel):
    explanation: str
    sql: str
    type: Optional[
        Literal[
            "select",
            "insert",
            "update",
            "delete",
            "truncate",
            "alter",
            "drop_table",
            "create_table",
            "create_db",
            "drop_db",
            "create_index",
            "drop_index",
        ]
    ] = None
    message: Optional[str] = None
    needs_confirmation: Optional[bool] = False
    rows: List[Dict[str, Any]] = []
    row_count: int = 0
    columns: Optional[List[str]] = None
    queries: Optional[List[str]] = None
    form_fields: Optional[List[str]] = None
    table_hint: Optional[str] = None


class SchemaResponse(BaseModel):
    tables: List[str]
    db_schema: Dict[str, List[str]] = Field(..., alias="schema")


class ConnectionConfig(BaseModel):
    name: str
    host: str
    port: int = 3306
    username: str
    password: str
    database_name: str
    role: Literal["admin", "read_only"] = "read_only"
    db_type: str = "mysql"


class ConnectionResponse(BaseModel):
    id: int
    name: str
    host: str
    port: int
    username: str
    database_name: str
    role: str
    db_type: str = "mysql"


class ConnectionTestRequest(BaseModel):
    host: str
    port: int = 3306
    username: str
    password: str
    database_name: str
    db_type: str = "mysql"


class AuditLogResponse(BaseModel):
    id: int
    connection_id: int
    action: str
    query_text: Optional[str] = None
    status: str
    created_at: datetime