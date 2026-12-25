from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    mongodb_url: str = "mongodb://localhost:27017"
    mongodb_database: str = "krikbuzz_live"
    jwt_secret: str = "change-this-secret-before-deployment"
    jwt_expire_minutes: int = 1440
    frontend_origins: str = "http://localhost:5173"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    admin_email: str = "admin@krikbuzz.local"
    admin_password: str = "ChangeThisAdminPassword123!"
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

settings = Settings()
