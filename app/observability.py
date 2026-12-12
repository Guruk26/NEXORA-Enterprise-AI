"""Privacy-first Rius tracing. No telemetry is sent without RIUS_API_KEY."""
import os
import logging
from functools import wraps  # Imported, though `rius.observe` handles wrapping below

# Create a logger named after this module for status and error messages
log = logging.getLogger(__name__)


def initialize():
    """Call once, before instrumented app modules are loaded."""
    from dotenv import load_dotenv

    # Load environment variables from a .env file if present
    load_dotenv()

    # Skip tracing if no API key is set or if the kill switch (RIUS_DISABLED) is enabled
    if not os.getenv("RIUS_API_KEY") or os.getenv("RIUS_DISABLED", "false").lower() in (
        "1",
        "true",
        "yes",
    ):
        log.info("Rius observability disabled (no key or kill switch)")
        return

    try:
        import rius

        # Start Rius tracing without capturing message/prompt contents for privacy
        rius.init(
            service_name=os.getenv("RIUS_SERVICE_NAME", "atlas-ai-fde"),
            capture_content=False,
        )
        log.info("Rius observability enabled")
    except Exception:
        # Log the error, but don't crash the app if tracing fails to start
        log.exception(
            "Rius initialization failed; application will continue without telemetry"
        )


def trace(name):
    """Decorate sync/async functions; never export arguments or return values."""

    def decorate(fn):
        try:
            import rius

            # Wrap the function with a trace span while omitting inputs and outputs
            return rius.observe(
                name=name, capture_input=False, capture_output=False
            )(fn)
        except ImportError:
            # If the `rius` package isn't installed, leave the function unchanged
            return fn

    return decorate