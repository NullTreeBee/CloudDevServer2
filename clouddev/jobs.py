"""Pure lifecycle rules, not an authentication or persistence layer.

The durable adapter must authorize every command, enforce a single active
mutation per installation, and store transitions conditionally by revision.
Plan contents and release artifacts must be stored privately outside the UI.
"""
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import re
from uuid import uuid4

ACTIONS = frozenset({"install", "configure", "update-workspace", "update-controller",
                     "backup", "restore", "reset", "destroy-workspace"})
TERMINAL = frozenset({"succeeded", "failed", "cancelled"})
DESTRUCTIVE = frozenset({"reset", "destroy-workspace", "restore"})


def digest(data):
    if not isinstance(data, bytes):
        raise TypeError("Expected bytes")
    return sha256(data).hexdigest()


def check_digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError("Expected SHA-256 digest")


def check_time(now):
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Expected timezone-aware datetime")


@dataclass(frozen=True)
class Job:
    id: str
    action: str
    installation_id: str
    requested_by: str
    config_revision: int
    release_digest: str
    state: str = "queued"
    revision: int = 0
    plan_digest: str | None = None
    expires_at: datetime | None = None
    destructive: bool = False
    approved_by: str | None = None

    @classmethod
    def create(cls, action, installation_id, requested_by, config_revision, release_digest):
        if action not in ACTIONS:
            raise ValueError("Unsupported lifecycle action")
        if not all(isinstance(x, str) and x.strip() for x in (installation_id, requested_by)):
            raise ValueError("Installation and authenticated actor are required")
        if type(config_revision) is not int or config_revision < 0:
            raise ValueError("Invalid configuration revision")
        check_digest(release_digest)
        return cls(str(uuid4()), action, installation_id, requested_by, config_revision,
                   release_digest, destructive=action in DESTRUCTIVE)

    def _change(self, expected, new, **kwargs):
        if self.state not in expected:
            raise ValueError(f"Cannot transition from {self.state} to {new}")
        return replace(self, state=new, revision=self.revision + 1, **kwargs)

    def start_planning(self):
        return self._change({"queued"}, "planning")

    def publish_plan(self, plan_bytes, expires_at, now, *, destructive=False):
        check_time(now)
        check_time(expires_at)
        if expires_at <= now or type(destructive) is not bool:
            raise ValueError("Plan must have a future expiry and explicit risk")
        return self._change({"planning"}, "awaiting-approval",
                            plan_digest=digest(plan_bytes), expires_at=expires_at,
                            destructive=self.destructive or destructive)

    def _verify_plan(self, plan_digest, config_revision, now):
        check_time(now)
        check_digest(plan_digest)
        if self.plan_digest is None or not compare_digest(plan_digest, self.plan_digest):
            raise ValueError("Plan digest does not match")
        if self.expires_at is None or self.expires_at <= now:
            raise ValueError("Plan expired; create a new plan")
        if type(config_revision) is not int or config_revision != self.config_revision:
            raise ValueError("Configuration changed; create a new plan")

    def approve(self, actor, plan_digest, config_revision, now, *, acknowledge_destructive=False):
        self._verify_plan(plan_digest, config_revision, now)
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("Authenticated approving actor required")
        if self.destructive and acknowledge_destructive is not True:
            raise ValueError("Destructive changes require explicit acknowledgement")
        return self._change({"awaiting-approval"}, "approved", approved_by=actor)

    def start_apply(self, plan_bytes, config_revision, now, release_digest):
        self._verify_plan(digest(plan_bytes), config_revision, now)
        check_digest(release_digest)
        if not compare_digest(release_digest, self.release_digest):
            raise ValueError("Release changed; create a new plan")
        if not self.approved_by:
            raise ValueError("Plan has not been approved")
        return self._change({"approved"}, "applying")

    def finish(self, succeeded):
        if type(succeeded) is not bool:
            raise ValueError("Explicit build result required")
        return self._change({"applying"}, "succeeded" if succeeded else "failed")

    def fail_planning(self):
        return self._change({"planning"}, "failed")

    def cancel(self):
        return self._change({"queued", "planning", "awaiting-approval", "approved"}, "cancelled")
