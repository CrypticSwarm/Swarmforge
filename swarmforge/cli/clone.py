"""Clone a remote into a bare repo with the default branch as a worktree.

`swarmforge clone URL [PATH] [--branch NAME] [--org NAME]` creates `PATH/`,
fetches the remote into `PATH/.git`, checks the branch out as the linked
worktree `PATH/<branch>`, and creates the empty repository `PATH/plan`. The
worktree path is printed on success; a `plan` the worktree occupies is
skipped with a note on stderr.

`--org NAME` then lists the new repository in org NAME, named for `PATH`'s
basename. Everything that could refuse that listing is checked before
cloning, so a refusal leaves nothing on disk.
"""

import os

from swarmforge import orgs, worktrees

from .args import DIRECTORIES, nonempty, note, org_names


def configure(parser):
    parser.add_argument("url", metavar="URL", type=nonempty,
                        help="repository to clone")
    parser.add_argument(
        "path", metavar="PATH", nargs="?", type=nonempty,
        help="directory to create; defaults to the name git would pick "
             "for URL").completer = DIRECTORIES
    parser.add_argument(
        "--branch", metavar="NAME", type=nonempty,
        help="branch to check out, instead of the remote's default")
    parser.add_argument(
        "--org", metavar="NAME", type=nonempty,
        help="org to list the new repository in, named for PATH").completer = org_names


def run(options):
    dest = options.path or worktrees.guess_clone_dir(options.url)
    # git reports resolved paths, so that is the root the org will store.
    root = os.path.realpath(dest)
    name = os.path.basename(root)
    if options.org:
        orgs.check_add_repo(os.environ, options.org, name, root,
                            "; choose another PATH")
    worktree = worktrees.clone(options.url, dest, branch=options.branch,
                               warn=note)
    if options.org:
        try:
            orgs.add_repo(os.environ, options.org, root, name=name)
        except orgs.OrgError as exc:
            raise orgs.OrgError("%s was cloned but not listed in org %s: %s"
                                % (root, options.org, exc)) from None
    print(worktree)
    return 0
