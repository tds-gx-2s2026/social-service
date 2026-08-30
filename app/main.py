from fastapi import FastAPI

app = FastAPI(title="social-service")


@app.get("/health")
def health():
    return {"status": "ok"}