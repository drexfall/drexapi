from fastapi import FastAPI
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from scalar_fastapi import AgentScalarConfig, Theme, add_scalar_reference

from api.accounts import router as accounts
from api.admin import router as admin
from api.bookd import admin as bookd_admin
from api.bookd import router as bookd
from api.bookd import social as bookd_social
from api.bookd import studio as bookd_studio
from api.carousels import router as carousels
from api.trackistor.routers import trackistor
from api.trackistor.routers import ingest as trackistor_ingest
from api.trackistor.routers import projects as trackistor_projects
from api.forms import router as forms
from api.mcp import lifespan as mcp_lifespan
from api.mcp import mcp_app
from api import openapi
from api.parser import router as parser
from api.projects import router as projects
from api.scan import router as scan
from infrastructure.config import get_settings


def _log_egress_ip() -> None:
    """Print the public IP this server's outgoing connections come from, once at startup, so it
    can be checked against MongoDB Atlas's IP access list. Runs in the background; never blocks
    startup or fails it."""
    import threading
    import urllib.request

    def run() -> None:
        try:
            with urllib.request.urlopen("https://api.ipify.org", timeout=5) as r:
                print(f"[startup] egress IP: {r.read().decode().strip()}", flush=True)
        except Exception as exc:  # no network, or the lookup service is down
            print(f"[startup] egress IP lookup failed: {exc}", flush=True)

    threading.Thread(target=run, daemon=True).start()


_log_egress_ip()


def _warm_landing_covers() -> None:
    """Starts downloading the landing page's covers (application/bookd/landing_covers.py) in the
    background, so the first visitor after a deploy doesn't wait for them. Never blocks startup."""
    from application.bookd import landing_covers

    landing_covers.warm()


_warm_landing_covers()

app = FastAPI(
    title="drexapi",
    version="1.0.0",
    redoc_url=None,
    docs_url=None,
    lifespan=mcp_lifespan,
)


openapi.install(app)


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse("favicon.ico")


app.add_middleware(
    CORSMiddleware,
    allow_origins=get_settings().cors_origin_list(),
    # auth is a bearer header, never a cookie: browsers need not send credentials
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
    # bookd's EPUB download names its file; a 429 says when to retry
    expose_headers=["Content-Disposition", "Retry-After"],
)
add_scalar_reference(
    app,
    route=openapi.DOCS_ROUTE,
    theme=Theme.BLUE_PLANET,
    telemetry=False,
    agent=AgentScalarConfig(disabled=True),
    authentication={
        "preferredSecurityScheme": "oauth2",
        "securitySchemes": {
            "oauth2": {
                "flows": {
                    "implicit": {
                        "x-scalar-client-id": "BkLJOciFVjsBjS5O84twVIwELywpPazu",
                        "x-scalar-redirect-uri": get_settings().docs_redirect_uri,
                        "authorizationUrl": "https://auth.drexfall.com/oauth/authorize",
                        "x-scalar-credentials-location": "header",
                        "selectedScopes": [
                            "openid",
                            "profile",
                            "read:project",
                            "email",
                        ],
                    }
                }
            }
        },
    },
    sources=openapi.scalar_sources(),
    servers=openapi.scalar_servers(),
    overrides={"documentDownloadType": "json"},
    integration=None,
)

# core / api
app.include_router(projects.router)
app.include_router(forms.router)
app.include_router(scan.crud)
app.include_router(carousels.router)
# trackistor (PartsPulse)
app.include_router(trackistor.router)
app.include_router(trackistor_projects.router)
app.include_router(trackistor_ingest.router)
app.include_router(parser.router)
# accounts / profiles
app.include_router(accounts.account_router)
app.include_router(accounts.profiles_router)
# admin
app.include_router(admin.router)
# bookd (book subscriptions)
app.include_router(bookd.router)
app.include_router(bookd_social.router)
app.include_router(bookd_admin.router)
app.include_router(bookd_studio.router)
app.include_router(bookd_studio.admin_router)
# After CORS, so it runs first: other websites get a 403 before anything else.
app.middleware("http")(bookd.bookd_origin_guard)
app.add_exception_handler(bookd.BookdError, bookd.bookd_error_handler)
app.add_exception_handler(
    RequestValidationError,
    bookd.bookd_validation_handler(request_validation_exception_handler),
)
# public scan resolver (kept last; /scan/{code_id})
app.include_router(scan.public)


@app.get("/health", tags=["meta"])
def health() -> dict:
    return {"status": "ok"}


# MCP (projects + forms). Must stay last: mounted at the root, it catches every path
# no route above claimed, which serves /mcp and its OAuth protected-resource metadata.
app.mount("/", mcp_app)
