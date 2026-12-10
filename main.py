"""FastAPI entrypoint for Night Watch (Problem Statement §5)."""
import asyncio
import json
import logging
import os

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from engine import Session
from validation import validate_event

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("main")

app = FastAPI(title="Night Watch Rule Engine")

sessions: dict[str, Session] = {}
_global_lock = asyncio.Lock()


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/decide")
async def decide(request: Request):
    raw = await request.body()
    try:
        ev = json.loads(raw)
    except Exception:
        return JSONResponse(status_code=400, content={"error": "MALFORMED_JSON"})

    err = validate_event(ev, sessions)
    if err is not None:
        st, body = err
        return JSONResponse(status_code=st, content=body)

    sid = ev["session_id"]
    if ev["type"] == "SESSION_START":
        async with _global_lock:
            sess = sessions.get(sid)
            if sess is None:
                sess = Session(sid, ev["config"])
                sessions[sid] = sess
    else:
        sess = sessions[sid]

    st, body = await sess.submit(ev)
    return JSONResponse(status_code=st, content=body)


if __name__ == "__main__":
    import uvicorn
    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("main:app", host="0.0.0.0", port=port, workers=1)
