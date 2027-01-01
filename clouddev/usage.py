"""Return only verified installation-owned budget data, never legacy account totals."""
from clouddev.budgeting import settings, spec, matches, describe, budget_name, KINDS


def usage(budgets, account, installation, now, state, supported):
    selected = settings(state["config"])
    scope = selected["budget_scope"]
    sync = state.get("budget_sync", {})
    status = sync.get("status","pending") if sync.get("settings")==selected else "pending"
    if not supported: status="upgrade-required"
    elif not state.get("budget_approved"):status="review-required"
    data = {"as_of":now.isoformat(),"scope":scope,"settings":selected,"status":status,"costs":{}}
    if scope=="off" or status in {"upgrade-required","review-required"} or sync.get("settings")!=selected:
        return data
    for kind in KINDS:
        if sync.get("items",{}).get(kind,{}).get("status")!="ready":continue
        try:
            target = spec(account, installation, kind, state["config"])
            budget = describe(budgets, account, budget_name(installation,kind))
            if budget is None or not matches(budget,target) or budget.get("HealthStatus",{}).get("Status")=="UNHEALTHY":
                data["status"]="pending"
                continue
            actual=budget.get("CalculatedSpend",{}).get("ActualSpend",{})
            if actual.get("Unit") != "USD":
                data["costs"][kind]=None
            else:
                data["costs"][kind]={"actual":actual.get("Amount"),"unit":"USD","limit":target["BudgetLimit"]["Amount"]}
        except Exception:
            data["status"]="error"
    return data
