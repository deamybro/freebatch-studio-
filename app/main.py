"""FreeBatch Studio - FastAPI application entrypoint."""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.app_state import AppState
from app.config import BASE_DIR, get_settings
from app.mcp_server import create_mcp_http_app, create_mcp_server
from app.security import SecurityError

logger = logging.getLogger("freebatch")

settings = get_settings()
app_state = AppState(settings)
mcp_server = create_mcp_server(app_state)
mcp_http_app = create_mcp_http_app(mcp_server, settings)

TEMPLATES = Jinja2Templates(directory=str(BASE_DIR / "app" / "templates"))
STATIC_DIR = BASE_DIR / "app" / "static"

# Routes import ``app_state`` from this module, so they must be imported only
# after ``app_state`` has been constructed (avoids a circular-import failure).
from app.routes import api as api_routes  # noqa: E402
from app.routes import pages as page_routes  # noqa: E402
from app.routes import workspace as workspace_routes  # noqa: E402
from app.routes import storage as storage_routes  # noqa: E402


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp_server.session_manager.run():
        app_state.startup()
        yield
        await app_state.shutdown()


app = FastAPI(
    title="FreeBatch Studio",
    version=settings.version,
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _session_value() -> str:
    return hmac.new(
        settings.freebatch_access_token.encode(),
        b"freebatch-browser-session",
        hashlib.sha256,
    ).hexdigest()


_LOGIN_FAILURES: dict[str, list[float]] = {}


def _login_failures(client: str) -> list[float]:
    cutoff = time.monotonic() - 900
    recent = [stamp for stamp in _LOGIN_FAILURES.get(client, []) if stamp >= cutoff]
    _LOGIN_FAILURES[client] = recent
    return recent


@app.middleware("http")
async def deployment_auth(request: Request, call_next):
    """Protect hosted installs while preserving zero-config localhost use."""
    if not settings.freebatch_access_token or request.url.path in {"/login", "/healthz"} \
            or request.url.path.startswith("/static/"):
        return await call_next(request)
    supplied = ""
    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        supplied = authorization[7:].strip()
        valid = hmac.compare_digest(supplied, settings.freebatch_access_token)
    else:
        supplied = request.cookies.get("freebatch_session", "")
        valid = hmac.compare_digest(supplied, _session_value())
    if valid:
        return await call_next(request)
    if request.url.path.startswith(("/api/", "/mcp")):
        return JSONResponse(status_code=401, content={"detail": "authentication required"})
    return RedirectResponse("/login", status_code=303)


@app.get("/healthz")
async def healthz():
    app_state.db._query_one("SELECT 1 AS ok")
    return {"status": "ok", "service": "freebatch-studio", "version": settings.version}


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request):
    if not settings.freebatch_access_token:
        return RedirectResponse("/", status_code=303)
    return HTMLResponse("""<!doctype html><html><head><meta charset=\"utf-8\">
<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">
<title>Sign in · FreeBatch Studio</title><link rel=\"stylesheet\" href=\"/static/css/style.css\">
</head><body><main class=\"login-shell\"><form class=\"login-card\" method=\"post\">
<div class=\"brand-logo\">⚡</div><h1>FreeBatch Studio</h1>
<p>Enter the private access token for this studio.</p>
<input name=\"token\" type=\"password\" autocomplete=\"current-password\" required autofocus>
<button class=\"btn btn-primary\" type=\"submit\">Sign in</button></form></main></body></html>""")


@app.post("/login")
async def login(request: Request):
    client = request.client.host if request.client else "unknown"
    failures = _login_failures(client)
    if len(failures) >= 5:
        return HTMLResponse("Too many failed attempts. Try again later.", status_code=429)
    form = await request.form()
    if not hmac.compare_digest(
        str(form.get("token", "")), settings.freebatch_access_token,
    ):
        failures.append(time.monotonic())
        return HTMLResponse("Invalid access token", status_code=401)
    _LOGIN_FAILURES.pop(client, None)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        "freebatch_session", _session_value(), httponly=True, samesite="lax",
        secure=request.url.scheme == "https", max_age=60 * 60 * 24 * 30,
    )
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    voice_page = request.method == "GET" and request.url.path.startswith("/productions/") and request.url.path.endswith("/voice")
    microphone = "(self)" if voice_page else "()"
    response.headers["Permissions-Policy"] = f"camera=(), microphone={microphone}, geolocation=(), payment=()"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob: https:; media-src 'self' blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
        "form-action 'self'"
    )
    if request.url.scheme == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


@app.middleware("http")
async def csrf_guard(request: Request, call_next):
    if (
        request.method in ("POST", "PUT", "PATCH", "DELETE")
        and request.url.path.startswith("/api/")
    ):
        token = request.headers.get("x-csrf-token")
        try:
            app_state.csrf.validate(token)
        except SecurityError as exc:
            return JSONResponse(
                status_code=403,
                content={"detail": f"CSRF check failed: {exc}"},
            )
    return await call_next(request)


@app.exception_handler(SecurityError)
async def security_error_handler(request: Request, exc: SecurityError):
    return JSONResponse(status_code=400, content={"detail": str(exc)})


app.include_router(page_routes.router)
app.include_router(api_routes.router)
app.include_router(workspace_routes.router)
app.include_router(storage_routes.router)
# Mount last: the MCP app owns /mcp while all existing FastAPI routes keep
# precedence. Its lifespan is driven explicitly by the host lifespan above.
app.mount("/", mcp_http_app)


def run(host: str | None = None, port: int | None = None) -> None:
    import uvicorn

    uvicorn.run(
        "app.main:app",
        host=host or settings.host,
        port=port or settings.port,
        log_level=settings.log_level.lower(),
        reload=False,
    )


if __name__ == "__main__":
    run()
