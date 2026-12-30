"""Non-secret, portable workspace configuration; no AWS calls."""
from dataclasses import asdict, dataclass, fields
import re

INSTANCE_TYPES = frozenset({
    "m7i-flex.large", "t3a.medium", "t3a.large", "t3a.xlarge", "t3a.2xlarge",
    "t3.medium", "t3.large", "t3.xlarge", "t3.2xlarge",
})


def whole(name, value, lower, upper):
    if type(value) is not int or not lower <= value <= upper:
        raise ValueError(f"{name} must be a whole number from {lower} to {upper}")


@dataclass(frozen=True)
class WorkspaceConfig:
    region: str = "eu-west-2"
    instance_type: str = "m7i-flex.large"
    root_gb: int = 24
    workspace_gb: int = 40
    max_session_hours: int = 2
    monthly_runtime_hours: int = 60
    monthly_budget_usd: int = 25
    enable_ergo: bool = False
    bedrock_region: str = "eu-west-2"
    ergo_monthly_budget_usd: int = 8
    agent_concurrency: int = 1
    backup_interval_hours: int = 0
    backup_limit: int = 7
    idle_minutes: int = 0
    hourly_compute_cents: int = 0
    notify_agent_completion: bool = False
    enable_vscode: bool = True
    enable_docker: bool = True
    enable_development_hub: bool = True
    auto_install_codex: bool = True
    enable_price_lookup: bool = True
    enable_sizing_advice: bool = True
    diagnostic_interval_minutes: int = 5
    gp3_monthly_mills_per_gib: int = 0  # optional USD rate * 1000; zero = unknown

    def __post_init__(self):
        for name in ("region", "bedrock_region"):
            value = getattr(self, name)
            if not isinstance(value, str) or not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-[0-9]+", value):
                raise ValueError(f"{name} must be an AWS region identifier")
        if not isinstance(self.instance_type, str) or self.instance_type not in INSTANCE_TYPES:
            raise ValueError("Unsupported instance type")
        whole("root_gb", self.root_gb, 20, 16384)
        whole("workspace_gb", self.workspace_gb, 20, 16384)
        whole("max_session_hours", self.max_session_hours, 1, 24)
        whole("monthly_runtime_hours", self.monthly_runtime_hours, 1, 60)
        if self.max_session_hours > self.monthly_runtime_hours:
            raise ValueError("Session limit must not exceed monthly runtime allowance")
        whole("monthly_budget_usd", self.monthly_budget_usd, 1, 100000)
        whole("ergo_monthly_budget_usd", self.ergo_monthly_budget_usd, 1, 100000)
        if self.ergo_monthly_budget_usd > self.monthly_budget_usd:
            raise ValueError("Ergo alert budget must fit inside the total alert budget")
        if type(self.enable_ergo) is not bool:
            raise ValueError("enable_ergo must be a boolean")
        whole("agent_concurrency", self.agent_concurrency, 1, 8)
        whole("backup_interval_hours", self.backup_interval_hours, 0, 168)
        if 0 < self.backup_interval_hours < 24:
            raise ValueError("Scheduled backups must be at least 24 hours apart")
        whole("backup_limit", self.backup_limit, 1, 30)
        whole("idle_minutes", self.idle_minutes, 0, 240)
        if 0 < self.idle_minutes < 15: raise ValueError("Idle stop must be at least 15 minutes")
        whole("hourly_compute_cents", self.hourly_compute_cents, 0, 100000)
        for name in ("notify_agent_completion", "enable_vscode", "enable_docker",
                     "enable_development_hub", "auto_install_codex",
                     "enable_price_lookup", "enable_sizing_advice"):
            if type(getattr(self, name)) is not bool:
                raise ValueError(f"{name} must be a boolean")
        whole("diagnostic_interval_minutes", self.diagnostic_interval_minutes, 0, 120)
        if 0 < self.diagnostic_interval_minutes < 5:
            raise ValueError("Automatic diagnostics must be at least 5 minutes apart")
        if self.idle_minutes and (not self.enable_development_hub or not self.enable_docker
                                  or self.diagnostic_interval_minutes != 5):
            raise ValueError("Idle stop needs the development hub, Docker and 5-minute diagnostics")
        if self.notify_agent_completion and (not self.enable_development_hub or not self.diagnostic_interval_minutes):
            raise ValueError("Agent notifications need the development hub and automatic diagnostics")
        whole("gp3_monthly_mills_per_gib", self.gp3_monthly_mills_per_gib, 0, 10000)

    @classmethod
    def from_dict(cls, value):
        if not isinstance(value, dict):
            raise ValueError("Configuration must be an object")
        unknown = set(value) - {f.name for f in fields(cls)}
        if unknown:
            # Don't log unknown inputs: a client could accidentally submit credentials.
            raise ValueError("Unknown configuration fields")
        return cls(**value)

    def to_dict(self):
        return asdict(self)


def service_features(config):
    """Old state without flags retains today's installed services."""
    return {**{name: config.get(name, True) for name in
            ("enable_vscode", "enable_docker", "enable_development_hub")},
            "agent_concurrency": config.get("agent_concurrency",1)}
