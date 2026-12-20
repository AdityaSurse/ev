"""External-framework subprocess backends (Hermes Agent, OpenClaw)."""

from ev.evals.backends.external.hermes_agent import HermesBackend
from ev.evals.backends.external.openclaw import OpenClawBackend

__all__ = ["HermesBackend", "OpenClawBackend"]
