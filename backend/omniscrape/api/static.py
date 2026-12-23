"""Serves the built dashboard, so one container is enough."""

from __future__ import annotations

from pathlib import Path

from starlette.exceptions import HTTPException
from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

_CANDIDATES = (Path(__file__).resolve().parents[3] / "frontend" / "dist", Path("/app/frontend_dist"))


def find_frontend() -> Path | None:
    return next((path for path in _CANDIDATES if (path / "index.html").is_file()), None)


class Dashboard(StaticFiles):
    """Files as they are, and index.html for every address that the dashboard's own router handles."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "There is nothing at this address. See /api/docs.")
        try:
            response = await super().get_response(path, scope)
        except HTTPException as exc:
            # A missing script must stay a 404. Answering with HTML would only confuse the browser.
            is_file = path != "." and "." in path.rsplit("/", 1)[-1]
            if exc.status_code != 404 or path.startswith("assets/") or is_file:
                raise
            path = "index.html"
            response = await super().get_response(path, scope)
        # File names under assets/ contain a hash of the content, so those files never change.
        response.headers["Cache-Control"] = (
            "public, max-age=31536000, immutable" if path.startswith("assets/") else "no-cache"
        )
        return response
