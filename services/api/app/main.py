"""Point d'entrée FastAPI — Pierre Workspace."""
from fastapi import FastAPI

from .routers import admin, analytics, auth, documents, mail

app = FastAPI(title="Pierre Workspace API", version="1.0.0")

app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(analytics.router, prefix="/api/analytics", tags=["analytics"])
app.include_router(documents.router, prefix="/api/documents", tags=["documents"])
app.include_router(admin.router, prefix="/api/admin", tags=["admin"])
app.include_router(mail.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}