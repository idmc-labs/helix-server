"""
Hawk errors and alerts for operators: Sentry events with a fixed fingerprint per key, at most one
per key per HAWK_SENTRY_COOLDOWN_MINUTES, and a local log line for every report.
"""

import logging
import typing

import sentry_sdk
from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)


def hawk_report(
    key: str,
    message: str,
    level: str = "error",
    extra: typing.Optional[typing.Dict[str, typing.Any]] = None,
) -> None:
    """
    Sends `message` to Sentry unless the same `key` was sent within the cooldown, and logs it.
    Never raises. Local logs use WARNING: Sentry's logging integration turns ERROR records into
    events, which would bypass the cooldown.
    """
    extra = dict(extra or {})
    try:
        send = cache.add(f"hawk:sentry:{key}", 1, settings.HAWK_SENTRY_COOLDOWN_MINUTES * 60)
    except Exception:
        logger.warning("Hawk report cooldown check failed for %s", key, exc_info=True)
        send = True

    if not send:
        logger.warning("%s [%s, Sentry cooldown] %s", message, key, extra)
        return

    logger.warning("%s [%s] %s", message, key, extra)
    try:
        sentry_sdk.capture_message(message, level=level, fingerprint=["hawk", key], extras=extra)
    except Exception:
        logger.warning("Hawk report to Sentry failed for %s", key, exc_info=True)
