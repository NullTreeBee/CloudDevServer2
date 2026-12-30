"""DynamoDB optimistic persistence, without any SDK dependency at import time."""
import copy
import json


class Conflict(Exception):
    pass


class DynamoStore:
    def __init__(self, client, table, installation):
        self.client, self.table, self.installation = client, table, installation

    def read(self, default):
        item = self.client.get_item(TableName=self.table,
            Key={"pk": {"S": self.installation}}, ConsistentRead=True).get("Item")
        if item is None:
            return copy.deepcopy(default)
        state = json.loads(item["document"]["S"])
        if state["revision"] != int(item["revision"]["N"]):
            raise ValueError("Corrupt revision")
        return state

    def write(self, previous, updated):
        result = copy.deepcopy(updated)
        result["revision"] = previous["revision"] + 1
        try:
            self.client.put_item(TableName=self.table, Item={
                "pk": {"S": self.installation}, "revision": {"N": str(result["revision"])},
                "document": {"S": json.dumps(result, separators=(",", ":"), allow_nan=False)},
            }, ConditionExpression="attribute_not_exists(pk) OR #r = :old" if previous["revision"] == 0 else "#r = :old",
                ExpressionAttributeNames={"#r": "revision"},
                ExpressionAttributeValues={":old": {"N": str(previous["revision"])}})
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise Conflict("State changed; reload") from None
            raise
        return result
