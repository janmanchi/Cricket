import asyncio
from collections import defaultdict
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from .database import get_db

router = APIRouter()

class ConnectionHub:
    def __init__(self):
        self.rooms = defaultdict(set)
        # Serializes subscription/replay against broadcasts to avoid a replay/live race.
        self.lock = asyncio.Lock()

    async def broadcast(self, match_id, event):
        async with self.lock:
            dead = []
            for ws in list(self.rooms[match_id]):
                try:
                    await ws.send_json(event)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.rooms[match_id].discard(ws)

    def disconnect(self, match_id, ws):
        self.rooms[match_id].discard(ws)

hub = ConnectionHub()

@router.websocket("/ws")
async def match_socket(ws: WebSocket, matchId: str, since: int = 0):
    await ws.accept()
    try:
        db = get_db()
        # Register and replay while broadcasts are paused. New live events are
        # delivered only after the replay boundary has been sent.
        async with hub.lock:
            hub.rooms[matchId].add(ws)
            async for ball in db.balls.find({"match_id": matchId, "seq": {"$gt": since}}).sort("seq", 1):
                ball.pop("_id", None)
                await ws.send_json({"type": "ball", "data": ball})
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(matchId, ws)
    except Exception:
        hub.disconnect(matchId, ws)
