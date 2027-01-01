"""Typed optional feature policy shared by the controller and private workspace."""
import json
from pathlib import Path

DEFAULT = {
    "opencode": True, "vscode": True, "files": True, "hub": True,
    "projects": True, "codex": True, "previews": True, "github_login": True,
    "managed_ai": True, "cost_insights": True, "usage_display": True,
    "max_parallel_agents": 8, "docker": True, "sizing_advice": True,
}
# Keep DEFAULT as the legacy fallback for older feature policies. New
# installations and the explicit recommended profile use a separate policy.
RECOMMENDED = {**DEFAULT, "previews": False, "max_parallel_agents": 1}
POLICY = Path("/etc/clouddev2/features.json")


def validate_features(value):
    if not isinstance(value, dict) or not set(DEFAULT)-{"docker","sizing_advice"} <= set(value) <= set(DEFAULT):
        raise ValueError("Supply exactly the supported feature settings")
    value = {**DEFAULT, **value}
    if any(type(value[k]) is not bool for k in DEFAULT if k != "max_parallel_agents"):
        raise ValueError("Feature switches must be booleans")
    if type(value["max_parallel_agents"]) is not int or not 1 <= value["max_parallel_agents"] <= 8:
        raise ValueError("Parallel agent limit must be 1–8")
    return dict(value)


validate = validate_features

def desired(state):
    return validate_features(state.get("features", DEFAULT))


def effective(value):
    flags = validate_features(value)
    flags["projects"] = flags["hub"] and flags["projects"]
    flags["previews"] = flags["projects"] and flags["previews"]
    flags["github_login"] = flags["projects"] and flags["github_login"]
    flags["sizing_advice"] = flags["cost_insights"] and flags["sizing_advice"]
    flags["managed_ai"] = flags["opencode"] and flags["managed_ai"]
    return flags


def read_policy():
    try:
        return validate_features(json.loads(POLICY.read_text()))
    except FileNotFoundError:
        return dict(DEFAULT)


def routes(value):
    flags = effective(value)
    return {
        8446: 4096 if flags["opencode"] else None,
        8445: 8080 if flags["vscode"] else None,
        8447: 8090 if flags["files"] or flags["hub"] else None,
        **{port: 8092 + port - 8448 if flags["previews"] else None for port in range(8448, 8452)},
    }


def hub_action_feature(action):
    if action in {"github-status", "github-login", "github-cancel"}:
        return "github_login"
    if action in {"preview-start", "preview-stop"}:
        return "previews"
    if action in {"account", "login", "models", "agent-create", "saved-agents", "import-agent", "prompt",
                  "review-agent", "interrupt", "approval", "read", "archive"}:
        return "codex"
    if action == "keep-awake":
        return "hub"
    return "projects"


def hub_allowed(value, action):
    flags = effective(value)
    feature = hub_action_feature(action)
    return flags["hub"] and flags[feature] and (feature != "codex" or flags["projects"])
