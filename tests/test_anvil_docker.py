#!/usr/bin/env python3
"""Unit tests for swarmforge.anvil.docker. Run: python3 tests/test_anvil_docker.py"""

import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the launcher's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# `anvil` is already these tests' word for the container the launcher wraps.
from swarmforge import anvil as launcher
from swarmforge import tongs


class _RecordingRun:
    """A subprocess.run stand-in that records argvs and returns canned codes.

    `codes` maps the first three argv tokens to a return code (default 0), so a
    test can make one docker subcommand "fail" while the rest succeed.
    """

    def __init__(self, codes=None):
        self.argvs = []
        self._codes = codes or {}

    def __call__(self, argv, **kwargs):
        self.argvs.append(list(argv))
        return subprocess.CompletedProcess(argv, self._codes.get(tuple(argv[:3]), 0))


class DockerCLITests(unittest.TestCase):
    """The network seam used by the session-network launch path."""

    def test_ensure_network_creates_when_absent(self):
        rec = _RecordingRun({("docker", "network", "inspect"): 1})
        launcher.DockerCLI(run=rec).ensure_network("sess-net")
        self.assertEqual(rec.argvs[0][:4], ["docker", "network", "inspect", "sess-net"])
        self.assertIn(["docker", "network", "create", "sess-net"], rec.argvs)

    def test_create_network_labels_the_network_it_creates(self):
        rec = _RecordingRun()
        created = launcher.DockerCLI(run=rec).create_network(
            "sess-net", label_flags=["--label", "k=v"])
        self.assertTrue(created)
        self.assertEqual(rec.argvs, [["docker", "network", "create", "sess-net", "--label", "k=v"]])

    def test_create_network_reports_one_that_already_exists(self):
        rec = _RecordingRun({("docker", "network", "create"): 1})
        self.assertFalse(launcher.DockerCLI(run=rec).create_network("sess-net"))

    def test_create_network_raises_when_create_fails_for_another_reason(self):
        rec = _RecordingRun(
            {("docker", "network", "inspect"): 1, ("docker", "network", "create"): 1})
        with self.assertRaises(launcher.DockerError) as caught:
            launcher.DockerCLI(run=rec).create_network("sess-net", label_flags=["--label", "k=v"])
        self.assertIn("sess-net", str(caught.exception))

    def test_ensure_network_reuses_existing(self):
        rec = _RecordingRun()  # inspect returns 0 => already present
        launcher.DockerCLI(run=rec).ensure_network("sess-net")
        self.assertNotIn(["docker", "network", "create", "sess-net"], rec.argvs)

    def test_ensure_network_raises_when_create_fails(self):
        rec = _RecordingRun(
            {("docker", "network", "inspect"): 1, ("docker", "network", "create"): 1}
        )
        with self.assertRaises(launcher.DockerError):
            launcher.DockerCLI(run=rec).ensure_network("sess-net")

    def test_ensure_network_accepts_a_network_a_concurrent_launch_created(self):
        rec = _RecordingRun({("docker", "network", "create"): 1})
        inspect_codes = [1, 0]

        def run(argv, **kwargs):
            completed = rec(argv, **kwargs)
            if argv[:3] == ["docker", "network", "inspect"]:
                completed.returncode = inspect_codes.pop(0)
            return completed

        launcher.DockerCLI(run=run).ensure_network("shared-net")
        self.assertEqual([argv[2] for argv in rec.argvs], ["inspect", "create", "inspect"])

    def test_network_connect_passes_alias(self):
        rec = _RecordingRun()
        launcher.DockerCLI(run=rec).network_connect("net", "ctr", aliases=["gh"])
        self.assertEqual(
            rec.argvs[-1], ["docker", "network", "connect", "--alias", "gh", "net", "ctr"]
        )

    def test_network_connect_passes_every_alias(self):
        rec = _RecordingRun()
        launcher.DockerCLI(run=rec).network_connect("net", "ctr", aliases=["gh", "api"])
        self.assertEqual(
            rec.argvs[-1],
            ["docker", "network", "connect", "--alias", "gh", "--alias", "api",
             "net", "ctr"],
        )

    def test_network_connect_without_alias(self):
        rec = _RecordingRun()
        launcher.DockerCLI(run=rec).network_connect("net", "ctr")
        self.assertEqual(rec.argvs[-1], ["docker", "network", "connect", "net", "ctr"])

    def test_network_connect_raises_on_failure(self):
        rec = _RecordingRun({("docker", "network", "connect"): 1})
        with self.assertRaises(launcher.DockerError):
            launcher.DockerCLI(run=rec).network_connect("net", "ctr")

    def test_network_disconnect_and_rm_are_best_effort(self):
        # Teardown must not raise even when the network or endpoint is already gone.
        rec = _RecordingRun(
            {("docker", "network", "disconnect"): 1, ("docker", "network", "rm"): 1}
        )
        cli = launcher.DockerCLI(run=rec)
        cli.network_disconnect("net", "ctr")
        cli.network_rm("net")
        self.assertIn(["docker", "network", "disconnect", "net", "ctr"], rec.argvs)
        self.assertIn(["docker", "network", "rm", "net"], rec.argvs)

    def test_termination_signal_is_forwarded_to_the_anvil_and_it_is_reaped(self):
        cli = launcher.DockerCLI(run=_RecordingRun())
        with mock.patch.object(launcher.docker.subprocess, "Popen") as popen:
            proc = popen.return_value
            proc.wait.side_effect = [launcher.TerminationSignal(signal.SIGHUP), 0, 0]
            proc.poll.return_value = 0
            with self.assertRaises(launcher.TerminationSignal):
                cli.start_attached("anvil")
        proc.send_signal.assert_called_once_with(signal.SIGHUP)
        proc.wait.assert_any_call(timeout=3)
        proc.kill.assert_not_called()

    def test_anvil_ignoring_a_forwarded_signal_is_killed_after_the_grace(self):
        cli = launcher.DockerCLI(run=_RecordingRun())
        with mock.patch.object(launcher.docker.subprocess, "Popen") as popen:
            proc = popen.return_value
            proc.wait.side_effect = [
                launcher.TerminationSignal(signal.SIGTERM),
                subprocess.TimeoutExpired(["docker"], 3),
                -9,
            ]
            proc.poll.return_value = None
            with self.assertRaises(launcher.TerminationSignal):
                cli.start_attached("anvil")
        proc.send_signal.assert_called_once_with(signal.SIGTERM)
        proc.kill.assert_called_once_with()
        self.assertEqual(proc.wait.call_count, 3)

    def test_run_foreground_multi_creates_connects_then_starts(self):
        rec = _RecordingRun()
        cli = launcher.DockerCLI(run=rec)
        argv = ["docker", "run", "-it", "--name", "anvil", "--network", "sess", "img"]
        with mock.patch.object(launcher.docker.subprocess, "Popen") as popen:
            popen.return_value.wait.return_value = 7
            rc = cli.run_foreground_multi(argv, ["base-net"], "anvil")
        self.assertEqual(rc, 7)
        self.assertEqual(rec.argvs[0][:2], ["docker", "create"])
        self.assertEqual(rec.argvs[0][rec.argvs[0].index("--network") + 1], "sess")
        self.assertIn(["docker", "network", "connect", "base-net", "anvil"], rec.argvs)
        popen.assert_called_once_with(
            ["docker", "start", "--attach", "--interactive", "anvil"]
        )

    def test_run_foreground_multi_reports_creation_only_once_create_succeeds(self):
        created = []
        argv = ["docker", "run", "-it", "--name", "anvil", "img"]
        rec = _RecordingRun(codes={("docker", "create", "-it"): 125})
        with self.assertRaises(launcher.DockerError):
            launcher.DockerCLI(run=rec).run_foreground_multi(
                argv, ["net"], "anvil", on_created=lambda: created.append(True))
        self.assertEqual(created, [])

    def test_run_foreground_multi_reports_creation_before_a_later_step_fails(self):
        argv = ["docker", "run", "-it", "--name", "anvil", "img"]
        for step in ("connect", "start"):
            with self.subTest(step=step):
                created = []
                codes = {("docker", "network", "connect"): 1} if step == "connect" else {}
                cli = launcher.DockerCLI(run=_RecordingRun(codes=codes))
                with mock.patch.object(launcher.docker.subprocess, "Popen",
                                       side_effect=OSError("no docker")), \
                        self.assertRaises(launcher.DockerError):
                    cli.run_foreground_multi(
                        argv, ["net"], "anvil", on_created=lambda: created.append(True))
                self.assertEqual(created, [True])

    def test_create_raises_when_docker_create_fails(self):
        rec = _RecordingRun(codes={("docker", "create", "-i"): 1})
        with self.assertRaises(launcher.DockerError):
            launcher.DockerCLI(run=rec).create(["docker", "create", "-i", "img"])

    def test_start_attached_runs_on_start_between_the_start_and_the_wait(self):
        cli = launcher.DockerCLI(run=_RecordingRun())
        seen = []
        with mock.patch.object(launcher.docker.subprocess, "Popen") as popen:
            proc = popen.return_value
            proc.wait.return_value = 5
            proc.poll.return_value = None
            rc = cli.start_attached("ctr", on_start=lambda client_running: seen.append(
                (popen.call_count, proc.wait.call_count, client_running())))
        self.assertEqual(rc, 5)
        self.assertEqual(seen, [(1, 0, True)])
        popen.assert_called_once_with(["docker", "start", "--attach", "--interactive", "ctr"])

    def _fail_on_start(self, error, client_exits):
        """The client of a start whose `on_start` raises `error`, after the grace."""
        cli = launcher.DockerCLI(run=_RecordingRun())
        with mock.patch.object(launcher.docker.subprocess, "Popen") as popen:
            proc = popen.return_value
            if client_exits:
                proc.wait.return_value = 0
                proc.poll.return_value = 0
            else:
                proc.wait.side_effect = [subprocess.TimeoutExpired(["docker"], 3), -9]
                proc.poll.return_value = None

            def on_start(client_running):
                raise error

            with self.assertRaises(type(error)):
                cli.start_attached("ctr", on_start=on_start)
        proc.wait.assert_any_call(timeout=3)
        proc.send_signal.assert_not_called()
        return proc

    def test_on_start_failing_lets_the_client_exit_within_the_grace(self):
        for error in (launcher.OrchestrationError("no delivery"), KeyboardInterrupt()):
            self._fail_on_start(error, client_exits=True).kill.assert_not_called()

    def test_on_start_failing_kills_a_client_outliving_the_grace(self):
        proc = self._fail_on_start(launcher.OrchestrationError("no"), client_exits=False)
        proc.kill.assert_called_once_with()

    @staticmethod
    def _image_run(entrypoint_json, cmd_json, inspect_codes=(0,)):
        """A run() that answers `docker image inspect` with canned JSON.

        `inspect_codes` is the return code for each successive inspect call (so a
        test can fail the first and succeed after a pull); other commands return 0.
        """
        state = {"calls": 0}

        def run(argv, **kwargs):
            if argv[:3] == ["docker", "image", "inspect"]:
                idx = min(state["calls"], len(inspect_codes) - 1)
                code = inspect_codes[idx]
                state["calls"] += 1
                out = ("%s\n%s" % (entrypoint_json, cmd_json)).encode()
                return subprocess.CompletedProcess(argv, code, stdout=out)
            return subprocess.CompletedProcess(argv, 0)

        return run

    def test_image_exec_config_parses_entrypoint_and_cmd(self):
        cli = launcher.DockerCLI(run=self._image_run('["node"]', '["server.js"]'))
        self.assertEqual(cli.image_exec_config("img"), (["node"], ["server.js"]))

    def test_image_exec_config_treats_null_as_empty(self):
        cli = launcher.DockerCLI(run=self._image_run("null", "null"))
        self.assertEqual(cli.image_exec_config("img"), ([], []))

    def test_image_exec_config_pulls_when_absent_then_succeeds(self):
        rec_run = self._image_run('["app"]', "null", inspect_codes=(1, 0))
        cli = launcher.DockerCLI(run=rec_run)
        self.assertEqual(cli.image_exec_config("img"), (["app"], []))

    def test_image_exec_config_raises_when_still_missing(self):
        cli = launcher.DockerCLI(run=self._image_run("null", "null",
                                                     inspect_codes=(1, 1)))
        with self.assertRaises(launcher.DockerError):
            cli.image_exec_config("img")

    @staticmethod
    def _canned_run(code, stdout=b"", stderr=b""):
        return lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, code, stdout=stdout, stderr=stderr)

    def test_tcp_probe_error_returns_the_probe_stderr(self):
        cli = launcher.DockerCLI(run=self._canned_run(
            1, stderr=b"connect to pg:5432 failed: [Errno 111] Connection refused\n"))
        self.assertEqual(
            cli.tcp_probe_error("net", "pg", 5432, "img"),
            "connect to pg:5432 failed: [Errno 111] Connection refused",
        )

    def test_tcp_probe_error_falls_back_to_the_exit_code(self):
        cli = launcher.DockerCLI(run=self._canned_run(125))
        self.assertEqual(cli.tcp_probe_error("net", "pg", 5432, "img"), "probe exited 125")

    def test_tcp_probe_error_is_none_when_it_connects(self):
        cli = launcher.DockerCLI(run=self._canned_run(0))
        self.assertIsNone(cli.tcp_probe_error("net", "pg", 5432, "img"))

    def test_tcp_probe_script_reports_why_a_connect_failed(self):
        argv = launcher.docker._tcp_probe_argv("net", "127.0.0.1", 1, "img")
        script = argv[argv.index("-c") + 1]
        probe = subprocess.run([sys.executable, "-c", script, "127.0.0.1", "1"],
                               stderr=subprocess.PIPE, text=True)
        self.assertEqual(probe.returncode, 1)
        self.assertIn("connect to 127.0.0.1:1 failed:", probe.stderr)

    def test_network_aliases_maps_each_network_to_its_aliases(self):
        networks = b'{"sess": {"Aliases": ["asana"]}, "bridge": {"Aliases": null}}\n'
        cli = launcher.DockerCLI(run=self._canned_run(0, stdout=networks))
        self.assertEqual(cli.network_aliases("c"), {"sess": ["asana"], "bridge": []})

    def test_network_aliases_is_none_for_an_absent_container(self):
        cli = launcher.DockerCLI(run=self._canned_run(1))
        self.assertIsNone(cli.network_aliases("c"))

    def test_container_exists_unless_docker_says_there_is_no_such_container(self):
        for run, exists in ((self._canned_run(0), True), (self._canned_run(
                1, stderr=b"Error: No such container: c\n"), False)):
            self.assertIs(launcher.DockerCLI(run=run).container_exists("c"), exists)

    def test_container_exists_raises_when_docker_cannot_answer(self):
        def missing(argv, **kwargs):
            raise FileNotFoundError(2, "No such file or directory")

        def hung(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

        denied = self._canned_run(1, stderr=b"permission denied while trying to connect\n")
        for run, reason in ((missing, "could not run docker"),
                            (hung, "did not answer"), (denied, "permission denied")):
            with self.subTest(reason=reason), \
                    self.assertRaisesRegex(launcher.DockerError, reason):
                launcher.DockerCLI(run=run).container_exists("c")

    def test_mount_sources_inspects_every_container_listed_in_one_call(self):
        seen = []
        answers = {"ps": b"id1\nid2\n", "container": b'["/a","/w/x"]\n["/b"]\n'}

        def run(argv, **kwargs):
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout=answers[argv[1]])

        self.assertEqual(launcher.DockerCLI(run=run).mount_sources(),
                         {"a": ["/w/x"], "b": []})
        self.assertEqual(seen[0], ["docker", "ps", "-a", "-q", "--no-trunc"])
        self.assertEqual(seen[1][:3] + seen[1][-2:],
                         ["docker", "container", "inspect", "id1", "id2"])
        self.assertEqual(launcher.DockerCLI(run=self._canned_run(0)).mount_sources(), {})

    def test_mount_sources_raises_when_docker_cannot_answer_or_parse(self):
        for stdout, code in ((b"", 1), (b"id1\n", 0)):
            with self.subTest(stdout=stdout), self.assertRaises(launcher.DockerError):
                launcher.DockerCLI(run=self._canned_run(code, stdout)).mount_sources()

    def test_session_tongs_and_networks_are_found_by_handle_with_their_launch(self):
        handle = "--filter=label=%s=sess" % tongs.LABEL_SESSION_HANDLE
        tong_only = "--filter=label=%s" % tongs.LABEL_TONG_NAME
        launch = '{{.Label "%s"}}' % tongs.LABEL_SESSION_LAUNCH
        for query, command, filters, name in (
                ("session_tongs", ["ps", "-a"], [tong_only, handle], "{{.Names}}"),
                ("session_networks", ["network", "ls"], [handle], "{{.Name}}")):
            seen = []

            def run(argv, **kwargs):
                seen.append(argv)
                return subprocess.CompletedProcess(argv, 0, stdout=b"a|0a1b\n\nb|4e5f\n")

            with self.subTest(query=query):
                found = getattr(launcher.DockerCLI(run=run), query)("sess")
                self.assertEqual(found, [("a", "0a1b"), ("b", "4e5f")])
                argv = seen[0]
                self.assertEqual(argv[1:1 + len(command)], command)
                self.assertEqual(
                    ["=".join(argv[i:i + 2]) for i, part in enumerate(argv)
                     if part == "--filter"], filters)
                self.assertEqual(argv[argv.index("--format") + 1], "%s|%s" % (name, launch))

    def test_network_containers_lists_each_attached_container(self):
        cli = launcher.DockerCLI(run=self._canned_run(0, stdout=b"ollama\nanvil\n"))
        self.assertEqual(cli.network_containers("net"), ["ollama", "anvil"])

    def test_session_queries_raise_when_docker_fails(self):
        cli = launcher.DockerCLI(run=self._canned_run(1))
        for query in (cli.session_tongs, cli.session_networks, cli.network_containers):
            with self.subTest(query=query.__name__), \
                    self.assertRaises(launcher.DockerError):
                query("x")

    def test_security_options_are_the_daemon_option_names(self):
        info = b'["name=seccomp,profile=builtin","name=rootless","name=cgroupns"]\n'
        cli = launcher.DockerCLI(run=self._canned_run(0, stdout=info))
        self.assertEqual(cli.security_options(), {"seccomp", "rootless", "cgroupns"})

    def test_security_options_are_empty_when_docker_info_fails(self):
        def missing(argv, **kwargs):
            raise FileNotFoundError(argv[0])

        for run in (self._canned_run(1, stdout=b'["name=rootless"]'), missing,
                    self._canned_run(0, stdout=b"null\n"),
                    self._canned_run(0, stdout=b"not json")):
            self.assertEqual(launcher.DockerCLI(run=run).security_options(), frozenset())

    def test_exec_stdin_feeds_payload_and_returns_exit_and_stderr(self):
        seen = {}

        def run(argv, **kwargs):
            seen["argv"] = list(argv)
            seen["input"] = kwargs.get("input")
            seen["timeout"] = kwargs.get("timeout")
            return subprocess.CompletedProcess(argv, 7, stderr=b"is not running\n")

        cli = launcher.DockerCLI(run=run)
        code, stderr = cli.exec_stdin("ctr", ["/bin/sh", "-c", "cat > f"],
                                      b"payload", timeout=12.5)
        self.assertEqual(code, 7)
        self.assertEqual(stderr, "is not running")
        self.assertEqual(seen["argv"],
                         ["docker", "exec", "-i", "ctr", "/bin/sh", "-c", "cat > f"])
        self.assertEqual(seen["input"], b"payload")
        self.assertEqual(seen["timeout"], 12.5)

    def test_exec_stdin_returns_none_on_timeout(self):
        def run(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))

        cli = launcher.DockerCLI(run=run)
        self.assertEqual(cli.exec_stdin("ctr", ["cmd"], b"x", timeout=0.1),
                         (None, ""))


# Unbuffered writes: a handler writing into a buffered file mid-write raises "reentrant call".
_ANVIL_STANDIN = r"""
import os, signal, sys, time
fifo, survived = sys.argv[1], [name for name in sys.argv[2].split(",") if name]
report = os.open(fifo, os.O_WRONLY)
def survive(signum, frame):
    os.write(report, b"%d\n" % signum)
for name in survived:
    signal.signal(getattr(signal, name), survive)
os.write(report, b"ready\n")
time.sleep(60)
"""


class ForegroundInterruptTests(unittest.TestCase):
    """`_wait_foreground` against a real child, interrupted by real signals."""

    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        self.fifo = os.path.join(tmp, "report")
        os.mkfifo(self.fifo)
        # As under the launcher's trap, only the first of each signal raises.
        for signum, interrupt in ((signal.SIGTERM, launcher.TerminationSignal),
                                  (signal.SIGINT, lambda _signum: KeyboardInterrupt())):
            previous = signal.signal(signum, self._first_only(interrupt))
            self.addCleanup(signal.signal, signum, previous)
        self.procs = []
        self.waits = queue.Queue()
        waits = self.waits

        class ObservedPopen(subprocess.Popen):
            """Announces each wait, so a driver can tell the launcher has moved on."""

            def wait(self, timeout=None):
                waits.put(timeout)
                return super().wait(timeout)

        def recording_popen(argv):
            proc = ObservedPopen(argv)
            self.procs.append(proc)
            return proc

        patcher = mock.patch.object(launcher.docker.subprocess, "Popen", recording_popen)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._kill_leftovers)

    @staticmethod
    def _first_only(interrupt):
        taken = []

        def handler(signum, frame):
            if not taken:
                taken.append(signum)
                raise interrupt(signum)

        return handler

    def _kill_leftovers(self):
        for proc in self.procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def _run(self, survived, drive, grace):
        """Run the stand-in, letting `drive(report, deliver)` interrupt it.

        `deliver(signum)` signals the launcher and returns once it has entered
        its next wait. Returns `(exception raised, stand-in's exit code, seconds taken)`.
        """
        main_thread = threading.main_thread().ident

        def deliver(signum):
            # One landing just before a blocking waitpid waits for it to return, so re-send.
            while True:
                signal.pthread_kill(main_thread, signum)
                try:
                    self.waits.get(timeout=0.5)
                    return
                except queue.Empty:
                    pass

        def driver():
            with open(self.fifo) as report:
                if report.readline() == "ready\n":
                    self.waits.get()
                    drive(report, deliver)
                report.read()  # held open until the stand-in exits, so its reports never break

        threading.Thread(target=driver, daemon=True).start()
        argv = [sys.executable, "-c", _ANVIL_STANDIN, self.fifo, survived]
        started = time.monotonic()
        with mock.patch.object(launcher.docker, "_FOREGROUND_STOP_GRACE_S", grace):
            with self.assertRaises(BaseException) as raised:
                launcher.DockerCLI()._wait_foreground(argv)
        elapsed = time.monotonic() - started
        (proc,) = self.procs
        self.assertIsNotNone(proc.returncode, "the anvil client was left unreaped")
        return raised.exception, proc.returncode, elapsed

    def test_forwarded_signal_ends_the_anvil(self):
        exc, code, elapsed = self._run(
            "", lambda report, deliver: deliver(signal.SIGTERM), grace=30)
        self.assertIsInstance(exc, launcher.TerminationSignal)
        self.assertEqual(code, -signal.SIGTERM)
        self.assertLess(elapsed, 20)

    def test_anvil_surviving_the_forwarded_signal_is_killed_after_the_grace(self):
        exc, code, _ = self._run(
            "SIGTERM", lambda report, deliver: deliver(signal.SIGTERM), grace=0.2)
        self.assertIsInstance(exc, launcher.TerminationSignal)
        self.assertEqual(code, -signal.SIGKILL)

    def test_signal_while_waiting_out_a_ctrl_c_is_forwarded(self):
        # The anvil survived the Ctrl-C (as Claude's input-clearing does), so the launcher waits.
        def drive(report, deliver):
            deliver(signal.SIGINT)
            deliver(signal.SIGTERM)

        exc, code, elapsed = self._run("", drive, grace=30)
        self.assertIsInstance(exc, launcher.TerminationSignal)
        self.assertIsInstance(exc.__context__, KeyboardInterrupt)
        self.assertEqual(code, -signal.SIGTERM)
        self.assertLess(elapsed, 20)

    def test_ctrl_c_during_the_grace_kills_the_anvil(self):
        def drive(report, deliver):
            deliver(signal.SIGTERM)
            if report.readline() == "%d\n" % signal.SIGTERM:
                deliver(signal.SIGINT)

        exc, code, elapsed = self._run("SIGTERM", drive, grace=30)
        self.assertIsInstance(exc, KeyboardInterrupt)
        self.assertEqual(code, -signal.SIGKILL)
        self.assertLess(elapsed, 20)


if __name__ == "__main__":
    unittest.main(verbosity=2)
