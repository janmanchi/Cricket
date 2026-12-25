from motor.motor_asyncio import AsyncIOMotorClient
from pymongo import ASCENDING, DESCENDING
from .settings import settings

client = None
db = None

async def connect_db():
    global client, db
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=5000)
    await client.admin.command("ping")
    db = client[settings.mongodb_database]
    await db.users.create_index("email", unique=True)
    await db.balls.create_index([("match_id", ASCENDING), ("seq", ASCENDING)], unique=True)
    await db.predictions.create_index([("user_id", ASCENDING), ("match_id", ASCENDING), ("innings", ASCENDING), ("over", ASCENDING)], unique=True)
    await db.chat_messages.create_index([("match_id", ASCENDING), ("created_at", DESCENDING)])
    await db.matches.create_index("status")
    return db

async def close_db():
    if client:
        client.close()

def get_db():
    if db is None:
        raise RuntimeError("MongoDB is not connected. Check MONGODB_URL and start MongoDB.")
    return db
