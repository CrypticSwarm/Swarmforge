"""The `swarmforge` command: setup, readiness, worktree repositories and tmux.

`bin/swarmforge` -- linked onto `PATH` by `install.sh` -- runs this package,
and `python3 -m swarmforge.cli` is the same entry point. Two subcommands build
the same layout, one from a remote and one empty, and a third opens it:

    swarmforge clone URL [PATH] [--branch NAME] [--org NAME]
    swarmforge init PATH [--branch NAME]
    swarmforge tmux open [PATH] [--name NAME] [--detach]
    swarmforge tmux open --org NAME [REPO...] [--detach]
    swarmforge worktree new NAME [--harness NAME] [--from REF] [--detach]
    swarmforge worktree close NAME [--force]
    swarmforge doctor [--project PATH] [--harness NAME] [--json]
    swarmforge setup [--project PATH] [--harness NAME]
    swarmforge launch HARNESS [--org NAME] [--no-prompt] [--plan]
                      [-m TEXT | --message-file FILE | --message-copy PATH]
                      [-- MAKE_ARGS...]
    swarmforge org add --name NAME [--path ORG_ROOT] [--data-dir HARNESS[=DIR]]...
                       [--repo [NAME=]PATH]...
    swarmforge org repo add --org ORG [PATH] [--name NAME]
    swarmforge org repo remove [--org ORG] [NAME]
    swarmforge org list
    swarmforge org show NAME
    swarmforge org which [PATH]
    swarmforge project new NAME --org ORG [--path DIR] REPO...
    swarmforge project member add [--project NAME --org ORG] REPO
    swarmforge project member remove [--project NAME --org ORG] REPO
    swarmforge completion {bash,zsh}
    swarmforge --version

`clone` and `init` produce a bare repository in `PATH/.git` with the default
branch checked out as the linked worktree `PATH/<branch>` and an empty
repository `PATH/plan` beside it, and print that worktree path.

One module per concern:

    main    argument parsing, the COMMANDS registry, and exit codes
    args    argument types and option groups the subcommands share
    clone   the `clone` subcommand
    init    the `init` subcommand
    doctor  read-only host readiness checks
    setup   interactive setup actions
    launch  the `launch` subcommand
    org     the `org` subcommand: creating, inspecting and editing org files
    project  the `project` subcommand: laying out an org's repos to work on together
    tmux    the `tmux` subcommand and its actions
    worktree  the `worktree` subcommand: worktrees in their own windows, added and removed
    completion  the `completion` subcommand's shell script, and the candidates it asks for

A subcommand module exposes `configure(parser)` and `run(options)`; the layout
work itself lives in `swarmforge.worktrees` and the tmux work in
`swarmforge.tmux`, which these call.

The package's public names are re-exported below, so a caller imports
`swarmforge.cli` without knowing which module a name sits in. Each re-export is
a fresh binding rather than an alias, so anything that redirects a name -- a
test replacing a function with a fake -- has to redirect it on the module that
owns it, not on this one.
"""

from .args import nonempty
from .main import COMMANDS, build_parser, main

__all__ = [
    "nonempty",
    "COMMANDS",
    "build_parser",
    "main",
]
