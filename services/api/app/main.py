"""Point d'entrée FastAPI — Pierre Workspace."""
import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .routers import admin, analytics, auth, documents, mail
from .routers.mail import snooze_wakeup_loop


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Démarre la tâche de fond de réveil des fils « En attente » (T15).

    La boucle tourne tant que vit l'application et s'arrête proprement à l'arrêt
    (annulation du `CancelledError`). Les échéances étant persistées dans les
    mots-clés des messages, elle reprend d'elle-même après un redémarrage.
    """
    wakeup = asyncio.create_task(snooze_wakeup_loop())
    try:
        yield
    finally:
        wakeup.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await wakeup


app = FastAPI(title="Pierre Workspace API", version="1.0.0", lifespan=lifespan)

app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(analytics.router, prefix="/api/analytics", tags=["analytics"])
app.include_router(documents.router, prefix="/api/documents", tags=["documents"])
app.include_router(admin.router, prefix="/api/admin", tags=["admin"])
app.include_router(mail.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}