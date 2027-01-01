"""Durable serial software queue; no AWS or GitHub network calls."""
import copy
import json
import unittest
from datetime import timedelta
from unittest.mock import Mock

from clouddev.api import route
from clouddev.state import active, approve, cancel, checksum, new_request, promote_update, queue_releases, update_queue_supported
from clouddev.runner import step as runner_step
from clouddev.releases import ReleaseStore, validate_release
from test_management import Memory, NOW, event, state

ID="software-batch-123456"
API={"component":"api","version":"2.0.11","digest":"a"*64}
RUNNER={"component":"runner","version":"2.0.11","digest":"b"*64}
CONTROLLER={"version":"2.0.11","digest":"c"*64}
TOOL={"tool":"codex","version":"2.0.11","tool_version":"1.2.3","digest":"d"*64}


def ready_state():
    s=state()
    s["release_runtime"]={"runner":{"lambda_version":"3","version":"2.0.10","update_queue_protocol":1}}
    s["backend_versions"]={"runner":"3"}
    return s


def enqueue(s, items, batch=ID, now=NOW):
    return queue_releases(s,batch,[i["digest"] for i in items],"admin",items,now)


class QueueStateTests(unittest.TestCase):
    def test_fifo_and_existing_worker_sees_one_job(self):
        s,jobs=enqueue(ready_state(),[CONTROLLER,RUNNER,API])
        self.assertIsNone(active(s))
        self.assertEqual([j["proposed"] for j in jobs],[API,RUNNER,CONTROLLER])
        self.assertTrue(all(j["status"]=="queued" and j["approved_by"]=="admin" and checksum(j["plan"])==j["plan_digest"] for j in jobs))
        ws=Mock();ws.owned_instances.return_value=None
        s=runner_step(s,ws,NOW)
        self.assertEqual(active(s)["proposed"],API)
        self.assertEqual(active(s)["step"],"approved")
        self.assertEqual(len(s["update_queue"]),2)
        self.assertEqual(promote_update(s,NOW),s)
        self.assertEqual(sum(j["status"]=="queued" for j in s["jobs"]),1)
        active(s).update(status="succeeded",completed=NOW.isoformat())
        # A separate approval can wait longer than the old 30 minute plan
        # timeout; activation starts a fresh bounded worker timer.
        later=NOW+timedelta(hours=1)
        s=runner_step(s,ws,later)
        self.assertEqual(active(s)["proposed"],RUNNER)
        self.assertEqual(active(s)["created"],later.isoformat())
        self.assertEqual(active(s)["approved_at"],NOW.isoformat())
        self.assertEqual(active(s)["queued_at"],NOW.isoformat())
        ws.ec2.start_instances.assert_not_called()

    def test_individual_while_active_and_cancel_waiting(self):
        s,j=new_request(ready_state(),"update-backend","legacy-update-123456","admin",API,NOW)
        s=approve(s,j["id"],j["plan_digest"],"admin",False,NOW)
        s,waiting=enqueue(s,[RUNNER])
        s,more=enqueue(s,[CONTROLLER],"another-batch-123456")
        self.assertEqual(active(s)["id"],j["id"])
        self.assertEqual([x["proposed"] for x in s["update_queue"]],[RUNNER,CONTROLLER])
        s=cancel(s,waiting[0]["id"])
        self.assertEqual(active(s)["id"],j["id"])
        self.assertEqual(s["update_queue"][0]["id"],more[0]["id"])
        self.assertEqual(s["jobs"][0]["status"],"cancelled")

    def test_duplicate_component_and_nonsoftware_blocked(self):
        s,_=enqueue(ready_state(),[API])
        with self.assertRaisesRegex(ValueError,"already pending"):
            enqueue(s,[{**API,"version":"2.0.12","digest":"f"*64}],"different-batch-123456")
        with self.assertRaises(ValueError):
            new_request(s,"install","normal-job-12345678","admin",None,NOW)
        with self.assertRaises(ValueError):
            enqueue(ready_state(),[API,{**API,"digest":"f"*64}])
        s,j=new_request(ready_state(),"install","normal-job-12345678","admin",None,NOW)
        with self.assertRaisesRegex(ValueError,"non-software"):
            enqueue(s,[API])
        with self.assertRaisesRegex(ValueError,"separate reviewed plan"):
            enqueue(ready_state(),[{"digest":"e"*64,"version":"2.0.11","infrastructure":{}}])
        with self.assertRaisesRegex(ValueError,"running workspace"):
            enqueue(ready_state(),[TOOL])

    def test_expiry_config_change_and_emergency(self):
        s,_=enqueue(ready_state(),[API])
        stopped={**s,"stop_requested":{"by":"admin","at":NOW.isoformat()}}
        self.assertEqual(promote_update(stopped,NOW),stopped)
        for bad,when in (({**s,"config_revision":1},NOW),(s,NOW+timedelta(hours=25))):
            result=promote_update(bad,when)
            self.assertIsNone(active(result))
            self.assertEqual(result["jobs"][0]["status"],"failed")
        tampered=copy.deepcopy(s);tampered["update_queue"][0]["proposed"]["digest"]="f"*64
        self.assertEqual(promote_update(tampered,NOW)["jobs"][0]["status"],"failed")

    def test_installed_releases_are_not_requeued(self):
        s=ready_state();s["controller_release"]=CONTROLLER["digest"]
        s,jobs=enqueue(s,[CONTROLLER,API])
        self.assertEqual([j["proposed"] for j in jobs],[API])
        self.assertEqual(len(s["update_queue"]),1)

    def test_rollback_to_nonqueue_runner_disables_new_queue(self):
        s=ready_state();s["backend_versions"]["runner"]="2"
        self.assertFalse(update_queue_supported(s))
        with self.assertRaisesRegex(ValueError,"queue-capable"):
            enqueue(s,[API])


class QueueApiTests(unittest.TestCase):
    def call(self, ev, store, releases):
        return route(ev,store,state(),"test",NOW,"eu-west-2",releases=releases)
    def test_batch_authorized_and_replay_safe(self):
        store=Memory(ready_state());releases=Mock()
        releases.listed_many.return_value=[API,RUNNER]
        body={"id":ID,"digests":[API["digest"],RUNNER["digest"]],"confirm":True}
        response=self.call(event("/api/catalog-release",body),store,releases)
        self.assertEqual(response["statusCode"],202,response)
        ids=[j["id"] for j in json.loads(response["body"])["jobs"]]
        self.assertEqual(len(store.s["update_queue"]),2)
        self.assertEqual(self.call(event("/api/catalog-release",body),store,releases)["statusCode"],202)
        releases.listed_many.assert_called_once_with(body["digests"])
        self.assertEqual([j["id"] for j in store.s["update_queue"]],ids)
        # Replays cannot mutate batch contents; cancellation targets just its job.
        self.assertEqual(self.call(event("/api/catalog-release",{**body,"digests":[RUNNER["digest"]]}),store,releases)["statusCode"],400)
        ev=event("/api/cancel",{"id":ids[1]})
        self.assertEqual(self.call(ev,store,releases)["statusCode"],202)
        self.assertEqual(len(store.s["update_queue"]),1)

    def test_old_worker_bad_confirmation_stale_login_and_tampered_release(self):
        body={"id":ID,"digests":[API["digest"]],"confirm":True}
        releases=Mock();store=Memory(state())
        self.assertEqual(self.call(event("/api/catalog-release",body),store,releases)["statusCode"],400)
        store=Memory(ready_state())
        self.assertEqual(self.call(event("/api/catalog-release",{**body,"confirm":False}),store,releases)["statusCode"],400)
        self.assertEqual(self.call(event("/api/catalog-release",body,age=901),store,releases)["statusCode"],403)
        releases.listed_many.assert_not_called()
        releases.listed_many.side_effect=ValueError("Release content changed")
        self.assertEqual(self.call(event("/api/catalog-release",body),store,releases)["statusCode"],400)
        self.assertNotIn("update_queue",store.s)
        status=json.loads(self.call(event("/api/status"),store,releases)["body"])
        self.assertTrue(status["update_queue_supported"])

    def test_verified_catalogue_snapshot_cached_once(self):
        packages=[{"schema":2,"component":x,"version":"2.0.11","api_version":1,"code":"UEsDBHRlc3Q="} for x in ("api","runner")]
        entries=[];bundles={}
        for pkg in packages:
            d,_=validate_release(pkg);entries.append({"digest":d,"component":pkg["component"],"version":pkg["version"],"summary":"Release"});bundles[d+".json"]=pkg
        bundles["catalog.json"]={"schema":5,"version":"2.0.11","api_version":1,"entries":entries}
        source=Mock();source.latest.return_value=("2.0.11",{})
        source.bundle.side_effect=lambda assets,name:bundles[name]
        client=Mock()
        result=ReleaseStore(client,"test",source).listed_many([e["digest"] for e in entries])
        self.assertEqual([r["component"] for r in result],["api","runner"])
        source.latest.assert_called_once()
        self.assertEqual(client.put_object.call_count,2)


if __name__=="__main__":unittest.main()
