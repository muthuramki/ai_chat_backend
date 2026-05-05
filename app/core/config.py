from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    DB_DRIVER_NAME: str = "mysql+aiomysql"   
    DATABASE_HOST: str = "localhost"
    DATABASE_PORT: int = 3306
    DATABASE_NAME: str = "preventive_care"
    DATABASE_USER_NAME: str = "root"
    DATABASE_PASSWORD: str = "root"
    GROQ_API_KEY: str = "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"
    FRONTEND_URL: str = "http://localhost:5173"
    JWT_SECRET_KEY: str = "super-secret-key-machi"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 1440 # 24 hours

    class Config:
        env_file = ".env"
        extra = "ignore"               

settings = Settings()