from __future__ import annotations

from fastapi import APIRouter

from app.api.dependencies import coordinator
from app.api.routes_auth import router as auth_router
from app.api.routes_intel import router as intel_router
from app.api.routes_missions import router as missions_router
from app.api.routes_ops import router as ops_router
from app.api.routes_resources import router as resources_router

router = APIRouter(prefix="/api", tags=["reliefgrid"])
router.include_router(auth_router)
router.include_router(ops_router)
router.include_router(resources_router)
router.include_router(missions_router)
router.include_router(intel_router)

__all__ = ["coordinator", "router"]
