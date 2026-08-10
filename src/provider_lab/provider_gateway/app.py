from fastapi import FastAPI

from provider_lab.providers.airroi.routes import create_router as create_airroi_router
from provider_lab.providers.alloggiati.routes import create_router as create_alloggiati_router
from provider_lab.providers.apify.routes import create_router as create_apify_router
from provider_lab.providers.channex.routes import create_router as create_channex_router
from provider_lab.providers.esignature.routes import create_router as create_esignature_router
from provider_lab.providers.istat.routes import create_router as create_istat_router
from provider_lab.providers.sdi.routes import create_router as create_sdi_router
from provider_lab.providers.stripe.routes import create_router as create_stripe_router
from provider_lab.providers.turismo5.routes import create_router as create_turismo5_router
from provider_lab.runtime import Runtime


def create_provider_app(runtime: Runtime) -> FastAPI:
    app = FastAPI(
        title="Stay.Tips Provider-Compatible Gateway",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = runtime

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ready", "surface": "provider"}

    app.include_router(create_apify_router(runtime))
    app.include_router(create_channex_router(runtime))
    app.include_router(create_sdi_router(runtime))
    app.include_router(create_turismo5_router(runtime))
    app.include_router(create_stripe_router(runtime))
    app.include_router(create_alloggiati_router(runtime))
    app.include_router(create_esignature_router(runtime))
    app.include_router(create_airroi_router(runtime))
    app.include_router(create_istat_router(runtime))
    return app
