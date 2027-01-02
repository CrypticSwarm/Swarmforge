"""The single seam every docker invocation goes through.

Every docker invocation goes through `DockerCLI` so the orchestration logic can
be unit-tested against a fake. The methods are thin wrappers; the launch
sequencing and policy live in `run_with_tongs`. `_run` defaults to
subprocess.run and is the single injection point for tests.
"""

import json
import subprocess

from swarmforge import tongs

from .errors import TerminationSignal


class DockerError(Exception):
    """A docker command the launch depends on failed; the launch must stop."""


# Labels read back to decide whether a running `shared` container is stale.
_INSPECT_STATE_FORMAT = (
    '{{.State.Running}}|{{index .Config.Labels "%s"}}' % tongs.LABEL_CONFIG_HASH
)
_INSPECT_HEALTH_FORMAT = "{{if .State.Health}}{{.State.Health.Status}}{{end}}"
_LAUNCH_LABEL_FORMAT = '{{.Label "%s"}}' % tongs.LABEL_SESSION_LAUNCH
_MOUNTS_FORMAT = "[{{json .Name}}{{range .Mounts}},{{json .Source}}{{end}}]"

# Exits with the connect error as its message, so a failed probe says why.
_TCP_PROBE_SCRIPT = (
    "import socket,sys\n"
    "s=socket.socket()\n"
    "s.settimeout(2)\n"
    "try:\n"
    "    s.connect((sys.argv[1], int(sys.argv[2])))\n"
    "except OSError as exc:\n"
    "    sys.exit('connect to %s:%s failed: %s' % (sys.argv[1], sys.argv[2], exc))\n"
)

# Teardown waits on this; under a TTY the forwarded signal just ends the client.
_FOREGROUND_STOP_GRACE_S = 3

# Bounds each `_answered` query, which a hung daemon would otherwise hold forever.
_QUERY_TIMEOUT_S = 10


class DockerCLI:
    def __init__(self, run=None):
        self._run = run or subprocess.run

    def _quiet(self, argv):
        """Run a command whose output we don't need; return its exit code."""
        return self._run(
            argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        ).returncode

    def _checked(self, argv):
        """Run a command the launch depends on; raise DockerError on failure."""
        try:
            completed = self._run(argv, stdout=subprocess.DEVNULL)
        except OSError as exc:
            raise DockerError("could not run %r: %s" % (argv[:3], exc))
        if completed.returncode != 0:
            raise DockerError(
                "docker command failed (exit %d): %s"
                % (completed.returncode, " ".join(argv[:4]))
            )

    def rm_force(self, container):
        self._quiet(["docker", "rm", "-f", container])

    def run_detached(self, argv):
        self._checked(argv)

    def create(self, argv):
        self._checked(argv)

    def inspect_state(self, container):
        """`{"running": bool, "label": str|None}` for a container, or None if absent."""
        completed = self._run(
            ["docker", "inspect", "--format", _INSPECT_STATE_FORMAT, container],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if completed.returncode != 0:
            return None
        running, _, label = _decode(completed.stdout).strip().partition("|")
        return {"running": running == "true", "label": label or None}

    def health_status(self, container):
        return self._inspect_field(container, _INSPECT_HEALTH_FORMAT)

    def container_status(self, container):
        """`created`, `running`, `exited`, ... for a container, or None if absent."""
        return self._inspect_field(container, "{{.State.Status}}")

    def container_exists(self, container):
        """Whether docker has a container named `container`, in any state.

        Only docker's "No such container" is False. A docker that cannot be
        run, fails otherwise, or does not answer in `_QUERY_TIMEOUT_S` is a
        DockerError, so a caller never takes an unanswered question for absence.
        """
        argv = ["docker", "container", "inspect", "--format", "{{.Id}}", container]
        completed = self._answered(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if completed.returncode == 0:
            return True
        stderr = _decode(completed.stderr).strip()
        if "no such container" in stderr.lower():
            return False
        raise DockerError("docker container inspect %s failed (exit %d): %s"
                          % (container, completed.returncode, stderr))

    def mount_sources(self):
        """`{name: [mount source, ...]}` for every container docker has, in any state.

        Each answer is `_listed`'s, so a docker that cannot say, or a
        container gone between the listing and the inspect, is a DockerError,
        as is an answer that does not parse.
        """
        ids = self._listed(["docker", "ps", "-a", "-q", "--no-trunc"])
        if not ids:
            return {}
        # One JSON array per line: the name, then each source, escaped as JSON.
        lines = self._listed(["docker", "container", "inspect", "--format",
                              _MOUNTS_FORMAT, *ids])
        try:
            return {row[0].lstrip("/"): row[1:] for row in map(json.loads, lines)}
        except (ValueError, IndexError, AttributeError, TypeError) as exc:
            raise DockerError("docker container inspect gave no mounts: %s" % exc) from None

    def session_tongs(self, handle):
        """`[(container, launch)]` for each session tong labelled with `handle`, in any state."""
        return self._by_launch([
            "docker", "ps", "-a", "--filter", "label=%s" % tongs.LABEL_TONG_NAME,
            *_handle_filter(handle), "--format", "{{.Names}}|" + _LAUNCH_LABEL_FORMAT])

    def session_networks(self, handle):
        """`[(network, launch)]` for each session network labelled with `handle`."""
        return self._by_launch([
            "docker", "network", "ls", *_handle_filter(handle),
            "--format", "{{.Name}}|" + _LAUNCH_LABEL_FORMAT])

    def network_containers(self, network):
        """Names of the containers attached to `network`."""
        return self._listed([
            "docker", "network", "inspect", "--format",
            "{{range .Containers}}{{println .Name}}{{end}}", network])

    def _by_launch(self, argv):
        return [tuple(line.partition("|")[::2]) for line in self._listed(argv)]

    def _listed(self, argv):
        """The non-blank lines `argv` prints; a failure is a DockerError."""
        completed = self._answered(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        if completed.returncode != 0:
            raise DockerError("docker command failed (exit %d): %s"
                              % (completed.returncode, " ".join(argv[:3])))
        return [line for line in _decode(completed.stdout).splitlines() if line.strip()]

    def _answered(self, argv, **kwargs):
        """`argv` run within `_QUERY_TIMEOUT_S`; a docker that cannot run or answer is a DockerError."""
        try:
            return self._run(argv, timeout=_QUERY_TIMEOUT_S, **kwargs)
        except OSError as exc:
            raise DockerError("could not run docker: %s" % (exc.strerror or exc))
        except subprocess.TimeoutExpired:
            raise DockerError("docker did not answer within %d seconds"
                              % _QUERY_TIMEOUT_S)

    def _inspect_field(self, container, fmt):
        completed = self._run(
            ["docker", "inspect", "--format", fmt, container],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if completed.returncode != 0:
            return None
        return _decode(completed.stdout).strip() or None

    def security_options(self):
        """The daemon's security option names, such as `rootless`; empty if `docker info` fails."""
        try:
            completed = self._run(
                ["docker", "info", "--format", "{{json .SecurityOptions}}"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
            options = json.loads(_decode(completed.stdout)) if completed.returncode == 0 else []
        except (OSError, ValueError):
            return frozenset()
        names = set()
        # Each option is `name=<name>[,key=value...]`.
        for option in options if isinstance(options, list) else []:
            for field in str(option).split(","):
                key, _, value = field.partition("=")
                if key == "name":
                    names.add(value)
        return frozenset(names)

    def exec_ok(self, container, command):
        return self._quiet(["docker", "exec", container] + list(command)) == 0

    def exec_stdin(self, container, command, payload, timeout=None):
        """`(exit code, stderr)` of `docker exec -i <container> <command>` fed `payload`.

        The secret-delivery transport: `payload` (bytes) goes to the exec's
        stdin, which docker carries over its API stream -- it appears nowhere in
        any argv or inspectable config. The exit code is None when the exec does
        not finish within `timeout` seconds (the client is killed;
        `SecretChannel.deliver` turns that into a delivery timeout). `stderr` is
        the docker CLI's own chatter ("is not running", daemon errors), kept so
        a fatal delivery failure can say which of those it was.
        """
        try:
            completed = self._run(
                ["docker", "exec", "-i", container] + list(command),
                input=payload, timeout=timeout,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            )
        except subprocess.TimeoutExpired:
            return None, ""
        return completed.returncode, _decode(completed.stderr or b"").strip()

    def image_exec_config(self, image):
        """`(entrypoint, cmd)` from an image's config, pulling it if absent.

        Used to reconstruct the process a secret-injecting tong must `exec` once
        its `/bin/sh` wrapper has loaded the secret env: overriding `--entrypoint`
        for the wrapper drops the image's own entrypoint/command, so they are read
        back here. Both are argv lists (possibly empty). A missing image is pulled
        once before retrying; a still-missing or unreadable image is a `DockerError`.
        """
        info = self._inspect_image(image)
        if info is None:
            self._checked(["docker", "pull", image])
            info = self._inspect_image(image)
        if info is None:
            raise DockerError("cannot read image config for %r" % image)
        return info

    def _inspect_image(self, image):
        fmt = "{{json .Config.Entrypoint}}\n{{json .Config.Cmd}}"
        completed = self._run(
            ["docker", "image", "inspect", "--format", fmt, image],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        if completed.returncode != 0:
            return None
        lines = _decode(completed.stdout).splitlines()
        if len(lines) < 2:
            return None
        entrypoint = json.loads(lines[0]) or []
        cmd = json.loads(lines[1]) or []
        return entrypoint, cmd

    def tcp_probe(self, network, host, port, image):
        """True if `host:port` accepts a TCP connection from within `network`.

        Runs a throwaway container on the network -- the anvil image, which has
        python3 -- since a tong's own port is only reachable over the docker
        network, not from the host.
        """
        return self._quiet(_tcp_probe_argv(network, host, port, image)) == 0

    def tcp_probe_error(self, network, host, port, image):
        """Why `tcp_probe` fails, from its stderr; None if it connects."""
        completed = self._run(
            _tcp_probe_argv(network, host, port, image),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        if completed.returncode == 0:
            return None
        stderr = _decode(completed.stderr or b"").strip()
        return stderr or "probe exited %d" % completed.returncode

    def network_aliases(self, container):
        """`{network: [alias, ...]}` for each network a container is on, or None if absent."""
        completed = self._run(
            ["docker", "inspect", "--format", "{{json .NetworkSettings.Networks}}", container],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        if completed.returncode != 0:
            return None
        try:
            networks = json.loads(_decode(completed.stdout)) or {}
        except ValueError:
            return None
        return {
            name: list((endpoint or {}).get("Aliases") or [])
            for name, endpoint in networks.items()
        }

    def ensure_network(self, name):
        """Create docker network `name` unless it already exists.

        An existing network -- a shared network another launch made, even one
        a concurrent launch creates first -- is reused rather than failing the
        launch; any other failure raises `DockerError`.
        """
        if not self._network_exists(name):
            self.create_network(name)

    def create_network(self, name, label_flags=()):
        """Create docker network `name` with `label_flags`; False if it already exists.

        Any other failure raises `DockerError`.
        """
        try:
            # The name leads the flags so a failure's message names the network.
            self._checked(["docker", "network", "create", name, *label_flags])
        except DockerError:
            if self._network_exists(name):
                return False
            raise
        return True

    def _network_exists(self, name):
        return self._quiet(["docker", "network", "inspect", name]) == 0

    def network_connect(self, network, container, aliases=()):
        """Attach a running container to `network` under each of `aliases`.

        Used to connect a long-lived `shared` tong to a session network under the
        DNS names it answers to, so the session reaches it without the tong having
        to live on the session network permanently.
        """
        argv = ["docker", "network", "connect"]
        for alias in aliases:
            argv += ["--alias", alias]
        self._checked(argv + [network, container])

    def network_disconnect(self, network, container):
        """Detach a container from a network (best-effort, for teardown)."""
        self._quiet(["docker", "network", "disconnect", network, container])

    def network_rm(self, network):
        """Remove a network (best-effort, for teardown)."""
        self._quiet(["docker", "network", "rm", network])

    def run_foreground_multi(self, argv, extra_networks, container, on_created=None):
        """Create the anvil, join any extra networks, then start it attached.

        `docker run` attaches only one network at creation, so the anvil is
        created on its primary network, connected to each extra network, then
        started in the foreground, with the launcher waiting rather than exec'd
        away so it regains control after the anvil exits. On Ctrl-C the SIGINT
        reaches both this process and the anvil through the controlling
        terminal's process group; the anvil handles it and exits, we reap it, and
        the KeyboardInterrupt propagates. Returns the anvil's exit code.
        The container is left for the caller's teardown to remove, so a created
        container is not orphaned if `connect` or `start` fails before its `--rm`
        could fire. `on_created()`, if given, runs once `docker create` succeeds:
        a failed create may mean `container` names another session's anvil, which
        the caller must not remove.
        """
        self.create(tongs.to_create_argv(argv))
        if on_created is not None:
            on_created()
        for network in extra_networks:
            self.network_connect(network, container)
        return self.start_attached(container)

    def start_attached(self, container, on_start=None):
        """Start a created container attached to this terminal; return its exit code.

        `on_start(client_running)`, if given, runs once the attached client is
        launched and before the wait, so the container's first output is not
        missed; `client_running()` is true while that client has not exited.
        The container may not be running yet when it is called.
        """
        return self._wait_foreground(
            ["docker", "start", "--attach", "--interactive", container], on_start
        )

    def _wait_foreground(self, argv, on_start=None):
        """Run a foreground command, reaping it on any interrupt before re-raising.

        A SIGHUP/SIGTERM may have reached this process alone, so it is forwarded
        to the child, which gets `_FOREGROUND_STOP_GRACE_S` to exit before it is
        killed. The child is always reaped before the exception propagates, so
        teardown never races a live client. Anything else `on_start` raises,
        Ctrl-C included, gives the child the same grace, unsignalled, before it
        is killed: the caller is expected to have ended its stream, and a client
        left to exit restores the terminal it took.
        """
        try:
            proc = subprocess.Popen(argv)
        except OSError as exc:
            raise DockerError("cannot run %r: %s" % (argv[:2], exc))
        try:
            if on_start is not None:
                try:
                    on_start(lambda: proc.poll() is None)
                except (Exception, KeyboardInterrupt):
                    _wait_out_grace(proc)
                    raise
            try:
                return proc.wait()
            except KeyboardInterrupt:
                proc.wait()
                raise
        except TerminationSignal as exc:
            proc.send_signal(exc.signum)
            _wait_out_grace(proc)
            raise
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()


def _wait_out_grace(proc):
    try:
        proc.wait(timeout=_FOREGROUND_STOP_GRACE_S)
    except subprocess.TimeoutExpired:
        pass


def _tcp_probe_argv(network, host, port, image):
    return ["docker", "run", "--rm", "--network", network,
            "--entrypoint", "python3", image, "-c", _TCP_PROBE_SCRIPT, host, str(port)]


def _handle_filter(handle):
    return ["--filter", "label=%s=%s" % (tongs.LABEL_SESSION_HANDLE, handle)]


def _decode(output):
    if isinstance(output, bytes):
        return output.decode("utf-8", "replace")
    return output or ""
