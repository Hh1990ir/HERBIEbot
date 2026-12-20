"""Combined API v1 router.

The dashboard router (HTML + JSON used by the dashboard) is mounted at the
application root in ``app.main`` so that ``/dashboard`` and ``/api/...`` work
without an ``/api/v1`` prefix.  This router keeps the versioned API surface.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints import groups, stats, webhooks

api_router = APIRouter()

api_router.include_router(groups.router, prefix="/groups", tags=["groups"])
api_router.include_router(stats.router, prefix="/stats", tags=["stats"])
api_router.include_router(webhooks.router, tags=["webhooks"])
