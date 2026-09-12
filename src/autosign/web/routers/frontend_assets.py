from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

STATIC_DIR = Path(__file__).parents[1] / "static"


def create_frontend_assets_router() -> APIRouter:
    router = APIRouter()

    @router.get("/assets/autosign-icon.png", include_in_schema=False)
    async def autosign_icon() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "autosign-icon.png",
            media_type="image/png",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @router.get("/assets/accounts.js", include_in_schema=False)
    async def accounts_script() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "accounts.js",
            media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/assets/history.js", include_in_schema=False)
    async def history_script() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "history.js",
            media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/assets/browser.js", include_in_schema=False)
    async def browser_script() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "browser.js",
            media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/assets/notifications.js", include_in_schema=False)
    async def notifications_script() -> FileResponse:
        return FileResponse(
            STATIC_DIR / "notifications.js",
            media_type="text/javascript",
            headers={"Cache-Control": "no-store"},
        )

    return router
