"""Verified reuse keeps unchanged components installable without re-deploying them."""
import base64
import gzip
import hashlib
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from clouddev.releases import validate_release, from_env
from test_updates_and_files import module, ROOT


class IncrementalReleaseTests(unittest.TestCase):
    def setUp(self):
        import sys
        sys.path.insert(0,str(ROOT/"tools"))
        self.publisher=module("incremental_publisher","tools/publish-release.py")
        self.manifest=lambda v:{"version":v,"releases":[{"component":c,"summary":c}
            for c in ("controller","api","runner")]}
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.old=self.read_release("2.0.17","old")
        self.previous=self.old[1]

    def read_release(self,version,dirname,previous=None):
        out=self.root/dirname
        entries=self.publisher.build_release(self.manifest(version),out,previous=previous)
        packages={entry["component"]:json.loads((out/(entry["digest"]+".json")).read_bytes()) for entry in entries}
        for entry in entries:
            self.assertEqual(validate_release(packages[entry["component"]])[0],entry["digest"])
        return entries,packages,out

    def test_no_changes_reuse_every_digest_and_version(self):
        entries,packages,out=self.read_release("2.0.18","same",self.previous)
        self.assertEqual(packages,self.previous)
        self.assertEqual([e["digest"] for e in entries],[e["digest"] for e in self.old[0]])
        self.assertEqual({e["version"] for e in entries},{"2.0.17"})
        catalogue=json.loads((out/"catalog.json").read_bytes())
        self.assertEqual(catalogue["version"],"2.0.18")
        self.assertEqual(len(catalogue["entries"]),3)
        self.assert_installer_versions(out,{"Static":"2.0.17","Api":"2.0.17","Runner":"2.0.17"})

    def assert_installer_versions(self,out,versions):
        resources=json.loads((out/"clouddev2-bootstrap.json").read_text())["Resources"]
        for name,version in versions.items():
            source=resources[name+"Function"]["Properties"]["Code"]["ZipFile"]
            packed=re.search(r"_extras=json.loads\(gzip.decompress\(base64.b64decode\('([^']+)'\)\)\)",source)[1]
            extras=json.loads(gzip.decompress(base64.b64decode(packed)))
            self.assertEqual(extras["BUILD_RELEASE"],version)

    def test_controller_only_change_preserves_other_assets(self):
        original=self.publisher.component_payload
        def changed(item,version):
            payload=original(item,version)
            if item["component"]=="controller":
                payload["assets"]["/style.css"]+="\n/* new style */"
            return payload
        with patch.object(self.publisher,"component_payload",side_effect=changed):
            entries,packages,out=self.read_release("2.0.18","ui",self.previous)
        self.assertEqual(packages["api"],self.previous["api"])
        self.assertEqual(packages["runner"],self.previous["runner"])
        self.assertEqual(packages["controller"]["version"],"2.0.18")
        self.assertNotEqual(packages["controller"],self.previous["controller"])
        # Builder's real existing assets are used in this mock; the test
        # verifies that even a mixed release has correct embedded identities.
        self.assert_installer_versions(out,{"Static":"2.0.18","Api":"2.0.17","Runner":"2.0.17"})

    def test_backend_change_rebuilds_only_affected_component(self):
        original=self.publisher.zip_component
        def changed(component,version):
            code=original(component,version)
            return code+b"changed" if component=="runner" else code
        with patch.object(self.publisher,"zip_component",side_effect=changed):
            _,packages,out=self.read_release("2.0.18","runner",self.previous)
        self.assertEqual(packages["api"],self.previous["api"])
        self.assertEqual(packages["controller"],self.previous["controller"])
        self.assertEqual(packages["runner"]["version"],"2.0.18")

    def test_previous_catalogue_verifies_each_package_and_version(self):
        _,_,out=self.old
        source=Mock()
        source.latest.return_value=("2.0.17",{})
        source.bundle.side_effect=lambda assets,name:json.loads((out/name).read_text())
        self.assertEqual(self.publisher.previous_packages(source,{"controller","api","runner"},"2.0.18"),self.previous)
        self.assertEqual(self.publisher.previous_packages(source,{"controller"},"2.0.17"),{})
        original=source.bundle.side_effect
        def tampered(assets,name):
            data=original(assets,name)
            if data["schema"]==1:data["assets"]["/"]+="tampered"
            return data
        source.bundle.side_effect=tampered
        with self.assertRaisesRegex(ValueError,"does not match"):
            self.publisher.previous_packages(source,{"controller"},"2.0.18")


class CredentialSnapshotTests(unittest.TestCase):
    def test_missing_public_token_cached_only_within_one_request(self):
        class Missing(Exception):
            response={"Error":{"Code":"ParameterNotFound"}}
        aws=Mock()
        aws.client.return_value.get_parameter.side_effect=Missing()
        env={"INSTALLATION":"abc123","RELEASE_BUCKET":"stage","RELEASE_REPO":"owner/repo","RELEASE_REPO_ID":"123"}
        reader=from_env(aws,env,github=True).source.token_reader
        self.assertIsNone(reader())
        self.assertIsNone(reader())
        aws.client.return_value.get_parameter.assert_called_once()
        self.assertIsNone(from_env(aws,env,github=True).source.token_reader())
        self.assertEqual(aws.client.return_value.get_parameter.call_count,2)


if __name__=="__main__":unittest.main()
