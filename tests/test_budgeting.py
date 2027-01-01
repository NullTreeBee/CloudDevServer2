"""Mocked AWS tests: no billing changes or inference calls."""
import copy
from datetime import datetime, timezone, timedelta
import json
from unittest import TestCase
from unittest.mock import Mock

from clouddev.budgeting import (budget_name, matches, reconcile, reconcile_one,
                               settings, spec, validate)
from clouddev.config import WorkspaceConfig
from clouddev.state import initial_state, new_request, approve, active
from clouddev.runner import step
from clouddev.usage import usage
from test_management import Memory, event, NOW, ID
from clouddev.api import route

ACCOUNT="123456789012"
INSTALL="abc12345"
EMAIL="test@example.invalid"
ENV={"BUDGET_MANAGED":"true","ACCOUNT":ACCOUNT,"INSTALLATION":INSTALL,"BUDGET_EMAIL":EMAIL}


class Missing(Exception):
    response={"Error":{"Code":"NotFoundException"}}


class FakeBudgets:
    def __init__(self):
        self.budgets={}
        self.notes={}
        self.calls=[]
        self.fail=set()
    def describe_budget(self,AccountId,BudgetName):
        self.calls.append(("describe",AccountId,BudgetName))
        if BudgetName in self.fail:raise PermissionError("denied")
        if BudgetName not in self.budgets:raise Missing()
        return {"Budget":copy.deepcopy(self.budgets[BudgetName])}
    def create_budget(self,AccountId,Budget,NotificationsWithSubscribers):
        self.calls.append(("create",AccountId,Budget["BudgetName"]))
        self.budgets[Budget["BudgetName"]]=copy.deepcopy(Budget)
        self.notes[Budget["BudgetName"]]=copy.deepcopy(NotificationsWithSubscribers)
    def update_budget(self,AccountId,NewBudget):
        self.calls.append(("update",AccountId,NewBudget["BudgetName"]))
        self.budgets[NewBudget["BudgetName"]]=copy.deepcopy(NewBudget)
    def delete_budget(self,AccountId,BudgetName):
        self.calls.append(("delete",AccountId,BudgetName))
        del self.budgets[BudgetName]
    def describe_notifications_for_budget(self,AccountId,BudgetName):
        return {"Notifications":[n["Notification"] for n in self.notes[BudgetName]]}
    def describe_subscribers_for_notification(self,AccountId,BudgetName,Notification):
        return {"Subscribers":next(n["Subscribers"] for n in self.notes[BudgetName] if n["Notification"]==Notification)}
    def create_notification(self,AccountId,BudgetName,Notification,Subscribers):
        self.calls.append(("notify",AccountId,BudgetName))
        self.notes[BudgetName].append({"Notification":Notification,"Subscribers":Subscribers})
    def create_subscriber(self,AccountId,BudgetName,Notification,Subscriber):
        self.calls.append(("subscribe",AccountId,BudgetName))
        next(n["Subscribers"] for n in self.notes[BudgetName] if n["Notification"]==Notification).append(Subscriber)


class BudgetTests(TestCase):
    def setUp(self):
        self.config=WorkspaceConfig().to_dict()
        self.state=initial_state(self.config)
        self.budgets=FakeBudgets()
        self.total=budget_name(INSTALL,"total")
        self.ai=budget_name(INSTALL,"bedrock")

    def test_default_scope_has_no_account_wide_fallback_and_uses_one_or_expression(self):
        self.assertEqual(settings(self.config)["budget_scope"],"workspace")
        filters=spec(ACCOUNT,INSTALL,"total",self.config)["FilterExpression"]
        self.assertEqual(filters,{"Or":[{"Tags":{"Key":"user:CloudDevServer2","Values":[INSTALL]}},
                                     {"Tags":{"Key":"iamPrincipal/CloudDevServer2","Values":[INSTALL]}}]})
        bedrock=spec(ACCOUNT,INSTALL,"bedrock",self.config)
        self.assertIn(filters,bedrock["FilterExpression"]["And"])
        self.assertIn({"Dimensions":{"Key":"SERVICE","Values":["Amazon Bedrock"]}},bedrock["FilterExpression"]["And"])
        self.assertNotIn("CostFilters",bedrock)
        other=spec(ACCOUNT,"different","total",self.config)
        self.assertNotEqual(other["FilterExpression"],filters)

    def test_account_scope_is_explicit_and_disabled_has_no_budget_spec(self):
        self.config["budget_scope"]="account"
        self.assertEqual(spec(ACCOUNT,INSTALL,"total",self.config)["CostFilters"],{})
        self.assertEqual(spec(ACCOUNT,INSTALL,"bedrock",self.config)["CostFilters"],{"Service":["Amazon Bedrock"]})
        self.config["budget_scope"]="off"
        with self.assertRaises(ValueError):spec(ACCOUNT,INSTALL,"total",self.config)
        for bad in ("all",None,True,{}):
            with self.assertRaises(ValueError):validate({**settings(self.config),"budget_scope":bad})
        with self.assertRaises(ValueError):validate({**settings(self.config),"budget_name":"other"})

    def test_confirm_filter_and_amount_before_releasing_spend(self):
        desired=spec(ACCOUNT,INSTALL,"total",self.config)
        reordered=copy.deepcopy(desired)
        reordered["FilterExpression"]["Or"].reverse()
        reordered["FilterExpression"]["Or"][0]["Tags"]["MatchOptions"]=["EQUALS","CASE_SENSITIVE"]
        reordered["BudgetLimit"]["Amount"]="25.0"
        self.assertTrue(matches(reordered,desired))
        self.assertFalse(matches({**desired,"FilterExpression":{"Tags":{"Key":"user:CloudDevServer2","Values":["other"]}}},desired))
        self.assertFalse(matches({**desired,"BudgetLimit":{"Amount":"999","Unit":"USD"}},desired))
        self.assertFalse(matches({**desired,"FilterExpression":{}},desired))

    def test_approval_required_before_creating_budget_and_legacy_names_never_touched(self):
        self.budgets.budgets["clouddev2-abc12345-total"]={}
        self.assertEqual(reconcile(self.state,self.budgets,ENV,NOW)["status"],"review-required")
        self.assertEqual(self.budgets.calls,[])
        self.state["budget_approved"]=True
        # Creates each budget, then verifies each on a later idle tick.
        for i in range(8):
            self.state["budget_sync"]=reconcile(self.state,self.budgets,ENV,NOW+timedelta(minutes=i))
        self.assertEqual(self.state["budget_sync"]["status"],"ready")
        self.assertTrue({self.total,self.ai}<=set(self.budgets.budgets))
        self.assertTrue(all(row[2] in {self.total,self.ai} for row in self.budgets.calls))
        calls=len(self.budgets.calls)
        self.state["budget_sync"]=reconcile(self.state,self.budgets,ENV,NOW+timedelta(minutes=9))
        self.assertEqual(len(self.budgets.calls),calls)
        self.assertEqual([n["Notification"]["Threshold"] for n in self.budgets.notes[self.total]],[80,100])

    def test_scope_change_and_disable_only_our_two_alerts(self):
        self.budgets.budgets["unrelated"]={"BudgetName":"unrelated"}
        self.budgets.budgets["clouddev2-abc12345-total"]={}
        for kind in ("total","bedrock"):
            self.assertFalse(reconcile_one(self.budgets,ACCOUNT,INSTALL,kind,self.config,EMAIL))
            self.assertTrue(reconcile_one(self.budgets,ACCOUNT,INSTALL,kind,self.config,EMAIL))
        self.config["budget_scope"]="account"
        self.assertFalse(reconcile_one(self.budgets,ACCOUNT,INSTALL,"total",self.config,EMAIL))
        self.assertEqual(self.budgets.budgets[self.total]["CostFilters"],{})
        self.config["budget_scope"]="workspace"
        self.assertFalse(reconcile_one(self.budgets,ACCOUNT,INSTALL,"total",self.config,EMAIL))
        self.assertIn("FilterExpression",self.budgets.budgets[self.total])
        self.config["budget_scope"]="off"
        for kind in ("total","bedrock"):
            self.assertFalse(reconcile_one(self.budgets,ACCOUNT,INSTALL,kind,self.config,EMAIL))
            self.assertTrue(reconcile_one(self.budgets,ACCOUNT,INSTALL,kind,self.config,EMAIL))
        self.assertEqual(set(self.budgets.budgets),{"unrelated","clouddev2-abc12345-total"})

    def test_missing_notification_is_repaired_without_removing_user_subscription(self):
        reconcile_one(self.budgets,ACCOUNT,INSTALL,"total",self.config,EMAIL)
        self.budgets.notes[self.total][0]["Subscribers"]=[{"SubscriptionType":"EMAIL","Address":"custom@example.invalid"}]
        self.assertFalse(reconcile_one(self.budgets,ACCOUNT,INSTALL,"total",self.config,EMAIL))
        self.assertEqual(len(self.budgets.notes[self.total][0]["Subscribers"]),2)
        self.assertTrue(reconcile_one(self.budgets,ACCOUNT,INSTALL,"total",self.config,EMAIL))

    def test_billing_failure_keeps_other_alert_independent_and_no_unsafe_fallback(self):
        self.state["budget_approved"]=True
        self.budgets.fail.add(self.total)
        for i in range(6):
            self.state["budget_sync"]=reconcile(self.state,self.budgets,ENV,NOW+timedelta(minutes=i))
        self.assertEqual(self.state["budget_sync"]["status"],"error")
        self.assertEqual(self.state["budget_sync"]["items"]["bedrock"]["status"],"ready")
        self.assertNotIn(self.total,self.budgets.budgets)
        self.assertEqual(sum(row[2]==self.total for row in self.budgets.calls),1)
        self.assertTrue(matches(self.budgets.budgets[self.ai],spec(ACCOUNT,INSTALL,"bedrock",self.config)))

    def test_usage_never_exposes_legacy_or_drifted_data(self):
        self.budgets.budgets["clouddev2-abc12345-total"]={"CalculatedSpend":{"ActualSpend":{"Amount":"999","Unit":"USD"}}}
        output=usage(self.budgets,ACCOUNT,INSTALL,NOW,self.state,False)
        self.assertEqual(output["status"],"upgrade-required");self.assertEqual(output["costs"],{})
        self.assertEqual(self.budgets.calls,[])
        self.state["budget_approved"]=True
        self.state["budget_sync"]={"settings":settings(self.config),"status":"ready","items":{"total":{"status":"ready"},"bedrock":{"status":"ready"}}}
        for kind in ("total","bedrock"):
            self.budgets.budgets[budget_name(INSTALL,kind)]={**spec(ACCOUNT,INSTALL,kind,self.config),"CalculatedSpend":{"ActualSpend":{"Amount":"1.23","Unit":"USD"}}}
        output=usage(self.budgets,ACCOUNT,INSTALL,NOW,self.state,True)
        self.assertEqual(output["costs"]["total"]["actual"],"1.23")
        self.budgets.budgets[self.total]["FilterExpression"]={"Tags":{"Key":"user:CloudDevServer2","Values":["other"]}}
        output=usage(self.budgets,ACCOUNT,INSTALL,NOW,self.state,True)
        self.assertNotIn("total",output["costs"])
        self.state["config"]["budget_scope"]="off"
        self.budgets.calls=[]
        self.assertEqual(usage(self.budgets,ACCOUNT,INSTALL,NOW,self.state,True)["costs"],{})
        self.assertEqual(self.budgets.calls,[])

    def test_budget_plan_works_while_running_and_runtime_stop_wins(self):
        s=self.state;s["instance_id"]="i-test";s["power"]="running"
        proposed={**settings(self.config),"budget_scope":"off"}
        updated,j=new_request(s,"configure-budget",ID,"admin",proposed,NOW)
        self.assertEqual(j["plan"]["current"],settings(self.config))
        updated=approve(updated,ID,j["plan_digest"],"admin",False,NOW)
        ws=Mock();ws.env=ENV;ws.budgets=self.budgets
        ws.owned_instances.return_value={"InstanceId":"i-test","State":{"Name":"running"}}
        updated=step(updated,ws,NOW)
        updated=step(updated,ws,NOW+timedelta(minutes=1))
        self.assertEqual(updated["config"]["budget_scope"],"off")
        self.assertTrue(updated["budget_approved"]);self.assertIsNone(active(updated))
        ws.ec2.stop_instances.assert_not_called()
        updated["runtime_seconds"]=60*3600
        result=step(updated,ws,NOW+timedelta(minutes=2))
        ws.ec2.stop_instances.assert_called_once_with(InstanceIds=["i-test"])
        self.assertEqual(result["power"],"stopping")
        self.assertEqual(self.budgets.calls,[])

    def test_api_rejects_scope_and_arbitrary_budget_names(self):
        store=Memory(self.state)
        for proposed in ({**settings(self.config),"budget_name":"unrelated"},{**settings(self.config),"budget_scope":"all"}):
            response=route(event("/api/jobs",{"id":ID,"action":"configure-budget","config":proposed}),store,self.state,"test",NOW,"eu-west-2")
            self.assertEqual(response["statusCode"],400)
        response=route(event("/api/jobs",{"id":ID,"action":"configure-budget","config":settings(self.config)}),store,self.state,"test",NOW,"eu-west-2")
        self.assertEqual(response["statusCode"],202)

    def test_installer_has_only_scoped_budget_permissions_no_budget_actions(self):
        from test_management import BuildTests
        BuildTests.setUpClass()
        resources=BuildTests.template["Resources"]
        self.assertFalse(any(r["Type"]=="AWS::Budgets::Budget" for r in resources.values()))
        for role in ("ApiRole","RunnerRole","RecoveryRole"):
            statements=resources[role]["Properties"]["Policies"][0]["PolicyDocument"]["Statement"]
            budgets=[s for s in statements if "budgets:" in json.dumps(s["Action"])]
            self.assertEqual(len(budgets),1)
            self.assertEqual(len(budgets[0]["Resource"]),2)
            self.assertIn("-cost-total",json.dumps(budgets[0]))
            self.assertIn("-cost-bedrock",json.dumps(budgets[0]))
            self.assertNotIn("BudgetAction",json.dumps(budgets[0]))
        self.assertIn("CloudDevServer2",json.dumps(resources["InstanceRole"]["Properties"]["Tags"]))
        self.assertIn("CloudDevServer2",json.dumps(resources["ApiFunction"]["Properties"]["Tags"]))
