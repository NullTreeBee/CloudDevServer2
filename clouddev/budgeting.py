"""Installation-owned billing alerts, never AWS Budget Actions.

All budget names and cost filters are built here from trusted installation
identity. The controller cannot supply names, filters, account IDs or subscribers.
A failed billing call must never interfere with compute/runtime safety.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re

TAG = "CloudDevServer2"
KEYS = ("budget_scope", "monthly_budget_usd", "ergo_monthly_budget_usd")
KINDS = {"total": "monthly_budget_usd", "bedrock": "ergo_monthly_budget_usd"}
SCOPES = ("workspace", "account", "off")


def settings(config):
    return {"budget_scope": config.get("budget_scope", "workspace"),
            "monthly_budget_usd": config["monthly_budget_usd"],
            "ergo_monthly_budget_usd": config["ergo_monthly_budget_usd"]}


def validate(value):
    if not isinstance(value, dict) or set(value) != set(KEYS):
        raise ValueError("Invalid budget settings")
    if value["budget_scope"] not in SCOPES:
        raise ValueError("Invalid budget scope")
    for key in KEYS[1:]:
        if type(value[key]) is not int or not 1 <= value[key] <= 100000:
            raise ValueError("Budget alerts must be whole USD amounts from 1 to 100000")
    if value["ergo_monthly_budget_usd"] > value["monthly_budget_usd"]:
        raise ValueError("Bedrock alert must fit inside the total alert budget")
    return dict(value)


def budget_name(installation, kind):
    if not isinstance(installation, str) or not re.fullmatch(r"[a-z0-9]{8,16}", installation) or kind not in KINDS:
        raise ValueError("Invalid budget identity")
    # New names deliberately do not overlap the legacy CloudFormation-owned
    # total/ergo resources, which CloudFormation removes on template upgrade.
    return f"clouddev2-{installation}-cost-{kind}"


def spec(account, installation, kind, config):
    selected = validate(settings(config))
    if not isinstance(account, str) or not re.fullmatch(r"[0-9]{12}", account):
        raise ValueError("Invalid billing account")
    if selected["budget_scope"] == "off":
        raise ValueError("Budget monitoring is disabled")
    budget={"BudgetName": budget_name(installation, kind), "BudgetType": "COST", "TimeUnit": "MONTHLY",
            "BudgetLimit": {"Amount": str(selected[KINDS[kind]]), "Unit": "USD"}}
    if selected["budget_scope"] == "account":
        # Account opt-in intentionally monitors the AWS billing view, which
        # may include linked accounts for an Organizations payer. AWS does
        # not allow the LinkedAccount filter from a member account.
        budget["CostFilters"]={"Service":["Amazon Bedrock"]} if kind=="bedrock" else {}
        return budget
    # AWS resource tags and IAM principal attribution use distinct keys.
    # OR matches either on the same line item (not a sum of two reports).
    expression={"Or":[
        {"Tags": {"Key": "user:"+TAG, "Values": [installation]}},
        {"Tags": {"Key": "iamPrincipal/"+TAG, "Values": [installation]}}
    ]}
    if kind=="bedrock":
        expression={"And":[expression,{"Dimensions":{"Key":"SERVICE","Values":["Amazon Bedrock"]}}]}
    budget.update(FilterExpression=expression,Metrics=["UNBLENDED_COST"])
    return budget


def normalize_expression(expr):
    """Normalize only known harmless response differences. Fail closed on drift."""
    if not isinstance(expr, dict) or len(expr) != 1:
        raise ValueError("Unexpected budget expression")
    key, value = next(iter(expr.items()))
    if key in ("And", "Or") and isinstance(value, list):
        return (key, tuple(sorted(normalize_expression(item) for item in value)))
    if key in ("Tags", "Dimensions") and isinstance(value, dict) and set(value) <= {"Key", "Values", "MatchOptions"}:
        options = value.get("MatchOptions", ["EQUALS"])
        if set(options) - {"EQUALS", "CASE_SENSITIVE"} or not isinstance(value["Key"], str):
            raise ValueError("Unexpected budget match options")
        return (key, value["Key"], tuple(sorted(value["Values"])))
    raise ValueError("Unexpected budget filter")


def matches(actual, expected):
    try:
        limit, target = actual["BudgetLimit"], expected["BudgetLimit"]
        basic=(all(actual.get(k)==expected[k] for k in ("BudgetName","BudgetType","TimeUnit"))
               and limit["Unit"]==target["Unit"] and Decimal(limit["Amount"])==Decimal(target["Amount"]))
        if not basic:return False
        if "FilterExpression" in expected:
            return (not actual.get("CostFilters") and not actual.get("CostTypes")
                    and set(actual.get("Metrics",[]))==set(expected["Metrics"])
                    and normalize_expression(actual["FilterExpression"])==normalize_expression(expected["FilterExpression"]))
        return (not actual.get("FilterExpression") and not actual.get("Metrics")
                and actual.get("CostFilters",{})==expected["CostFilters"])
    except (KeyError, ValueError, TypeError, InvalidOperation):
        return False


def describe(client, account, name):
    try:
        return client.describe_budget(AccountId=account, BudgetName=name)["Budget"]
    except Exception as exc:
        if getattr(exc, "response", {}).get("Error", {}).get("Code") in {"NotFoundException", "ResourceNotFoundException"}:
            return None
        raise


def notifications(email):
    return [{"Notification":{"NotificationType":"ACTUAL","ComparisonOperator":"GREATER_THAN",
                             "Threshold":percent,"ThresholdType":"PERCENTAGE"},
             "Subscribers":[{"SubscriptionType":"EMAIL","Address":email}]} for percent in (80,100)]


def reconcile_one(client, account, installation, kind, config, email):
    """One replay-safe change per budget. Never broaden a rejected filter."""
    selected = validate(settings(config))
    name = budget_name(installation, kind)
    actual = describe(client, account, name)
    if selected["budget_scope"] == "off":
        if actual is not None:
            client.delete_budget(AccountId=account, BudgetName=name)
            return False
        return True
    expected = spec(account, installation, kind, config)
    if actual is None:
        client.create_budget(AccountId=account, Budget=expected,
                             NotificationsWithSubscribers=notifications(email))
        return False
    if not matches(actual, expected):
        client.update_budget(AccountId=account, NewBudget=expected)
        return False
    # Reconcile the two managed notification thresholds if someone removed
    # one. Do not remove or change any manually added subscriptions.
    configured = client.describe_notifications_for_budget(AccountId=account, BudgetName=name)
    for desired in notifications(email):
        wanted = desired["Notification"]
        exists = next((n for n in configured.get("Notifications", [])
                       if all(n.get(k) == v for k, v in wanted.items())), None)
        if not exists:
            client.create_notification(AccountId=account, BudgetName=name,
                                       Notification=wanted, Subscribers=desired["Subscribers"])
            return False
        current = client.describe_subscribers_for_notification(
            AccountId=account, BudgetName=name, Notification=wanted)
        if desired["Subscribers"][0] not in current.get("Subscribers", []):
            client.create_subscriber(AccountId=account, BudgetName=name,
                                     Notification=wanted, Subscriber=desired["Subscribers"][0])
            return False
    return True


def reconcile(state, client, env, now):
    """Check at most one budget per tick, and only while otherwise idle.

    Failure is recorded as a billing-specific status; retry later. A budget
    outage never blocks installation, start/stop, or the runtime guard.
    """
    selected = settings(state["config"])
    previous = state.get("budget_sync", {})
    same = previous.get("settings") == selected
    if env.get("BUDGET_MANAGED") != "true":
        return {"settings":selected, "status":"upgrade-required"}
    if not state.get("budget_approved"):
        return {"settings":selected, "status":"review-required"}
    items = dict(previous.get("items", {})) if same else {}
    for kind in KINDS:
        item = items.get(kind, {})
        if not item.get("checked_at"):
            break
        age = (now-datetime.fromisoformat(item["checked_at"])).total_seconds()
        wait = {"ready":86400,"error":900,"pending":180}.get(item.get("status"),0)
        if age >= wait:
            break
    else:
        return previous
    try:
        ready = reconcile_one(client, env["ACCOUNT"], env["INSTALLATION"], kind, state["config"], env["BUDGET_EMAIL"])
        status = "ready" if ready else "pending"
    except Exception:
        # Keep the other budget independent, and do not expose AWS details.
        status = "error"
    items[kind] = {"status":status, "checked_at":now.isoformat()}
    statuses = [items.get(k,{}).get("status","pending") for k in KINDS]
    overall = "error" if "error" in statuses else "ready" if all(x=="ready" for x in statuses) else "pending"
    return {"settings":selected, "status":overall, "items":items}
