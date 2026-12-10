from fastapi import FastAPI
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.utils import get_openapi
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
from api.parser import router as parser
from api.projects import router as projects
from api.scan import router as scan
from infrastructure.config import get_settings

app = FastAPI(
    title="drexapi",
    version="1.0.0",
    redoc_url=None,
    docs_url=None,
    lifespan=mcp_lifespan,
)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    openapi_schema = get_openapi(
        title="drexapi",
        version="1.0.0",
        description="Umm...you're not supposed to be here",
        routes=app.routes,
    )
    openapi_schema["info"]["x-logo"] = {"url": "https://drexfall.com/favicon.ico"}
    openapi_schema.setdefault("components", {})["securitySchemes"] = {
        "oauth2": {
            "type": "oauth2",
            "flows": {
                "implicit": {
                    "authorizationUrl": "https://auth.drexfall.com/oauth/authorize",
                    "scopes": {
                        "openid": "OpenID Connect",
                        "profile": "Profile",
                        "email": "Email",
                        "read:project": "Read projects",
                    },
                    # Auth0 binds the token to this API only when asked for its audience
                    "x-scalar-security-query": {
                        "audience": get_settings().auth0_audience
                    },
                }
            },
        }
    }
    for path_item in openapi_schema.get("paths", {}).values():
        for operation in path_item.values():
            params = (
                operation.get("parameters", []) if isinstance(operation, dict) else []
            )
            if any(
                p.get("in") == "header" and p.get("name") == "authorization"
                for p in params
            ):
                operation["security"] = [{"oauth2": []}]
    app.openapi_schema = openapi_schema
    return app.openapi_schema


app.openapi = custom_openapi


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
    route="/",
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
                        "x-scalar-redirect-uri": "http://localhost:8000",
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
