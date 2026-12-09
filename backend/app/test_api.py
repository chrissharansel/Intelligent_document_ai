
from fastapi import FastAPI

app = FastAPI(title="Intelligent Document AI")

@app.get("/")
def home():
    return {
        "message": "Intelligent Document AI Backend is running"
    }

@app.get("/health")
def health():
    return {"status": "healthy"}

