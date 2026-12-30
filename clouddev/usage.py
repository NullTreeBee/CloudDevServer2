"""Read AWS budget alerts. Managed gateway usage is reported by diagnostics."""
def usage(cloudwatch,budgets,account,installation,now):
    data={"as_of":now.isoformat(),"costs":{}}
    for name in ("total","ergo"):
        try:
            budget=budgets.describe_budget(AccountId=account,BudgetName=f"clouddev2-{installation}-{name}")["Budget"]
            actual=budget.get("CalculatedSpend",{}).get("ActualSpend",{})
            data["costs"]["bedrock" if name=="ergo" else name]={"actual":actual.get("Amount"),"unit":actual.get("Unit","USD"),"limit":budget["BudgetLimit"]["Amount"]}
        except Exception:
            data["costs"]["bedrock" if name=="ergo" else name]=None
    return data
