"""The automation project is a git repository. The agent works on its own branch, so every change
it makes can be reviewed as a normal diff and thrown away with one command."""
import subprocess


class GitError(Exception):
    pass


def git(project_dir: str, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=project_dir, capture_output=True, text=True)
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {(proc.stderr or proc.stdout).strip()}")
    return proc.stdout


def changed_files(project_dir: str) -> list:
    """Files changed, added, deleted or untracked compared to the last commit."""
    files = []
    for line in git(project_dir, "status", "--porcelain", "--untracked-files=all").splitlines():
        path = line[3:]
        if " -> " in path:   # rename: keep both names
            files += path.split(" -> ")
        else:
            files.append(path)
    return [f.strip('"') for f in files]


def prepare_branch(project_dir: str, branch: str) -> str:
    """Check out `branch`, creating it from the current commit. The working tree must be clean,
    so the agent's changes are never mixed with yours."""
    try:
        git(project_dir, "rev-parse", "--is-inside-work-tree")
    except GitError:
        raise GitError(f"{project_dir} is not a git repository. Run `git init` and commit your project first.")
    current = git(project_dir, "rev-parse", "--abbrev-ref", "HEAD").strip()
    if current == branch:
        return branch
    if changed_files(project_dir):
        raise GitError(f"{project_dir} has uncommitted changes. Commit or stash them first, "
                       "so the agent's work stays separate from yours.")
    exists = git(project_dir, "branch", "--list", branch).strip()
    git(project_dir, "checkout", *([branch] if exists else ["-b", branch]))
    return branch
