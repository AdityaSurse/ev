"""Skill source resolvers — Hermes, OpenClaw, generic GitHub."""

from ev.skills.sources.base import ResolvedSkill, SourceResolver
from ev.skills.sources.github import GitHubResolver
from ev.skills.sources.hermes import HERMES_REPO_URL, HermesResolver
from ev.skills.sources.openclaw import OPENCLAW_REPO_URL, OpenClawResolver

__all__ = [
    "GitHubResolver",
    "HERMES_REPO_URL",
    "HermesResolver",
    "OPENCLAW_REPO_URL",
    "OpenClawResolver",
    "ResolvedSkill",
    "SourceResolver",
]
