import os
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from .config import CONFIG_NAME
from .console import log

HOOK_NAME = "hook.git-text-normalizer"
LEGACY_HOOK_NAME = "hook.comment-translator"
TOOL_NAMES = {"git-text-normalizer", "comment-translator"}
TOOL_FOLDERS = (".git-text-normalizer", ".comment-translator", ".githooks")
TOOL_PROJECTS = {"git-text-normalizer-hook", "comment-translator-hook", "remote-desktop-comment-hook"}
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
LEGACY_PRE_COMMIT = r"""#!/bin/sh
set -eu

python="${COMMENT_HOOK_PYTHON:-$HOME/.local/share/remote-desktop-comment-hook/bin/python}"

if [ ! -x "$python" ]; then
    printf 'pre-commit: Python do hook indisponível em %s\n' "$python" >&2
    exit 1
fi

exec "$python" "$(dirname "$0")/scripts/translate_comments.py"
"""
PRE_COMMIT_WRAPPER = r"""#!/bin/sh
set -eu

hooks_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
tool="$hooks_dir/.venv/bin/{command}"

if [ ! -x "$tool" ]; then
    printf '%s\n' '{message}' >&2
    exit 1
fi

exec "$tool"
"""
MANAGED_HOOKS = {
    script.strip().encode()
    for script in (
        LAUNCHER,
        LAUNCHER.replace("git-text-normalizer-init", "translate-comments-init")
        .replace("git-text-normalize", "translate-comments"),
        LEGACY_PRE_COMMIT,
        PRE_COMMIT_WRAPPER.format(command="git-text-normalize", message="Run make setup to prepare the hook."),
        PRE_COMMIT_WRAPPER.format(command="translate-comments", message="Run make setup to prepare the hook."),
        PRE_COMMIT_WRAPPER.format(command="translate-comments", message="Prepare o hook com: make setup"),
    )
}


def git_config(repo, *args, absent_ok=False):
    result = subprocess.run(
        ["git", "config", *args], cwd=repo, capture_output=True, text=True
    )
    if not (absent_ok and result.returncode in (1, 5)):
        result.check_returncode()
    return result.stdout.splitlines()


def hook_enabled(repo):
    values = git_config(repo, "--bool", "--get", f"{HOOK_NAME}.enabled", absent_ok=True)
    return values != ["false"]


def managed_wrapper(path):
    return (
        not path.is_symlink()
        and path.is_file()
        and path.read_bytes().replace(b"\r\n", b"\n").strip() in MANAGED_HOOKS
    )


def active_pre_commit(repo):
    from .translate_comments import git

    path = repo / os.fsdecode(
        git("rev-parse", "--git-path", "hooks/pre-commit", cwd=repo).removesuffix(b"\n")
    )
    if not path.is_symlink() and path.resolve().is_relative_to(repo):
        return path
    return None


def local_registration(repo, section):
    commands = git_config(repo, "--local", "--get-all", f"{section}.command", absent_ok=True)
    if not commands:
        return False

    tool_commands = {
        command
        for folder in TOOL_FOLDERS
        for entry in TOOL_NAMES
        for command in (f"./{folder}/{entry}", f"{folder}/{entry}", str(repo / folder / entry))
    }
    if set(commands) <= tool_commands:
        return True
    log(f"Preserving Git hook configuration with a custom command: {section}", "warning")
    return False


def enable_hook(repo, *, include_legacy=False):
    if not hook_enabled(repo):
        git_config(repo, "--local", "--replace-all", f"{HOOK_NAME}.enabled", "true")
    if include_legacy and local_registration(repo, LEGACY_HOOK_NAME):
        git_config(repo, "--local", "--replace-all", f"{LEGACY_HOOK_NAME}.enabled", "true")

    pre_commit = active_pre_commit(repo)
    if (
        pre_commit is not None
        and managed_wrapper(pre_commit)
        and (include_legacy or b"bin/git-text-normalize" in pre_commit.read_bytes())
        and not os.access(pre_commit, os.X_OK)
    ):
        pre_commit.chmod(pre_commit.stat().st_mode | stat.S_IXUSR)


def disable_hook(repo):
    values = git_config(repo, "--get-all", f"{HOOK_NAME}.command", absent_ok=True)
    if not values or local_registration(repo, HOOK_NAME):
        git_config(repo, "--local", "--replace-all", f"{HOOK_NAME}.enabled", "false")

    if local_registration(repo, LEGACY_HOOK_NAME):
        git_config(repo, "--local", "--replace-all", f"{LEGACY_HOOK_NAME}.enabled", "false")

    pre_commit = active_pre_commit(repo)
    if pre_commit is not None and managed_wrapper(pre_commit):
        pre_commit.chmod(pre_commit.stat().st_mode & ~0o111)
    log(f"Git Text Normalizer disabled in {repo}.", "success")


def clean_environment(repo, directory):
    manifest = directory / "pyproject.toml"
    lock = directory / "uv.lock"
    config = {}
    if manifest.is_file() and not manifest.is_symlink():
        with manifest.open("rb") as stream:
            config = tomllib.load(stream)

    project = config.get("project", {})
    dependencies = {
        canonicalize_name(Requirement(requirement).name)
        for requirement in project.get("dependencies", [])
    }
    tool_dependencies = dependencies & TOOL_NAMES
    launcher_paths = [directory / tool for tool in sorted(TOOL_NAMES)]
    owned_launcher = any(managed_wrapper(path) for path in launcher_paths)
    dedicated = (
        (
            bool(tool_dependencies)
            and dependencies == tool_dependencies
            and project.get("name") in TOOL_PROJECTS
            and not project.get("optional-dependencies")
            and not config.get("dependency-groups")
        )
        or (not os.path.lexists(manifest) and owned_launcher and directory.name != ".githooks")
    )

    if dedicated:
        venv = directory / ".venv"
        if venv.is_symlink():
            venv.unlink()
        elif venv.is_dir():
            shutil.rmtree(venv)
        manifest.unlink(missing_ok=True)
        lock.unlink(missing_ok=True)
        ignore = directory / ".gitignore"
        if not ignore.is_symlink() and ignore.is_file() and ignore.read_bytes() == b"/.venv/\n":
            ignore.unlink()
    elif tool_dependencies:
        uv = shutil.which("uv")
        if uv is None:
            raise RuntimeError(f"Install uv to remove the dependency from {manifest}.")
        venv = directory / ".venv"
        command = [uv, "remove", "--project", str(directory), *sorted(tool_dependencies)]
        if not venv.is_dir() or venv.is_symlink():
            command.append("--no-sync")
        env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(venv)}
        subprocess.run(command, cwd=repo, env=env, check=True)

    for launcher in launcher_paths:
        if managed_wrapper(launcher):
            launcher.unlink()
    return dedicated or bool(tool_dependencies) or owned_launcher


def remove_legacy_scripts(repo):
    files = {
        "translate_comments.py": (b"def staged_files(", b"def translate_comment("),
        "translate_locally.py": (b"DetectorFactory", b"argostranslate"),
    }
    scripts = repo / ".githooks/scripts"
    if scripts.is_symlink() or not scripts.resolve().is_relative_to(repo):
        return False
    removed = False
    for filename, markers in files.items():
        path = scripts / filename
        if path.is_file() and not path.is_symlink():
            contents = path.read_bytes()
            if all(marker in contents for marker in markers):
                path.unlink()
                removed = True
    if removed and not any(scripts.iterdir()):
        scripts.rmdir()
    return removed


def uninstall_hook(repo, keep_config):
    # Unregister first so a partial cleanup never leaves Git calling a removed launcher.
    for section in (HOOK_NAME, LEGACY_HOOK_NAME):
        commands = git_config(repo, "--local", "--get-all", f"{section}.command", absent_ok=True)
        if local_registration(repo, section):
            for key in ("command", "event", "enabled"):
                git_config(repo, "--local", "--unset-all", f"{section}.{key}", absent_ok=True)
        elif not commands:
            git_config(repo, "--local", "--unset-all", f"{section}.enabled", absent_ok=True)

    pre_commit = active_pre_commit(repo)
    paths = {repo / folder / "pre-commit" for folder in TOOL_FOLDERS}
    if pre_commit is not None:
        paths.add(pre_commit)
    legacy_hooks = repo / ".githooks"
    cleaned_directories = set()
    for path in sorted(paths):
        if path.parent.resolve().is_relative_to(repo) and managed_wrapper(path):
            path.unlink()
            cleaned_directories.add(path.parent)
        elif path == pre_commit and path.is_file() and not path.is_symlink() and any(
            name in path.read_bytes() for name in (b"git-text-normaliz", b"comment-translator")
        ):
            log(f"Preserving the custom Git hook at {path}. Remove its normalizer call separately.", "warning")

    if remove_legacy_scripts(repo):
        cleaned_directories.add(legacy_hooks)
    removed_folders = set()
    for folder in TOOL_FOLDERS:
        directory = repo / folder
        if directory.is_dir() and not directory.is_symlink():
            cleaned = clean_environment(repo, directory)
            if (cleaned or directory in cleaned_directories) and not any(directory.iterdir()):
                directory.rmdir()
                removed_folders.add(folder)

    ignore = repo / ".gitignore"
    if ".githooks" in removed_folders and not ignore.is_symlink() and ignore.is_file():
        original = ignore.read_bytes()
        lines = original.splitlines(keepends=True)
        updated = b"".join(line for line in lines if line.rstrip(b"\r\n") != b"/.githooks/.venv/")
        if updated != original:
            ignore.write_bytes(updated)

    hooks_dir = git_config(repo, "--local", "--get-all", "core.hooksPath", absent_ok=True)
    for folder in removed_folders:
        if hooks_dir in ([folder], [f"./{folder}"], [str(repo / folder)]):
            git_config(repo, "--local", "--unset", "core.hooksPath")

    if not keep_config:
        for name in (CONFIG_NAME, ".comment-translator.toml"):
            (repo / name).unlink(missing_ok=True)
    log(f"Git Text Normalizer uninstalled from {repo}.", "success")
