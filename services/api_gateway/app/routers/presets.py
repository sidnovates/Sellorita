"""Brand presets for the Shop form: font pairings, colour palettes, tones, categories."""

from __future__ import annotations

from fastapi import APIRouter, Response

from common.brand_presets import presets

router = APIRouter(prefix="/brand-presets", tags=["shops"])


@router.get("")
async def brand_presets(response: Response) -> dict:
    """Static data (the same for every shop), so browsers may cache it for a day."""
    response.headers["Cache-Control"] = "public, max-age=86400"
    return presets()
