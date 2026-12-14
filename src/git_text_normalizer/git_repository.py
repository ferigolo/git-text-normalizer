import os
import subprocess
from pathlib import Path


def git(*args, patch=None, cwd=None):
    return subprocess.run(
        ["git", *args],
        input=patch,
        cwd=cwd,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout


def git_config(repo, *args, absent_ok=False):
    result = subprocess.run(
        ["git", "config", *args], cwd=repo, capture_output=True, text=True
    )
    if not (absent_ok and result.returncode in (1, 5)):
        result.check_returncode()
    return result.stdout.splitlines()


def repository_root(repo):
    root = git("rev-parse", "--show-toplevel", cwd=repo).removesuffix(b"\n")
    return Path(os.fsdecode(root))
