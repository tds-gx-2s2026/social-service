import asyncio
import os
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app import auth, notification_dispatcher
from app.database import SessionLocal, get_db
from app.identity_profiles import get_profiles_batch
from app.observability import initialize_telemetry
from app.routers import blocks, follow_requests, follows, internal, lists, mutes, profiles, reports

NOTIFICATION_SERVICE_URL = os.environ.get("NOTIFICATION_SERVICE_URL", "").strip()
OUTBOX_DISPATCH_INTERVAL_SECONDS = float(os.environ.get("OUTBOX_DISPATCH_INTERVAL_SECONDS", "5"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Arranca el envío del outbox de notificaciones si está configurado.

    Sin NOTIFICATION_SERVICE_URL los eventos se acumulan y se mandan cuando se
    configure: social puede desplegarse antes que notification-service.
    """
    telemetry = initialize_telemetry(_app)
    task = None
    try:
        if notification_dispatcher.is_enabled(NOTIFICATION_SERVICE_URL, auth.INTERNAL_API_KEY):
            task = asyncio.create_task(
                notification_dispatcher.run_forever(
                    SessionLocal,
                    notification_dispatcher.http_sender(
                        NOTIFICATION_SERVICE_URL, auth.INTERNAL_API_KEY
                    ),
                    get_profiles_batch,
                    OUTBOX_DISPATCH_INTERVAL_SECONDS,
                )
            )
        yield
    finally:
        try:
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        finally:
            if telemetry is not None:
                await telemetry.shutdown()


app = FastAPI(title="social-service", lifespan=lifespan)
app.include_router(blocks.router)
app.include_router(mutes.router)
app.include_router(lists.router)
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
