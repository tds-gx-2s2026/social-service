from fastapi import FastAPI

from app.routers import follows, internal

app = FastAPI(title="social-service")

app.include_router(follows.router)
app.include_router(internal.router)


@app.get("/health")
def health():
    return {"status": "ok"}
