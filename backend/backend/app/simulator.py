import random
import asyncio
import httpx
from datetime import datetime, timezone
from .database import get_db
from .websocket import hub
from .settings import settings

OUTCOMES = [(0, 0, False, True, "dot ball"), (1, 0, False, True, "single"), (2, 0, False, True, "two runs"), (3, 0, False, True, "three runs"), (4, 0, False, True, "FOUR!"), (6, 0, False, True, "SIX!"), (0, 1, False, False, "wide"), (0, 0, True, True, "WICKET!")]

async def deliver_ball(match_id: str):
    db = get_db(); match = await db.matches.find_one({"_id": match_id})
    if not match: raise ValueError("Match not found")
    state = match.get("score", {"runs": 0, "wickets": 0, "legal_balls": 0, "innings": 1})
    seq = int(match.get("last_seq", 0)) + 1
    batter, extras, wicket, legal, label = random.choices(OUTCOMES, weights=[28, 25, 8, 2, 12, 7, 5, 3])[0]
    total = batter + extras
    legal_balls = state["legal_balls"] + int(legal)
    over = state["legal_balls"] // 6; ball_no = state["legal_balls"] % 6 + 1
    new_score = {"runs": state["runs"] + total, "wickets": min(10, state["wickets"] + int(wicket)), "legal_balls": legal_balls, "innings": state["innings"]}
    event = {"match_id": match_id, "seq": seq, "innings": state["innings"], "over": over, "ball": ball_no, "runs_batter": batter, "extras": extras, "total_runs": total, "wicket": wicket, "legal_delivery": legal, "commentary": label, "created_at": datetime.now(timezone.utc).isoformat()}
    await db.balls.insert_one(event)
    await db.matches.update_one({"_id": match_id}, {"$set": {"score": new_score, "last_seq": seq, "updated_at": datetime.now(timezone.utc)}})
    # Settle predictions once a legal over is complete.
    if legal and legal_balls > 0 and legal_balls % 6 == 0:
        completed_over = legal_balls // 6 - 1
        over_balls = await db.balls.find({"match_id": match_id, "innings": state["innings"], "over": completed_over}).to_list(20)
        over_runs = sum(x.get("total_runs", 0) for x in over_balls)
        actual_bucket = "0-5" if over_runs <= 5 else ("6-10" if over_runs <= 10 else "11+")
        predictions = await db.predictions.find({"match_id": match_id, "innings": state["innings"], "over": completed_over, "points": 0}).to_list(1000)
        for prediction in predictions:
            earned = 10 if prediction["bucket"] == actual_bucket else 0
            await db.predictions.update_one({"_id": prediction["_id"]}, {"$set": {"points": earned, "actual_bucket": actual_bucket, "over_runs": over_runs, "settled": True}})
            if earned:
                try:
                    from bson import ObjectId
                    await db.users.update_one({"_id": ObjectId(prediction["user_id"])}, {"$inc": {"points": earned}})
                except Exception:
                    pass
    event.pop("_id", None)
    await hub.broadcast(match_id, {"type": "ball", "data": event})
    if settings.gemini_api_key:
        asyncio.create_task(generate_ai_commentary(match_id, seq, event))
    return event

async def generate_ai_commentary(match_id: str, seq: int, event: dict):
    """Generate optional AI commentary after delivery persistence and fan-out."""
    prompt = (f"Write one short, energetic but factual cricket commentary sentence for this delivery. "
              f"Only use these facts: batter runs={event['runs_batter']}, extras={event['extras']}, "
              f"wicket={event['wicket']}, total={event['total_runs']}, event={event['commentary']}. "
              "Do not invent player names or match context.")
    try:
        async with httpx.AsyncClient(timeout=12) as client:
            response = await client.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{settings.gemini_model}:generateContent?key={settings.gemini_api_key}",
                json={"contents": [{"parts": [{"text": prompt}]}]})
            response.raise_for_status()
            text = response.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
            await get_db().balls.update_one({"match_id": match_id, "seq": seq}, {"$set": {"ai_commentary": text}})
            await hub.broadcast(match_id, {"type": "commentary", "seq": seq, "text": text})
    except Exception:
        # AI failure must never interrupt score delivery.
        return
