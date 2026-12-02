# SPDX-License-Identifier: GPL-3.0-or-later
"""OCIO-aware image color-space selection for bridge-created textures."""

from __future__ import annotations

SRGB_ROLE = "srgb"
DATA_ROLE = "data"
ROLES = {SRGB_ROLE, DATA_ROLE}
SRGB_INTEROP_IDS = frozenset((SRGB_ROLE, "srgb_rec709_scene", "srgb_rec709_display"))
SRGB_FALLBACK_NAMES = frozenset(("sRGB", "sRGB Rec709", "sRGB - Rec709"))


def image_colorspace_info(image):
    if image is None:
        return None
    settings = getattr(image, "colorspace_settings", None)
    if settings is None:
        return None
    return {
        "name": settings.name,
        "interop_id": getattr(settings, "interop_id", None),
        "is_data": bool(settings.is_data),
    }


def set_image_colorspace(image, role):
    role = str(role or "").strip().lower()
    if role not in ROLES:
        raise ValueError(f"role must be one of {sorted(ROLES)}")
    settings = image.colorspace_settings
    supports_interop = hasattr(settings, "interop_id")
    settings.is_data = False
    if supports_interop:
        settings.interop_id = "NONE"
    if role == DATA_ROLE:
        settings.is_data = True
        return image_colorspace_info(image)

    resolved = False
    if supports_interop:
        try:
            settings.interop_id = SRGB_ROLE
            resolved = True
        except (TypeError, ValueError):
            available = [item.identifier for item in settings.bl_rna.properties["interop_id"].enum_items]
            selected = next(
                (item for item in ("srgb_rec709_scene", "srgb_rec709_display") if item in available),
                None,
            )
            if selected is not None:
                settings.interop_id = selected
                resolved = True
    if not resolved:
        try:
            settings.name = "sRGB"
        except (TypeError, ValueError) as exc:
            raise RuntimeError(
                "No compatible sRGB Rec709 color space is available in the active OCIO config"
            ) from exc

    info = image_colorspace_info(image)
    name = info["name"].strip().lower()
    interop_id = info["interop_id"]
    compatible = (
        interop_id in SRGB_INTEROP_IDS
        if interop_id is not None
        else name in {item.lower() for item in SRGB_FALLBACK_NAMES}
    )
    if info["is_data"] or "srgb" not in name or not compatible:
        raise RuntimeError(f"Image did not resolve to an sRGB Rec709 color space: {info}")
    return info
