"""Point d'entrée FastAPI — Pierre Workspace."""
import asyncio
import contextlib
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .routers import admin, analytics, auth, dashboard, documents, hotel, invitations, mail
from .routers.mail import snooze_wakeup_loop

# Journalisation applicative (T21) : rend visibles les traces INFO de la couche
# métier (ex. durée/résultat des appels JMAP de `jmap_client`). uvicorn ne pose un
# gestionnaire que sur ses propres loggers ; sans cette configuration, les traces
# `app.*` seraient supprimées par le gestionnaire de dernier recours (niveau WARNING).
# On tait les journaux bavards des bibliothèques réseau pour garder une trace lisible.
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

# Les jetons d'invitation circulent dans le **chemin** de deux routes publiques
# (`/api/invitations/{token}` et `/api/invitations/{token}/accept`). Le journal
# d'accès d'uvicorn consigne l'URL telle quelle : un jeton valide y resterait
# lisible et suffirait à créer un compte. On masque le segment avant écriture.
INVITATION_TOKEN_SEGMENT = re.compile(r"(/api/invitations/)[^/?#\s]+")


def mask_invitation_tokens(path: str) -> str:
    """Remplace le jeton d'invitation d'une URL par `***` (suffixe conservé)."""
    return INVITATION_TOKEN_SEGMENT.sub(r"\1***", path)


class MaskInvitationTokens(logging.Filter):
    """Retire le jeton d'invitation des lignes du journal d'accès uvicorn.

    uvicorn journalise `(client_addr, method, full_path, http_version,
    status_code)` dans `record.args` : on réécrit le chemin (3ᵉ champ) en
    conservant la forme du message et le format `AccessFormatter`.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            record.args = (
                args[0],
                args[1],
                mask_invitation_tokens(args[2]),
                args[3],
                args[4],
            )
        return True


logging.getLogger("uvicorn.access").addFilter(MaskInvitationTokens())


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
app.include_router(dashboard.router, prefix="/api/dashboard", tags=["dashboard"])
app.include_router(documents.router, prefix="/api/documents", tags=["documents"])
app.include_router(admin.router, prefix="/api/admin", tags=["admin"])
app.include_router(hotel.router, prefix="/api/hotel", tags=["hotel"])
app.include_router(invitations.router, prefix="/api/invitations", tags=["invitations"])
app.include_router(mail.router)


@app.get("/api/health")
def health():
    return {"status": "ok"}