from fastapi import FastAPI

from app.routers import follows

app = FastAPI(title="social-service")

app.include_router(follows.router)


@app.get("/health")
def health():
    return {"status": "ok"}