from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.database import get_db
from app.routers import blocks, follow_requests, follows, internal, profiles, reports

app = FastAPI(title="social-service")
app.include_router(blocks.router)
app.include_router(follow_requests.router)
app.include_router(follows.router)
app.include_router(internal.router)
app.include_router(profiles.router)
app.include_router(reports.router)
app.include_router(reports.admin_router)


@app.get("/health")
def health(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "error", "db": "unreachable"})
    return {"status": "ok", "db": "ok"}
