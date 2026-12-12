import argparse
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from .config import CONFIG_NAME
from .console import log
from .model import repository_root
from .translate_comments import git

HOOK_NAME = "hook.git-text-normalizer"
LAUNCHER = r"""#!/bin/sh
set -eu
hooks_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
tool="$hooks_dir/.venv/bin/git-text-normalize"

if [ ! -x "$tool" ]; then
    printf '%s\n' 'Run git-text-normalizer-init to prepare the hook.' >&2
    exit 1
fi

exec "$tool"
"""
DEFAULT_CONFIG = """[comments]
translate = true
source_language = "auto"
target_language = "en"
auto_sources = ["pt"]
initial_case = "preserve"
punctuation = "preserve"

[strings]
translate = false
source_language = "auto"
target_language = "en"
auto_sources = ["pt"]
initial_case = "preserve"
punctuation = "preserve"
"""
PROJECT = """[project]
name = "git-text-normalizer-hook"
version = "0.1.0"
requires-python = ">=3.14,<3.15"
dependencies = ["git-text-normalizer"]

[tool.uv]
package = false
"""


def create_if_absent(path, contents):
    try:
        with path.open("x", encoding="utf-8") as file:
            file.write(contents)
    except FileExistsError:
        return False
    return True


def has_tool_dependency(project):
    with project.open("rb") as stream:
        dependencies = tomllib.load(stream).get("project", {}).get("dependencies", [])
    return any(
        re.match(r"git[-_]text[-_]normalizer(?:$|[\s\[<>=!~;@])", dependency, re.I)
        for dependency in dependencies
    )


def tool_directory(repo):
    legacy = repo / ".githooks"
    manifest = legacy / "pyproject.toml"
    if manifest.is_file() and has_tool_dependency(manifest):
        return legacy
    return repo / ".git-text-normalizer"


def hook_command(directory):
    return f"./{directory.name}/git-text-normalizer"


def project_manifest(hooks_dir, args):
    project = hooks_dir / "pyproject.toml"
    if project.exists():
        if not has_tool_dependency(project):
            raise RuntimeError(f"{project} exists and has no git-text-normalizer dependency.")
        return

    source = ""
    if args.source:
        path = args.source.resolve(strict=True)
        with (path / "pyproject.toml").open("rb") as stream:
            if tomllib.load(stream).get("project", {}).get("name") != "git-text-normalizer":
                raise RuntimeError(f"{path} is not a git-text-normalizer checkout.")
        source = "path = " + json.dumps(os.path.relpath(path, hooks_dir))
    elif args.git_url:
        source = "git = " + json.dumps(args.git_url) + ", tag = " + json.dumps(args.tag)

    manifest = PROJECT
    if source:
        manifest += "\n[tool.uv.sources]\ngit-text-normalizer = { " + source + " }\n"
    create_if_absent(project, manifest)


def git_values(repo, key):
    result = subprocess.run(
        ["git", "config", "--get-all", key], cwd=repo, capture_output=True, text=True
    )
    if result.returncode not in (0, 1):
        result.check_returncode()
    return result.stdout.splitlines()


def existing_registration(repo, command, register):
    if not register:
        return False

    hook = git("rev-parse", "--git-path", "hooks/pre-commit", cwd=repo).removesuffix(b"\n")
    pre_commit = repo / os.fsdecode(hook)
    if os.access(pre_commit, os.X_OK) and b"bin/git-text-normalize" in pre_commit.read_bytes():
        return True

    version = git("--version", cwd=repo)
    match = re.search(rb"(\d+)\.(\d+)", version)
    if match is None or tuple(map(int, match.groups())) < (2, 54):
        raise RuntimeError(
            "Automatic hook registration requires Git 2.54 or later. "
            f"Run with --no-register and add {command} to your hook."
        )

    commands = git_values(repo, f"{HOOK_NAME}.command")
    events = git_values(repo, f"{HOOK_NAME}.event")
    if (commands and set(commands) != {command}) or (events and set(events) != {"pre-commit"}):
        raise RuntimeError(f"The Git hook name {HOOK_NAME} is already in use.")
    return bool(commands and events)


def install(repo, args):
    uv = shutil.which("uv")
    if uv is None:
        raise RuntimeError("Install uv before running git-text-normalizer-init.")
    hooks = tool_directory(repo)
    if hooks.is_symlink():
        raise RuntimeError(f"{hooks} must be a directory in the repository.")
    launcher_command = hook_command(hooks)
    registered = existing_registration(repo, launcher_command, not args.no_register)

    hooks.mkdir(exist_ok=True)
    project_manifest(hooks, args)
    launcher = repo / launcher_command
    if create_if_absent(launcher, LAUNCHER):
        launcher.chmod(0o755)
    elif not os.access(launcher, os.X_OK) or launcher.read_text(encoding="utf-8") != LAUNCHER:
        raise RuntimeError(f"{launcher} exists with different contents or permissions.")
    create_if_absent(repo / CONFIG_NAME, DEFAULT_CONFIG)
    create_if_absent(hooks / ".gitignore", "/.venv/\n")

    venv = hooks / ".venv"
    environment = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
    command = [uv, "sync", "--project", str(hooks)]
    if (hooks / "uv.lock").exists():
        command.append("--locked")
    log(f"Synchronizing the tool environment in {hooks.relative_to(repo)}/.")
    subprocess.run(command, cwd=repo, env=environment, check=True)
    log("Preparing Tree-sitter grammars and translation models.")
    subprocess.run([str(venv / "bin/git-text-normalizer-setup"), "--install"], cwd=repo, check=True)

    if not args.no_register and not registered:
        git("config", "--local", "--replace-all", f"{HOOK_NAME}.command", launcher_command, cwd=repo)
        git("config", "--local", "--replace-all", f"{HOOK_NAME}.event", "pre-commit", cwd=repo)
    log(f"Git Text Normalizer is ready in {repo}.", "success")


def cli():
    parser = argparse.ArgumentParser(description="Install Git Text Normalizer in a Git repository.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="Git repository to set up")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--source", type=Path, help="Install from a local package checkout")
    source.add_argument("--git-url", help="Install from a Git repository")
    parser.add_argument("--tag", help="Release tag for --git-url")
    registration = parser.add_mutually_exclusive_group()
    registration.add_argument("--no-register", action="store_true", help="Leave Git hook registration to the project")
    registration.add_argument("--check-registration", action="store_true", help="Check that the hook is already registered")
    args = parser.parse_args()
    if bool(args.git_url) != bool(args.tag):
        parser.error("--git-url and --tag must be used together")

    try:
        repo = repository_root(args.repo)
        if args.check_registration:
            if not existing_registration(repo, hook_command(tool_directory(repo)), register=True):
                raise RuntimeError("The hook is not registered. Run git-text-normalizer-init.")
        else:
            install(repo, args)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        log(f"git-text-normalizer-init: {error}", "error")
        return 1
    return 0
