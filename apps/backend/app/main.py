import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.core.config import settings
from app.core.database import engine, Base, SessionLocal, sync_database_schema
from app.core.seeder import seed_rbac_data
from app.core.versioning import get_code_version
from app.api.v1.router import api_v1_router
import app.models  # Ensure all models are registered with Base.metadata

logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Production security guard
    if settings.ENV == "production":
        if not settings.JWT_SECRET or settings.JWT_SECRET.startswith("dev-jwt-secret"):
            raise RuntimeError("CRITICAL: Insecure development JWT_SECRET detected in production environment.")

    # Initialize database tables and seed canonical RBAC permissions
    # In production, schema migrations are strictly managed via Alembic
    try:
        if settings.AUTO_CREATE_TABLES and settings.ENV != "production":
            Base.metadata.create_all(bind=engine)
            sync_database_schema(engine)
        with SessionLocal() as db:
            seed_rbac_data(db)
        logger.info("Database initialized and RBAC seeded successfully.")
    except Exception as e:
        if settings.ENV == "production":
            logger.critical(f"FATAL: Production database initialization/seeding failed: {e}")
            raise RuntimeError(f"FATAL: Production database connection/seeding failed: {e}") from e
        logger.warning(f"Database initialization deferred or skipped: {e}")

    # Start in-process background worker daemon thread for seamless task execution
    import os
    if settings.ENV != "production" or os.getenv("ENABLE_IN_PROCESS_WORKER", "true").lower() in ("true", "1"):
        import threading
        from app.tasks.worker import main as worker_main
        worker_thread = threading.Thread(target=worker_main, daemon=True, name="in-process-worker")
        worker_thread.start()
        logger.info("Durable task background worker daemon started.")

    yield

app = FastAPI(
    title=settings.PROJECT_NAME,
    description="ML Studio: Leakage-controlled, no-code tabular machine learning platform",
    version="1.0.0",
    lifespan=lifespan,
)

from app.core.logging_middleware import StructuredLoggingMiddleware
from app.core.security_headers import SecurityHeadersMiddleware

app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(StructuredLoggingMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.BACKEND_CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(api_v1_router)

from datetime import datetime, timezone
from fastapi import Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

import uuid

STATUS_TITLES = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Resource Not Found",
    409: "Conflict",
    422: "Unprocessable Entity",
    429: "Too Many Requests",
    500: "Internal Server Error",
    503: "Service Unavailable",
}

def get_error_type(status_code: int, code: str) -> str:
    slug = code.lower().replace("_", "-")
    return f"https://api.mlstudio.dev/errors/{slug}"

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    msg = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
    status_title = STATUS_TITLES.get(exc.status_code, "HTTP Error")
    error_code = f"HTTP_{exc.status_code}"
    timestamp = datetime.now(timezone.utc).isoformat()

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "type": get_error_type(exc.status_code, error_code),
            "title": status_title,
            "status": exc.status_code,
            "detail": exc.detail,
            "instance": str(request.url.path),
            "request_id": request_id,
            "timestamp": timestamp,
            "error": {
                "status_code": exc.status_code,
                "code": error_code,
                "message": msg,
                "details": [
                    {"loc": [str(request.url.path)], "message": msg, "code": error_code}
                ],
                "path": str(request.url.path),
                "request_id": request_id,
                "timestamp": timestamp,
            },
        },
        headers=getattr(exc, "headers", None),
    )

from app.core.exceptions import StudioBaseException

@app.exception_handler(StudioBaseException)
async def studio_exception_handler(request: Request, exc: StudioBaseException):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    status_title = STATUS_TITLES.get(exc.status_code, "Application Error")
    timestamp = datetime.now(timezone.utc).isoformat()

    return JSONResponse(
        status_code=exc.status_code,
        content={
            "type": get_error_type(exc.status_code, exc.error_code),
            "title": status_title,
            "status": exc.status_code,
            "detail": exc.message,
            "instance": str(request.url.path),
            "request_id": request_id,
            "timestamp": timestamp,
            "error": {
                "status_code": exc.status_code,
                "code": exc.error_code,
                "message": exc.message,
                "details": exc.details or [
                    {"loc": [str(request.url.path)], "message": exc.message, "code": exc.error_code}
                ],
                "path": str(request.url.path),
                "request_id": request_id,
                "timestamp": timestamp,
            },
        },
    )

from fastapi.encoders import jsonable_encoder

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    request_id = request.headers.get("x-request-id") or str(uuid.uuid4())
    safe_errors = jsonable_encoder(exc.errors())
    timestamp = datetime.now(timezone.utc).isoformat()
    formatted_details = [
        {
            "loc": [str(x) for x in err.get("loc", [])],
            "message": str(err.get("msg", "Validation error")),
            "code": str(err.get("type", "VALUE_ERROR")),
        }
        for err in safe_errors
    ]
    return JSONResponse(
        status_code=422,
        content={
            "type": "https://api.mlstudio.dev/errors/request-validation-error",
            "title": "Unprocessable Entity",
            "status": 422,
            "detail": safe_errors,
            "instance": str(request.url.path),
            "request_id": request_id,
            "timestamp": timestamp,
            "error": {
                "status_code": 422,
                "code": "REQUEST_VALIDATION_ERROR",
                "message": "Request validation failed",
                "details": formatted_details,
                "path": str(request.url.path),
                "request_id": request_id,
                "timestamp": timestamp,
            },
        },
    )

from fastapi import APIRouter, Response, Depends, status
from sqlalchemy.orm import Session
from app.core.database import get_db
from app.services.health_service import HealthService
from app.schemas.health import (
    SubsystemHealth,
    LivenessResponse,
    ReadinessResponse,
    DetailedHealthResponse,
)

health_router = APIRouter(tags=["Health"])

@health_router.get("/health", summary="Backward-compatible baseline health probe")
def health_check():
    return {
        "status": "healthy",
        "service": settings.PROJECT_NAME,
        "api_version": "v1",
        "code_version": get_code_version(),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }

@health_router.get("/health/live", response_model=LivenessResponse, summary="Kubernetes / container liveness probe")
def liveness_check():
    service = HealthService()
    return service.check_liveness()

@health_router.get("/health/ready", response_model=ReadinessResponse, summary="Kubernetes / load-balancer deep readiness probe")
def readiness_check(response: Response, db: Session = Depends(get_db)):
    service = HealthService(db)
    is_ready, data = service.check_readiness(db)
    if not is_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return data

@health_router.get("/health/worker", response_model=SubsystemHealth, summary="Standalone worker health and heartbeat probe")
def worker_health_check(db: Session = Depends(get_db)):
    service = HealthService(db)
    return service.check_worker(db)

@health_router.get("/health/status", response_model=DetailedHealthResponse, summary="Multi-service subsystem observability and telemetry report")
def detailed_health_status(response: Response, db: Session = Depends(get_db)):
    service = HealthService(db)
    http_code, data = service.get_detailed_status(db, code_version=get_code_version())
    response.status_code = http_code
    return data

app.include_router(health_router)
app.include_router(health_router, prefix="/api/v1")

from pathlib import Path
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

_CANDIDATE_DIST_DIRS = [
    Path(__file__).resolve().parent.parent.parent / "apps" / "frontend" / "dist",
    Path(__file__).resolve().parent.parent.parent.parent / "apps" / "frontend" / "dist",
    Path(__file__).resolve().parent.parent / "dist",
    Path("apps/frontend/dist"),
    Path("frontend/dist"),
    Path("dist"),
]

_frontend_dist = next((d.resolve() for d in _CANDIDATE_DIST_DIRS if (d / "index.html").exists()), None)

if _frontend_dist:
    logger.info(f"Mounted frontend static bundle from: {_frontend_dist}")
    _assets_dir = _frontend_dist / "assets"
    if _assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        if full_path.startswith("api") or full_path.startswith("health") or full_path.startswith("docs") or full_path.startswith("openapi.json"):
            raise HTTPException(status_code=404, detail="Not Found")
        target_file = _frontend_dist / full_path
        if target_file.is_file():
            return FileResponse(str(target_file))
        return FileResponse(str(_frontend_dist / "index.html"))



