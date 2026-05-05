from cryptography.fernet import Fernet
from fastapi import Depends, HTTPException
from fastapi.security import OAuth2PasswordBearer
from jose import jwt
from app.core.config import settings

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

DEFAULT_KEY = b'uV9jU7z3N9Xk0_Y_o_Lz8_M-p6q5r4s3t2u1v0w9x8y='

def get_fernet():
    key = getattr(settings, "ENCRYPTION_KEY", None)
    if not key:
        return Fernet(DEFAULT_KEY)
    return Fernet(key.encode())

def encrypt_password(password: str) -> str:
    return get_fernet().encrypt(password.encode()).decode()

def decrypt_password(encrypted_password: str) -> str:
    return get_fernet().decrypt(encrypted_password.encode()).decode()

def get_current_user(token: str = Depends(oauth2_scheme)):
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=["HS256"])
        return payload
    except:
        raise HTTPException(status_code=401, detail="Invalid token")