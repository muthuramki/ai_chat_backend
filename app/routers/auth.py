from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from app.core.internal_db import create_app_user, get_app_user
from passlib.context import CryptContext
from jose import jwt
from datetime import datetime, timedelta
from app.core.config import settings
import hashlib

router = APIRouter(prefix="/auth", tags=["auth"])

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

class UserAuth(BaseModel):
    username: str
    password: str

class Token(BaseModel):
    access_token: str
    token_type: str
    username: str
    role: str

def hash_password(password: str):
    password = hashlib.sha256(password.encode()).hexdigest()
    return pwd_context.hash(password)

def verify_password(plain_password: str, hashed_password: str):
    plain_password = hashlib.sha256(plain_password.encode()).hexdigest()
    return pwd_context.verify(plain_password, hashed_password)

def create_access_token(data: dict):
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.JWT_SECRET_KEY, algorithm="HS256")

@router.post("/register")
async def register(user: UserAuth):
    existing = await get_app_user(user.username)
    if existing:
        raise HTTPException(status_code=400, detail="Username already exists")

    hashed = hash_password(user.password)
    await create_app_user(user.username, hashed)

    return {"message": "User registered successfully"}

@router.post("/login", response_model=Token)
async def login(user: UserAuth):
    db_user = await get_app_user(user.username)

    if not db_user or not verify_password(user.password, db_user['password_hash']):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    token = create_access_token({
        "sub": db_user['username'],
        "role": db_user['role'],
        "user_id": db_user['id']   # ✅ IMPORTANT
    })

    return {
        "access_token": token,
        "token_type": "bearer",
        "username": db_user['username'],
        "role": db_user['role']
    }