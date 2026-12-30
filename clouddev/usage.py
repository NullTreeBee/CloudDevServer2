"""Read account-level cost alerts and model telemetry. No inference calls."""
from datetime import timedelta


def usage(cloudwatch,budgets,account,installation,now):
    data={"as_of":now.isoformat(),"costs":{},"model":{}}
    for name in ("total","ergo"):
        try:
            budget=budgets.describe_budget(AccountId=account,BudgetName=f"clouddev2-{installation}-{name}")["Budget"]
            actual=budget.get("CalculatedSpend",{}).get("ActualSpend",{})
            data["costs"][name]={"actual":actual.get("Amount"),"unit":actual.get("Unit","USD"),
                                 "limit":budget["BudgetLimit"]["Amount"]}
        except Exception:
            data["costs"][name]=None
    queries=[]
    for i,(metric,stat) in enumerate((("InputTokenCount","Sum"),("OutputTokenCount","Sum"),("Invocations","Sum"),("EstimatedTPMQuotaUsage","Maximum"))):
        queries.append({"Id":"m"+str(i),"MetricStat":{"Metric":{"Namespace":"AWS/Bedrock","MetricName":metric,
            "Dimensions":[{"Name":"ModelId","Value":"global.amazon.ergo-1.0"}]},"Period":60,"Stat":stat},"ReturnData":True})
    try:
        result=cloudwatch.get_metric_data(MetricDataQueries=queries,StartTime=now-timedelta(hours=24),EndTime=now,ScanBy="TimestampDescending")
        for value in result.get("MetricDataResults",[]):
            key=queries[int(value["Id"][1:])]["MetricStat"]["Metric"]["MetricName"]
            vals=value.get("Values",[])
            data["model"][key]=(max(vals) if key=="EstimatedTPMQuotaUsage" else sum(vals)) if vals and value.get("StatusCode")=="Complete" else None
    except Exception:
        data["model"]={}
    return data
