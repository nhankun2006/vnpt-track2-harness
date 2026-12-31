import os
import shlex
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import live


class DockerAccessTests(unittest.TestCase):
    def setUp(self):
        self.ok = subprocess.CompletedProcess([], 0, "29.0", "")
        self.denied = subprocess.CompletedProcess([], 1, "", "permission denied on unix:///var/run/docker.sock")
        self.probe = self.enterContext(patch.object(live, "probe"))
        self.enterContext(patch.object(live.shutil, "which", return_value="/usr/bin/tool"))
        self.enterContext(patch.object(live.grp, "getgrnam", return_value=SimpleNamespace(gr_gid=42)))
        self.enterContext(patch.object(os, "getgroups", return_value=[1]))
        self.enterContext(patch.object(os, "getegid", return_value=1))
        self.groups = self.enterContext(patch.object(os, "getgrouplist", return_value=[1, 42]))

    def test_direct(self):
        self.probe.return_value = self.ok
        self.assertFalse(live.docker_access())
        self.probe.assert_called_once_with(live.PROBE)

    def test_stale_groups(self):
        self.probe.side_effect = [self.denied, self.ok]
        self.assertTrue(live.docker_access())
        self.assertEqual(self.probe.call_args.args[0], live.group_command(live.PROBE))

    def test_no_docker_membership(self):
        self.groups.return_value = [1]
        self.probe.return_value = self.denied
        with self.assertRaisesRegex(SystemExit, "permission denied"):
            live.docker_access()
        self.assertEqual(self.probe.call_count, 1)

    def test_daemon_unavailable(self):
        self.probe.return_value = subprocess.CompletedProcess([], 1, "", "connection refused")
        with self.assertRaisesRegex(SystemExit, "connection refused"):
            live.docker_access()
        self.assertEqual(self.probe.call_count, 1)

    def test_quoted_arguments(self):
        args = ["track2", "run", "-i", "d4.*", "--job-name", "team's $(date)"]
        self.assertEqual(shlex.split(live.group_command(args)[-1]), ["exec", *args])


if __name__ == "__main__":
    unittest.main()
