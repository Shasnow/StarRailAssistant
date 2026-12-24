from collections.abc import Mapping
from typing import Any


def desktop_profile(profile: Any) -> dict[str, Any]:
    """Normalize imported SRC profiles for SRA's PC keyboard/mouse adapter."""
    result = dict(profile) if isinstance(profile, Mapping) else {}
    platform = result.get("platform_profile")
    if (
        isinstance(platform, Mapping)
        and str(platform.get("mode", "")).lower() == "touch"
    ):
        session = result.get("session_profile")
        session = dict(session) if isinstance(session, Mapping) else {}
        session["resolution"] = "1920x1080"
        result["session_profile"] = session
    result["platform_profile"] = {"mode": "desktop"}
    return result
