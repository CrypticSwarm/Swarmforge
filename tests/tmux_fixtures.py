#!/usr/bin/env python3
"""A fake tmux server, and a case class running swarmforge.tmux against it."""

import itertools
import os
import re
import sys
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)

# Standing in for the CLI's entry-point shim keeps this file runnable on its own.
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

if HERE not in sys.path:
    sys.path.insert(0, HERE)

from swarmforge import tmux

from git_fixtures import LayoutCase, git

# Flags of the tmux commands the module runs that take a value.
VALUED_FLAGS = {"-t", "-s", "-n", "-c", "-F", "-e", "-b"}

# Valued flags that may repeat, gathered into a list.
LISTED_FLAGS = {"-e"}

# Flags new-session and new-window expand as a format; checked in every command.
FORMAT_FLAGS = {"-s", "-c"}

# A `#` that is not part of a `##` escape.
_LONE_HASH = re.compile(r"(?<!#)#(?!#)")

_FIELD = re.compile(r"#\{([^}]*)\}")


class FakeServer:
    """A tmux server of sessions holding windows, each with its own options, and paste buffers.

    It answers only the commands `swarmforge.tmux` is meant to run, which
    target sessions and windows by id, refuses a format value tmux would
    expand, and records every call. `buffers` holds each buffer's bytes.
    """

    def __init__(self):
        self.records = []
        self.calls = []
        self.buffers = {}
        self.ids = itertools.count()

    def __call__(self, *args, capture=False, quiet=False, text=True):
        self.calls.append(args)
        if args[0].endswith("-buffer"):
            options, argv = self.split_argv(args[1:])
            flags, words = self.parse(options)
            return self.buffer(args[0], flags, words + (argv or []), text)
        utf8 = args[0] == "-u"
        options, argv = self.split_argv(args[utf8 + 1:])
        command_name, (flags, words) = args[utf8], self.parse(options)
        if command_name.startswith("list-"):
            assert utf8, "%s must not let tmux mangle non-ASCII" % command_name
        if command_name == "list-sessions":
            # With no server, tmux says so on stderr.
            assert quiet, "list-sessions must be quiet"
            if not self.records:
                raise tmux.TmuxError("no server running", 1)
            return self.render(flags["-F"], self.records)
        if command_name == "list-windows":
            return self.render(flags["-F"], self.find(flags["-t"])["windows"])
        if command_name == "new-session":
            name = self.stored_name(flags["-s"])
            if name in self.sessions:
                raise tmux.TmuxError("duplicate session", 1)
            record = self.add_session(name, [(flags["-n"], flags["-c"])])
            return self.render(flags["-F"], [
                dict(record["windows"][0], session_id=record["session_id"],
                     session_name=name)])
        if command_name == "new-window":
            session_id, window_index = flags["-t"].split(":")
            assert window_index == "", "new-window takes the next free index"
            window = self.add_window(self.find(session_id), flags["-n"],
                                     flags["-c"])
            if argv is not None:
                assert len(argv) >= 2, "tmux runs one word through $SHELL -c"
                window["argv"] = argv
            return self.render(flags["-F"], [window])
        if command_name == "move-window":
            session_id, window_index = flags["-t"].split(":")
            assert window_index == "", "move-window takes the next free index"
            window = self.take_window(flags["-s"])
            self.find(session_id)["windows"].append(window)
            return None
        if command_name == "kill-window":
            self.take_window(flags["-t"])
            return None
        if command_name == "display-message":
            assert "-p" in flags, "display-message prints only with -p"
            template, = words
            for record in self.records:
                for window in record["windows"]:
                    if window["pane_id"] == flags["-t"]:
                        return self.render(template, [window])
            raise tmux.TmuxError("can't find pane: %s" % flags["-t"], 1)
        if command_name == "respawn-window":
            assert "-k" in flags and argv is not None and len(argv) >= 2
            window = self.find(flags["-t"], window=True)
            window.update(argv=argv, directory=flags["-c"],
                          env=flags.get("-e", []),
                          options_at_start=dict(window["options"]))
            return None
        if command_name == "rename-window":
            name, = words
            self.find(flags["-t"], window=True)["window_name"] = name
            return None
        if command_name == "set-option":
            option, value = words
            self.find(flags["-t"], window="-w" in flags)["options"][option] = value
            return None
        raise AssertionError("unexpected tmux command: %r" % (args,))

    def buffer(self, command_name, flags, words, text):
        """Set, show or delete buffer `-b`; set takes its data as str, as an argv word."""
        name = flags["-b"]
        if command_name == "set-buffer":
            data, = words
            self.buffers[name] = os.fsencode(data)
            return None
        if name not in self.buffers:
            raise tmux.TmuxError("unknown buffer: %s" % name, 1)
        if command_name == "show-buffer":
            assert not text, "a buffer is read as bytes"
            return self.buffers[name]
        if command_name == "delete-buffer":
            del self.buffers[name]
            return None
        raise AssertionError("unexpected tmux command: %r" % (command_name,))

    @staticmethod
    def split_argv(words):
        """`words` split at `--` into options and the command after it, or None."""
        if "--" not in words:
            return words, None
        split = words.index("--")
        return words[:split], list(words[split + 1:])

    @staticmethod
    def parse(words):
        flags, positional, words = {}, [], list(words)
        while words:
            word = words.pop(0)
            if not word.startswith("-"):
                positional.append(word)
            elif word not in VALUED_FLAGS:
                flags[word] = True
            else:
                value = words.pop(0)
                if word in FORMAT_FLAGS:
                    if _LONE_HASH.search(value):
                        raise AssertionError(
                            "%s %r would be expanded" % (word, value))
                    value = value.replace("##", "#")
                if word in LISTED_FLAGS:
                    flags.setdefault(word, []).append(value)
                else:
                    flags[word] = value
        return flags, positional

    @staticmethod
    def stored_name(name):
        """`name` as tmux 3.2+ stores it, here escaping only `\\` and tab."""
        return name.replace("\\", "\\\\").replace("\t", "\\t")

    @staticmethod
    def render(template, records):
        def field(record, key):
            return record[key] if key in record else record["options"].get(key, "")
        return "".join(
            _FIELD.sub(lambda match: field(record, match.group(1)), template) + "\n"
            for record in records)

    def add_session(self, name, windows, root=None):
        """A session of (name, directory[, path tag]) windows, tagged with `root`."""
        record = {"session_id": "$%d" % next(self.ids), "session_name": name,
                  "options": {}, "windows": []}
        if root:
            record["options"][tmux.ROOT_OPTION] = root
        self.records.append(record)
        for window in windows:
            self.add_window(record, *window)
        return record

    def add_window(self, record, name, directory, path=None):
        """A window of one pane, whose id has the window's number."""
        number = next(self.ids)
        window = {"window_id": "@%d" % number, "pane_id": "%%%d" % number,
                  "window_name": name, "directory": directory, "options": {}}
        if path:
            window["options"][tmux.PATH_OPTION] = path
        record["windows"].append(window)
        return window

    def take_window(self, window_id):
        """Remove the window `window_id` from its session, and an emptied session too."""
        window = self.find(window_id, window=True)
        source = next(record for record in self.records
                      if any(other is window for other in record["windows"]))
        source["windows"] = [other for other in source["windows"]
                             if other is not window]
        if not source["windows"]:
            self.records.remove(source)
        return window

    def find(self, target, window=False):
        kind = "window_id" if window else "session_id"
        children = (record["windows"] if window else [record]
                    for record in self.records)
        for candidate in itertools.chain.from_iterable(children):
            if candidate[kind] == target:
                return candidate
        raise AssertionError("no %s %r" % (kind, target))

    @property
    def sessions(self):
        """Each session's name mapped to its windows' (name, directory)."""
        return {record["session_name"]: [(window["window_name"], window["directory"])
                                         for window in record["windows"]]
                for record in self.records}

    def tags(self, session="repo"):
        """The session's root tag and each of its windows' path tag."""
        record = next(record for record in self.records
                      if record["session_name"] == session)
        return (record["options"].get(tmux.ROOT_OPTION),
                [window["options"].get(tmux.PATH_OPTION)
                 for window in record["windows"]])

    def window_list(self, session="repo"):
        return [name for name, _ in self.sessions[session]]


class SessionCase(LayoutCase):
    def setUp(self):
        super().setUp()
        self.server = FakeServer()
        fake = mock.patch.object(tmux, "tmux", self.server)
        fake.start()
        self.addCleanup(fake.stop)

    def layout(self, default="main", others=("feature/tmux-tui",), name="repo"):
        """A `swarmforge clone` with a worktree for each of `others`."""
        origin = self.origin(default=default, others=others)
        main = self.clone(origin, self.path(name))
        for branch in others:
            git(main, "worktree", "add", "-q", self.path(name, branch), branch)
        return self.path(name)
