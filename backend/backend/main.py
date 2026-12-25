from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api import router
from app.websocket import router as ws_router
from app.database import connect_db, close_db, get_db
from app.settings import settings
from app.security import hash_password
from datetime import datetime, timezone

@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_db()
    db = get_db()
    if not await db.users.find_one({"email": settings.admin_email.lower()}):
        await db.users.insert_one({"email": settings.admin_email.lower(), "name": "Krikbuzz Admin", "password_hash": hash_password(settings.admin_password), "role": "admin", "points": 0, "created_at": datetime.now(timezone.utc)})
    yield
    await close_db()

app = FastAPI(title="Krikbuzz Live API", version="2.0.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=[x.strip() for x in settings.frontend_origins.split(",")], allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
app.include_router(router); app.include_router(ws_router)
@app.get("/")
async def home(): return {"message": "Welcome to Krikbuzz Live!", "docs": "/docs"}
