"""Unified FastAPI application factory shared by ``app.api_server`` and ``main.py``."""

from contextlib import asynccontextmanager

from dotenv import load_dotenv

load_dotenv()

import app.logger  # noqa: E402, F401
import sentry_sdk  # noqa: E402
from fastapi import FastAPI, Request, Response  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from prometheus_fastapi_instrumentator import Instrumentator  # noqa: E402
from starlette.middleware.cors import CORSMiddleware  # noqa: E402

from app.api.main import api_router  # noqa: E402
from app.core.config import Environment, settings  # noqa: E402
from app.services.feishu_billing_facade import register_billing_exception_handlers  # noqa: E402
from app.site_settings import SiteSetting  # noqa: E402
from app.utils.uuid6 import uuid7  # noqa: E402


def custom_generate_unique_id(route: APIRoute) -> str:
    if route.tags and len(route.tags) > 0:
        return f"{route.tags[0]}-{route.name}"
    return f"api-{route.name}"


if settings.SENTRY_DSN and settings.ENVIRONMENT != "local":
    sentry_sdk.init(
        dsn=str(settings.SENTRY_DSN),
        enable_tracing=True,
        traces_sample_rate=settings.SENTRY_TRACES_SAMPLE_RATE,
        profiles_sample_rate=settings.SENTRY_PROFILES_SAMPLE_RATE,
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    SiteSetting.update_db_cache()
    yield


def create_app(*, enable_metrics: bool = True) -> FastAPI:
    root_path = settings.ROOT_PATH.rstrip("/") if settings.ROOT_PATH else ""
    enable_api_docs = settings.ENVIRONMENT != Environment.PRODUCTION
    application = FastAPI(
        title=settings.PROJECT_NAME,
        openapi_url=(
            f"{settings.API_V1_STR}/openapi.json" if enable_api_docs else None
        ),
        root_path=root_path,
        generate_unique_id_function=custom_generate_unique_id,
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def identify_browser(request: Request, call_next):
        browser_id = request.cookies.get(settings.BROWSER_ID_COOKIE_NAME)
        has_browser_id = bool(browser_id)
        if not browser_id:
            browser_id = uuid7()
        request.state.browser_id = browser_id
        response: Response = await call_next(request)
        if not has_browser_id:
            response.set_cookie(
                settings.BROWSER_ID_COOKIE_NAME,
                browser_id,
                max_age=settings.BROWSER_ID_COOKIE_MAX_AGE,
                httponly=True,
                secure=settings.SESSION_COOKIE_SECURE,
                samesite="lax",
            )
        return response

    @application.middleware("http")
    async def legacy_logout_oauth_shadow(request: Request, call_next):
        from app.auth.oauth_shadow import (
            clear_oauth_cookie_on_legacy_logout,
            is_legacy_logout_request,
        )

        response: Response = await call_next(request)
        if is_legacy_logout_request(request):
            clear_oauth_cookie_on_legacy_logout(request, response)
        return response

    # Starlette 按 LIFO 包裹中间件：最后注册 CORSMiddleware，确保 CORS 位于最外层
    if settings.BACKEND_CORS_ORIGINS or settings.BACKEND_CORS_ORIGIN_REGEXP:
        application.add_middleware(
            CORSMiddleware,
            allow_origins=[
                str(origin).strip("/") for origin in (settings.BACKEND_CORS_ORIGINS or [])
            ],
            allow_origin_regex=settings.BACKEND_CORS_ORIGIN_REGEXP,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    application.include_router(api_router, prefix=settings.API_V1_STR)
    register_billing_exception_handlers(application)

    from fastapi.exception_handlers import request_validation_exception_handler
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse

    @application.exception_handler(RequestValidationError)
    async def weekly_plan_validation_handler(request: Request, exc: RequestValidationError):
        path = request.url.path or ""
        weekly_plan_path = (
            "/crm/weekly-plan" in path
            or path.endswith("/internal/card-blocks")
            or "/internal/periods/" in path
            or "/internal/links/" in path
            or "/internal/ai/" in path
            or "/internal/reports/" in path
        )
        if not weekly_plan_path:
            return await request_validation_exception_handler(request, exc)
        fields: dict[str, str] = {}
        for err in exc.errors():
            loc_parts = [str(x) for x in err.get("loc", []) if x not in ("body", "query", "path")]
            key = ".".join(loc_parts) or "body"
            fields[key] = str(err.get("msg") or "校验失败")
        return JSONResponse(
            status_code=422,
            content={"detail": {"code": "VALIDATION_FAILED", "message": "请求校验失败", "fields": fields}},
        )

    if enable_metrics:
        Instrumentator().instrument(application).expose(
            application, endpoint="/metrics", include_in_schema=False
        )

    return application


app = create_app(enable_metrics=True)
