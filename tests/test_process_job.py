"""Windows job objects (spec §4.1): the git runner's stop is in test_git_runner.py."""

import subprocess
import sys
import time
import unittest

if sys.platform == "win32":
    from rzgit.git.process_job import JobPopen

# Starts a child that sleeps, says its id, and waits for it.
PARENT = ("import subprocess, sys; c = subprocess.Popen([sys.executable, '-c', "
          "'import time; time.sleep(20)']); print(c.pid, flush=True); {}")


def running(pid: int) -> bool:
    listed = subprocess.run(["tasklist", "/fi", f"PID eq {pid}", "/nh"], capture_output=True)
    return str(pid).encode() in listed.stdout


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class JobPopenTests(unittest.TestCase):
    def start(self, code):
        proc = JobPopen([sys.executable, "-c", code], stdout=subprocess.PIPE,
                        creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)
        return proc

    def test_kill_stops_what_it_started_and_ends_a_read(self):
        proc = self.start(PARENT.format("c.wait()"))
        child = int(proc.stdout.readline())
        began = time.monotonic()
        proc.kill()
        proc.stdout.read()  # the child held it open too
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(proc.wait(5), 1)
        self.assertFalse(running(child))

    def test_what_it_leaves_running_stays_when_the_job_is_closed(self):
        """As git's maintenance does; a kill of the ended process stops nothing either."""
        proc = self.start(PARENT.format("sys.exit()"))
        child = int(proc.stdout.readline())
        self.addCleanup(subprocess.run, ["taskkill", "/f", "/pid", str(child)], capture_output=True)
        proc.wait(5)
        proc.kill()
        proc.__del__()
        self.assertTrue(running(child))
