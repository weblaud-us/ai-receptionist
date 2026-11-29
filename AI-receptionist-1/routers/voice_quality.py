"""
Platform: how the voice agent sounds, in numbers (plan 2026-11-29 §9).

GET /platform/voice-quality?days=7     response times, fallbacks, audio stalls, guard hits, "are you an
                                        AI?" asks, early hang-ups; overall and per practice (platform admin)
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from config import settings
from core.auth import Principal, require_platform_admin
from core.services import voice_quality
from database.mongodb import get_db

voice_quality_router = APIRouter(prefix="/platform", tags=["Platform"])


@voice_quality_router.get("/voice-quality")
async def get_voice_quality(days: int = Query(default=7, ge=1, le=90),
                            admin: Principal = Depends(require_platform_admin)):
    out = await voice_quality.report(get_db(), days=days)
    return {**out, "region": settings.DEPLOYMENT_REGION or ""}
