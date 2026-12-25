import re
from datetime import datetime, timezone
from typing import Literal
from bson import ObjectId
from fastapi import APIRouter, HTTPException, Depends, Query
from pydantic import BaseModel, EmailStr, Field
import httpx
from .database import get_db
from .security import hash_password, verify_password, create_token, current_user, admin_user
from .settings import settings
from .simulator import deliver_ball

router = APIRouter(prefix="/api")

class SignupBody(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=72)
    name: str = Field(min_length=2, max_length=50)
class LoginBody(BaseModel): email: EmailStr; password: str
class PredictionBody(BaseModel): innings: int = Field(ge=1, le=2); over: int = Field(ge=0, le=50); bucket: Literal["0-5", "6-10", "11+"]
class ChatBody(BaseModel): text: str = Field(min_length=1, max_length=500)
class AskBody(BaseModel): question: str = Field(min_length=3, max_length=500)

# Basic in-process rate limits; use Redis for multi-instance production.
rate_limits = {}
def limited(key, limit, window=60):
    now = datetime.now(timezone.utc).timestamp(); recent = [t for t in rate_limits.get(key, []) if now - t < window]
    if len(recent) >= limit: raise HTTPException(429, "Rate limit reached. Please wait a moment.")
    recent.append(now); rate_limits[key] = recent

def public_user(u): return {"id": str(u["_id"]), "name": u["name"], "email": u["email"], "role": u["role"], "points": u.get("points", 0)}
def clean(doc):
    if not doc: return doc
    doc["id"] = str(doc.pop("_id", "")); return doc

async def ai_moderation_blocks(text: str) -> bool:
    """Optional Gemini moderation. Fail open to deterministic local rules if unavailable."""
    if not settings.gemini_api_key:
        return False
    prompt = ("Classify this user chat message for a friendly public cricket community. "
              "Block threats, targeted harassment, hate, sexual content, personal data exposure, "
              "or spam. Reply with exactly BLOCK or ALLOW. Message: " + text)
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent?key={settings.gemini_api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0, "maxOutputTokens": 5}})
            response.raise_for_status()
            result = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip().upper()
            return result.startswith("BLOCK")
    except Exception:
        return False

@router.get("/health")
async def health():
    try: await get_db().command("ping"); return {"status": "ok", "database": "mongodb"}
    except Exception as e: raise HTTPException(503, f"Database unavailable: {e}")

@router.post("/auth/signup")
async def signup(body: SignupBody):
    db = get_db(); email = body.email.lower()
    if await db.users.find_one({"email": email}): raise HTTPException(409, "Email is already registered")
    user = {"email": email, "name": body.name.strip(), "password_hash": hash_password(body.password), "role": "fan", "points": 0, "created_at": datetime.now(timezone.utc)}
    result = await db.users.insert_one(user); user["_id"] = result.inserted_id
    return {"access_token": create_token(user), "token_type": "bearer", "user": public_user(user)}

@router.post("/auth/login")
async def login(body: LoginBody):
    user = await get_db().users.find_one({"email": body.email.lower()})
    if not user or not verify_password(body.password, user["password_hash"]): raise HTTPException(401, "Incorrect email or password")
    return {"access_token": create_token(user), "token_type": "bearer", "user": public_user(user)}

@router.get("/auth/me")
async def me(user=Depends(current_user)): return {"user": public_user(user)}

@router.get("/matches")
async def matches():
    db = get_db(); items = await db.matches.find().to_list(50)
    if not items:
        demo = {"_id": "india-australia-demo", "name": "India vs Australia", "home_team": "India", "away_team": "Australia", "status": "live", "venue": "Krikbuzz Arena", "overs_limit": 20, "score": {"runs": 0, "wickets": 0, "legal_balls": 0, "innings": 1}, "last_seq": 0, "created_at": datetime.now(timezone.utc)}
        await db.matches.insert_one(demo); items = [demo]
    return [{**clean(m), "score": m.get("score", {})} for m in items]

@router.get("/matches/{match_id}")
async def match_detail(match_id: str):
    m = await get_db().matches.find_one({"_id": match_id})
    if not m: raise HTTPException(404, "Match not found")
    return clean(m)

@router.get("/matches/{match_id}/balls")
async def get_balls(match_id: str, since: int = 0, limit: int = Query(100, ge=1, le=500)):
    cursor = get_db().balls.find({"match_id": match_id, "seq": {"$gt": since}}).sort("seq", 1).limit(limit)
    balls = await cursor.to_list(limit)
    return {"balls": [clean(b) for b in balls]}

@router.post("/matches/{match_id}/predictions")
async def prediction(match_id: str, body: PredictionBody, user=Depends(current_user)):
    db = get_db(); m = await db.matches.find_one({"_id": match_id})
    if not m: raise HTTPException(404, "Match not found")
    score = m.get("score", {}); current_over = score.get("legal_balls", 0) // 6
    if body.innings != score.get("innings", 1) or body.over < current_over: raise HTTPException(400, "Predictions are closed for this over")
    if body.over > current_over: raise HTTPException(400, "You can only predict the current upcoming over")
    doc = {"user_id": str(user["_id"]), "user_name": user["name"], "match_id": match_id, "innings": body.innings, "over": body.over, "bucket": body.bucket, "points": 0, "created_at": datetime.now(timezone.utc)}
    try: await db.predictions.insert_one(doc)
    except Exception: raise HTTPException(409, "You have already predicted for this over")
    return {"message": "Prediction saved", "prediction": {k: v for k, v in doc.items() if k != "_id"}}

@router.get("/matches/{match_id}/leaderboard")
async def leaderboard(match_id: str):
    rows = await get_db().users.find({}, {"name": 1, "points": 1}).sort("points", -1).limit(20).to_list(20)
    return {"leaderboard": [{"rank": i + 1, "name": x["name"], "points": x.get("points", 0)} for i, x in enumerate(rows)]}

@router.post("/matches/{match_id}/chat")
async def chat(match_id: str, body: ChatBody, user=Depends(current_user)):
    limited(f"chat:{user['_id']}", 5)
    text = re.sub(r"\s+", " ", body.text).strip()
    if re.search(r"(https?://|www\.|\b(?:idiot|moron|stupid)\b)", text, re.I) or await ai_moderation_blocks(text): raise HTTPException(400, "Message blocked by community moderation")
    db = get_db(); msg = {"match_id": match_id, "user_id": str(user["_id"]), "user_name": user["name"], "text": text, "created_at": datetime.now(timezone.utc).isoformat()}
    await db.chat_messages.insert_one(msg); msg.pop("_id", None)
    return {"message": msg}

@router.get("/matches/{match_id}/chat")
async def get_chat(match_id: str, limit: int = Query(50, ge=1, le=100)):
    rows = await get_db().chat_messages.find({"match_id": match_id}).sort("created_at", -1).limit(limit).to_list(limit)
    return {"messages": [clean(x) for x in reversed(rows)]}

async def grounded_stats(match_id):
    db = get_db(); m = await db.matches.find_one({"_id": match_id})
    if not m: raise HTTPException(404, "Match not found")
    score = m.get("score", {}); balls = await db.balls.find({"match_id": match_id}).to_list(2000)
    fours = sum(1 for b in balls if b.get("runs_batter") == 4); sixes = sum(1 for b in balls if b.get("runs_batter") == 6); wickets = sum(1 for b in balls if b.get("wicket"))
    legal = score.get("legal_balls", 0); rr = (score.get("runs", 0) * 6 / legal) if legal else 0
    return {"match": m.get("name"), "home_team": m.get("home_team"), "away_team": m.get("away_team"), "runs": score.get("runs", 0), "wickets": score.get("wickets", 0), "overs": f"{legal // 6}.{legal % 6}", "run_rate": round(rr, 2), "fours": fours, "sixes": sixes, "wickets_in_feed": wickets, "deliveries_recorded": len(balls)}

@router.post("/matches/{match_id}/ask")
async def ask(match_id: str, body: AskBody, user=Depends(current_user)):
    limited(f"ask:{user['_id']}", 10)
    stats = await grounded_stats(match_id)
    if settings.gemini_api_key:
        prompt = f"Answer only using these verified match facts. If not answerable, say the data is not available. Facts: {stats}. Question: {body.question}"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent?key={settings.gemini_api_key}", json={"contents": [{"parts": [{"text": prompt}]}]})
                response.raise_for_status(); answer = response.json()["candidates"][0]["content"]["parts"][0]["text"]
                return {"answer": answer, "source": "MongoDB match statistics + Gemini", "stats": stats}
        except Exception:
            pass
    return {"answer": f"{stats['match']}: {stats['runs']}/{stats['wickets']} in {stats['overs']} overs. Run rate: {stats['run_rate']}. Fours: {stats['fours']}; sixes: {stats['sixes']}. I can only answer from recorded match data.", "source": "MongoDB match statistics", "stats": stats}

@router.post("/matches/{match_id}/simulate")
async def simulate(match_id: str, count: int = Query(1, ge=1, le=12), admin=Depends(admin_user)):
    events = []
    try:
        for _ in range(count): events.append(await deliver_ball(match_id))
    except ValueError as e: raise HTTPException(404, str(e))
    return {"delivered": len(events), "events": events}

@router.post("/admin/seed")
async def seed(admin=Depends(admin_user)):
    return {"message": "Admin authenticated. Demo match is created automatically when matches are requested."}

@router.get("/admin/users")
async def admin_users(admin=Depends(admin_user)):
    users = await get_db().users.find({}, {"password_hash": 0}).to_list(200)
    return {"users": [public_user(u) for u in users]}
