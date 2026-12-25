from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from provider_lab.management.routes import create_router
from provider_lab.providers.stripe.management import (
    create_router as create_stripe_webhooks_router,
)
from provider_lab.runtime import Runtime


def create_management_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(
        title="Stay.Tips Provider Lab Control API",
        version="0.1.0",
        openapi_url="/api/openapi.json",
        docs_url="/api/docs",
        redoc_url="/api/redoc",
    )
    app.state.runtime = runtime
    app.include_router(create_router(runtime))
    app.include_router(create_stripe_webhooks_router(runtime))

    frontend_dist = Path(runtime.settings.frontend_dist)
    assets = frontend_dist / "assets"
    if assets.is_dir():
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    @app.get("/", include_in_schema=False, response_model=None)
    async def index() -> Response:
        index_file = frontend_dist / "index.html"
        if index_file.is_file():
            return FileResponse(index_file)
        return HTMLResponse(
            "<h1>Stay.Tips Provider Lab</h1>"
            "<p>Management UI has not been built. Run <code>npm run build</code> in frontend.</p>"
            '<p><a href="/api/docs">Control API documentation</a></p>'
        )

    return app
