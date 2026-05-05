from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager
from app.core.database import close_all_pools
from app.core.internal_db import init_db
from app.core.config import settings
from app.routers import schema, query, ai_chat, connections, auth, audit

@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    print("SUCCESS: Internal DB initialized")
    yield
    await close_all_pools()
    print("STOP: DB pools closed")

app = FastAPI(
    title="Preventive Care AI API",
    description="AI-powered database query interface for Preventive Care system",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.FRONTEND_URL, "http://localhost:3000", "http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(schema.router)
app.include_router(query.router)
app.include_router(ai_chat.router)
app.include_router(connections.router)
app.include_router(auth.router)

@app.get("/health")
async def health():
    return {"status": "ok", "db": settings.DATABASE_NAME}
