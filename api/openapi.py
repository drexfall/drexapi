"""OpenAPI documents: one for the whole API at /openapi.json, and one per app at
/openapi/{app}.json. An app is a folder under api/; a route belongs to the app whose
folder holds the module that defines its endpoint."""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.openapi.utils import get_openapi
from fastapi.routing import RouteContext, iter_route_contexts
from scalar_fastapi import OpenAPISource

from infrastructure.config import get_settings

TITLE = "drexapi"
VERSION = "1.0.0"
DESCRIPTION = "Umm...you're not supposed to be here"
# where Scalar serves the docs page
DOCS_ROUTE = "/"

APPS = sorted(
    p.name
    for p in Path(__file__).parent.iterdir()
    if p.is_dir() and not p.name.startswith(("_", "."))
)


def spec_url(app_name: str) -> str:
    return f"/openapi/{app_name}.json"


def app_of(route: RouteContext) -> str | None:
    """The api/ folder whose code defines this route's endpoint, if any."""
    parts = (getattr(route.endpoint, "__module__", None) or "").split(".")
    if len(parts) > 2 and parts[0] == "api" and parts[1] in APPS:
        return parts[1]
    return None


def _security_schemes() -> dict:
    return {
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


def build_openapi(routes: list, title: str) -> dict:
    schema = get_openapi(
        title=title, version=VERSION, description=DESCRIPTION, routes=routes
    )
    schema["info"]["x-logo"] = {"url": "https://drexfall.com/favicon.ico"}
    schema.setdefault("components", {})["securitySchemes"] = _security_schemes()
    for path_item in schema.get("paths", {}).values():
        for operation in path_item.values():
            params = (
                operation.get("parameters", []) if isinstance(operation, dict) else []
            )
            if any(
                p.get("in") == "header" and p.get("name") == "authorization"
                for p in params
            ):
                operation["security"] = [{"oauth2": []}]
    return schema


def scalar_servers() -> list[dict]:
    """The servers Scalar's requests can go to: this one, plus a deployment when
    DOCS_DEPLOYED_URL names one. Empty keeps Scalar's default, this server alone."""
    deployed = get_settings().docs_deployed_url.strip().rstrip("/")
    if not deployed:
        return []
    # a relative URL resolves against the docs page's own origin
    return [
        {"url": "/", "description": "Local"},
        {"url": deployed, "description": "Deployed"},
    ]


def scalar_sources() -> list[OpenAPISource]:
    return [
        OpenAPISource(title=name, slug=name, url=spec_url(name), default=i == 0)
        for i, name in enumerate(APPS)
    ]


def install(app: FastAPI) -> None:
    """Serve the combined document at app.openapi_url and one per app under /openapi/."""
    per_app: dict[str, dict] = {}

    def combined() -> dict:
        if app.openapi_schema is None:
            app.openapi_schema = build_openapi(app.routes, TITLE)
        return app.openapi_schema

    app.openapi = combined

    @app.get("/openapi/{app_name}.json", include_in_schema=False)
    def app_openapi(app_name: str) -> dict:
        if app_name not in APPS:
            raise HTTPException(404, f"No app named {app_name!r}")
        if app_name not in per_app:
            # included routers stay nested in app.routes: walk them to reach each route
            routes = [r for r in iter_route_contexts(app.routes) if app_of(r) == app_name]
            per_app[app_name] = build_openapi(routes, f"{TITLE} · {app_name}")
        return per_app[app_name]
