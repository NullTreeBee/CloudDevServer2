"""Exercise the real root installation helpers under SSM's restrictive umask."""
import importlib.util
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock,patch

from clouddev.runner import Workspace,provider_error
from test_management import ROOT,ID
spec=importlib.util.spec_from_file_location("provider_task",ROOT/"cloud-init"/"provider_task.py")
task=importlib.util.module_from_spec(spec);spec.loader.exec_module(task)


class ProviderInstallPermissions(unittest.TestCase):
    def test_restrictive_ssm_umask_and_failed_install_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            old=os.umask(0o077)
            try:
                service=root/"opt"/"clouddev2-ai";service.parent.mkdir(mode=0o755);service.mkdir(mode=0o755)
                managed=root/"etc"/"opencode";managed.parent.mkdir(mode=0o755)
                # The old installer reproduced the 0700 permission problem.
                self.assertEqual(stat.S_IMODE(service.stat().st_mode),0o700)
                task.public_directory(service)
                task.public_directory(managed)
                self.assertEqual(stat.S_IMODE(service.stat().st_mode),0o755)
                self.assertEqual(stat.S_IMODE(managed.stat().st_mode),0o755)
                # Separate credential directory remains inaccessible to others.
                private=root/"credentials";private.mkdir(mode=0o750)
                os.chmod(private,0o750)
                self.assertEqual(stat.S_IMODE(private.stat().st_mode)&0o007,0)
                task.public_directory(service)
                self.assertEqual(stat.S_IMODE(service.stat().st_mode),0o755)
            finally:os.umask(old)
    def test_reject_unsafe_existing_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp)/"dir";path.mkdir();path.chmod(0o777)
            with self.assertRaisesRegex(task.ProviderFailure,"directory-permissions"):task.public_directory(path)
            path.chmod(0o700);link=Path(temp)/"link";link.symlink_to(path)
            with self.assertRaisesRegex(task.ProviderFailure,"directory-permissions"):task.public_directory(link)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode),0o700)
    def test_initialize_explicitly_repairs_both_public_dirs(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);private=root/"private";service=root/"service";managed=root/"managed"/"opencode.json"
            old=os.umask(0o077)
            try:
                with patch.multiple(task,BASE=private,SERVICE_DIR=service,MANAGED=managed,GATEWAY_SOURCE="YQ==",create=True), \
                     patch.object(task.grp,"getgrnam",return_value=Mock(gr_gid=os.getgid())), \
                     patch.object(task.os,"chown"),patch.object(task,"atomic"),patch.object(task,"prepare_usage_ledger"),patch.object(task,"command"):
                    task.initialize("eu-west-2",False)
                self.assertEqual(stat.S_IMODE(private.stat().st_mode),0o750)
                self.assertEqual(stat.S_IMODE(service.stat().st_mode),0o755)
                self.assertEqual(stat.S_IMODE(managed.parent.stat().st_mode),0o755)
            finally:os.umask(old)
    def test_diagnostics_never_echo_exception_contents(self):
        def fail():raise RuntimeError("private API key")
        with self.assertRaisesRegex(task.ProviderFailure,"gateway-start") as error:
            task.provider_phase("gateway-start",fail)
        self.assertNotIn("private API key",str(error.exception))
        ssm=Mock();workspace=Workspace(Mock(),ssm,{"INSTALLATION":"abc12345","VOLUME":"vol-test"},{})
        ssm.get_command_invocation.return_value={"Status":"Failed","StandardErrorContent":"CLOUDDEV2_PROVIDER_ERROR:gateway-health\n"}
        self.assertEqual(workspace.configure_providers("i-test",ID,{},"cmd"),("failed:gateway-health","cmd"))
        self.assertIn("private local port",provider_error("failed:gateway-health"))
        ssm.get_command_invocation.return_value={"Status":"Failed","StandardErrorContent":"CLOUDDEV2_PROVIDER_ERROR:secret\n"}
        self.assertEqual(workspace.configure_providers("i-test",ID,{},"cmd"),(False,"cmd"))
