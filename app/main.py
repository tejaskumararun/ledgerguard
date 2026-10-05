"""The FastAPI app: middleware, routers and error pages.
Run with: uvicorn app.main:app --reload"""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import mysql.connector
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app import db
from app.config import Settings, load_settings
from app.routers import admin, analyst, approvals, auth, customer
from app.security import LoginRequired, home_for
from app.templating import render, templates

log = logging.getLogger("ledgerguard")

ERROR_TITLES = {400: "Bad request", 403: "Not allowed", 404: "Page not found",
                409: "Could not complete", 500: "Something went wrong", 503: "Busy"}


def create_app(settings: Settings | None = None) -> FastAPI:
    """Tests pass their own settings (the test database); uvicorn uses .env."""
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = db.create_pool(settings)   # opened at startup, not at import
        app.state.house = db.house_accounts(app.state.pool)
        yield

    app = FastAPI(title="LedgerGuard", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.add_middleware(SessionMiddleware, secret_key=settings.secret_key,
                       session_cookie="lg_session", max_age=8 * 60 * 60,
                       same_site="lax", https_only=False)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    app.include_router(auth.router)
    app.include_router(customer.router)
    app.include_router(analyst.router)
    app.include_router(approvals.router)
    app.include_router(admin.router)

    @app.get("/")
    def index(request: Request):
        role = request.session.get("role")
        return RedirectResponse(home_for(role) if role else "/login", status_code=303)

    @app.exception_handler(LoginRequired)
    def login_required(request: Request, exc: LoginRequired):
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        # exc.detail is our own message when a route gives one, else Starlette's default
        message = exc.detail if exc.detail and exc.detail not in ("Not Found", "Forbidden") else None
        return render(request, "error.html",
                      {"title": ERROR_TITLES.get(exc.status_code, "Error"), "message": message},
                      status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    def bad_url(request: Request, exc: RequestValidationError):
        # Form fields all have defaults, so this is a malformed URL such as /transfers/abc
        return render(request, "error.html", {"title": ERROR_TITLES[404], "message": None},
                      status_code=404)

    @app.exception_handler(mysql.connector.Error)
    def database_error(request: Request, exc: mysql.connector.Error):
        message, status = db.user_message(exc)
        return render(request, "error.html",
                      {"title": ERROR_TITLES.get(status, "Error"), "message": message},
                      status_code=status)

    @app.exception_handler(Exception)
    def unexpected_error(request: Request, exc: Exception):
        # Runs outside the session middleware, so it cannot use render()
        log.exception("Unhandled error on %s %s", request.method, request.url.path)
        return templates.TemplateResponse(
            request, "error.html",
            {"user": None, "csrf_token": "", "flashes": [],
             "title": ERROR_TITLES[500], "message": None},
            status_code=500)

    return app


app = create_app()
