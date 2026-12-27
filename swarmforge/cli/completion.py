"""Print a shell completion script for the swarmforge command.

    eval "$(swarmforge completion bash)"    # or zsh

The script completes subcommands, options, and the values an argument takes,
such as harness names and paths. On each TAB it asks this checkout's
`bin/swarmforge` for the candidates, which come from the same parser that
reads the command line, so they always match the arguments it accepts.
"""

import argparse
import contextlib
import io
import shlex

from .args import DIRECTORIES, FILES, WORDS, entry_point

HIDDEN = "__complete"
BREAKS = frozenset("=:")
REPEATABLE = (argparse._AppendAction, argparse._AppendConstAction, argparse._CountAction)
UNKNOWN_SUBCOMMAND = argparse.ArgumentParser(add_help=False)

BASH = r"""_swarmforge_complete() {
    local kind= line
    COMPREPLY=()
    while IFS= read -r line; do
        if [[ -z $kind ]]; then kind=$line; else COMPREPLY+=("$line"); fi
    done < <(%(swarmforge)s %(hidden)s "${COMP_WORDS[@]:1:COMP_CWORD}" 2>/dev/null)
    case $kind in
        files) compopt -o default 2>/dev/null ;;
        dirs) compopt -o dirnames 2>/dev/null ;;
    esac
}
complete -F _swarmforge_complete swarmforge
"""

# zsh hands `--opt=value` over as one word, so word candidates keep the `--opt=`.
ZSH = r"""_swarmforge() {
    local -a lines
    lines=("${(@f)$(%(swarmforge)s %(hidden)s "${(@)words[2,CURRENT]}" 2>/dev/null)}")
    [[ $lines[1] != words && $PREFIX == -* ]] && compset -P 1 '*='
    case $lines[1] in
        words) compadd -- "${(@)lines[2,-1]}" ;;
        files) _files ;;
        dirs) _files -/ ;;
    esac
}
if (( ! ${+functions[compdef]} )); then
    autoload -Uz compinit && compinit -i
fi
(( ${+functions[compdef]} )) && compdef _swarmforge swarmforge
"""

SCRIPTS = {"bash": BASH, "zsh": ZSH}


def configure(parser):
    parser.add_argument("shell", metavar="SHELL", choices=sorted(SCRIPTS),
                        help="shell to print the script for")


def run(options):
    command = shlex.quote(entry_point(options.checkout))
    print(SCRIPTS[options.shell] % {"swarmforge": command, "hidden": HIDDEN}, end="")
    return 0


def _values(action, prefix, parsed):
    """`(kind, words)` for `action`'s value, the words starting with `prefix`."""
    completer = getattr(action, "completer", None)
    if callable(completer):
        completer = completer(parsed)
    if completer in (FILES, DIRECTORIES):
        return completer, []
    words = (action.choices or ()) if completer is None else completer
    return WORDS, [word for word in map(str, words) if word.startswith(prefix)]


class _Walk:
    """How far the words before the one being completed got through the parsers.

    An option reads one value word, whatever its nargs. After `--` every word
    is a positional. `parsed` is the Namespace a completer is handed.
    """

    def __init__(self, parser):
        self.seen = set()
        self.pending = None
        self.dashed = False
        self.rest = False
        self.parsed = argparse.Namespace()
        self.enter(parser)

    def enter(self, parser):
        self.parser = parser
        self.positionals = [action for action in parser._actions
                            if not action.option_strings]
        self.filled = 0
        for action in parser._actions:
            if action.default is not argparse.SUPPRESS:
                setattr(self.parsed, action.dest, action.default)
        vars(self.parsed).update(parser._defaults)

    def take(self, word):
        if self.rest:
            return
        if self.pending is not None:
            setattr(self.parsed, self.pending.dest, word)
            self.pending = None
        elif self.dashed or word == "-" or not word.startswith("-"):
            self.argument(word)
        elif word == "--":
            self.dashed = True
        else:
            self.option(word)

    def split_option(self, word):
        """`word`'s option action, or None, and the value after its `=`, or None for no `=`."""
        name, sep, value = word.partition("=")
        return self.parser._option_string_actions.get(name), value if sep else None

    def option(self, word):
        action, value = self.split_option(word)
        if action is None:
            return
        self.seen.add(action)
        if action.nargs == 0:
            return
        if value is None:
            self.pending = action
        else:
            setattr(self.parsed, action.dest, value)

    def argument(self, word):
        if not self.positionals:
            return
        action = self.positionals[0]
        if isinstance(action, argparse._SubParsersAction):
            self.enter(action.choices.get(word) or UNKNOWN_SUBCOMMAND)
            return
        self.filled += 1
        limit = 1 if action.nargs in (None, argparse.OPTIONAL) else action.nargs
        if action.nargs == argparse.REMAINDER:
            self.rest = True
        elif isinstance(limit, int) and self.filled >= limit:
            self.positionals.pop(0)
            self.filled = 0
            self.rest = bool(self.positionals) and \
                self.positionals[0].nargs == argparse.REMAINDER

    def options(self, prefix):
        """The option strings starting with `prefix` that could still be given here."""
        closed = {action for group in self.parser._mutually_exclusive_groups
                  if self.seen.intersection(group._group_actions)
                  for action in group._group_actions} - self.seen
        closed |= {action for action in self.seen
                   if not isinstance(action, REPEATABLE)}
        return [string for action in self.parser._actions
                if action not in closed and action.help != argparse.SUPPRESS
                for string in action.option_strings if string.startswith(prefix)]

    def candidates(self, word):
        """`(kind, words)` completing `word` where the walk stands."""
        if self.rest:
            return FILES, []
        if self.pending is not None:
            return _values(self.pending, word, self.parsed)
        if word.startswith("-") and not self.dashed:
            action, value = self.split_option(word)
            if value is None:
                return WORDS, self.options(word)
            if action is None or action.nargs == 0:
                return WORDS, []
            kind, found = _values(action, value, self.parsed)
            return kind, [word[:len(word) - len(value)] + each for each in found]
        action = self.positionals[0] if self.positionals else None
        if self.dashed and (action is None or action.nargs == argparse.ZERO_OR_MORE) \
                and getattr(action, "completer", None) is None:
            return FILES, []
        if action is None:
            return WORDS, []
        return _values(action, word, self.parsed)


def _rejoined(words):
    """`words` with the `=` and `:` bash splits at put back.

    Also returns the length of the last word's head that bash holds settled:
    it hands `--org=ac` over as `--org`, `=`, `ac` and replaces only `ac`, so
    each candidate drops the settled `--org=`.
    """
    joined, glue = [], False
    for word in words:
        breaking = bool(word) and set(word) <= BREAKS
        if joined and (glue or breaking):
            joined[-1] += word
        else:
            joined.append(word)
        glue = breaking
    typed = "" if glue else words[-1]
    return joined, len(joined[-1]) - len(typed)


def complete(parser, words):
    """`(kind, words)` completing the last of `words`, the arguments after `swarmforge`."""
    joined, settled = _rejoined(list(words) or [""])
    walk = _Walk(parser)
    for word in joined[:-1]:
        walk.take(word)
    kind, found = walk.candidates(joined[-1])
    head = joined[-1][:settled]
    return kind, [each[settled:] for each in found if each.startswith(head)]


def respond(build_parser, words, out):
    """Write the kind, then one candidate per line, to `out`; return 0.

    Any failure writes nothing, and nothing reaches the process's stdout or
    stderr: the shell is mid-prompt.
    """
    try:
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            kind, found = complete(build_parser(), words)
    except Exception:
        return 0
    out.write("".join(line + "\n" for line in [kind, *found] if "\n" not in line))
    return 0
