import argparse
import os
import subprocess
import sys
from pathlib import Path

from tree_sitter_language_pack import Error as ParserError

from .config import read_config
from .parsers import language_for, language_from_shebang, parser_for, parser_pack

MODEL_VERSION = "1.9"


def configure_model_dir():
    os.environ.setdefault(
        "ARGOS_PACKAGES_DIR", str(Path(sys.prefix) / "argos-packages")
    )
    os.environ["ARGOS_MODEL_PROVIDER"] = "OPENNMT"


def repository_root(repo):
    from .translate_comments import git

    root = git("rev-parse", "--show-toplevel", cwd=repo).removesuffix(b"\n")
    return Path(os.fsdecode(root))


def prepare_models(policies, install):
    from argostranslate import package
    from packaging.version import Version

    from .translate_locally import detector_factory, translation_model

    profiles = {
        tuple(sorted({*policy.languages.auto_sources, policy.languages.target}))
        for policy in policies
        if policy.translate and policy.languages.source == "auto"
    }
    for candidates in sorted(profiles):
        if len(candidates) > 1:
            try:
                detector_factory(candidates)
            except FileNotFoundError as error:
                raise RuntimeError(
                    f"Automatic detection has no profile for {Path(error.filename).name!r}. "
                    "Set source_language explicitly or choose other auto_sources."
                ) from error

    required = set().union(*(policy.languages.model_pairs() for policy in policies if policy.translate))
    if not required:
        return
    installed = {
        (model.from_code, model.to_code)
        for model in package.get_installed_packages()
        if model.type == "translate"
    }
    missing = sorted(
        (source, target) for source, target in required
        if (source, target) not in installed
        and not {(source, "en"), ("en", target)} <= installed
    )

    if missing and install:
        package.update_package_index()
        available = {}
        for model in package.get_available_packages():
            if model.type == "translate":
                pair = (model.from_code, model.to_code)
                available.setdefault(pair, []).append(model)

        downloads = set()
        for source, target in missing:
            pair = (source, target)
            pivot = {(source, "en"), ("en", target)}
            if pair in available:
                downloads.add(pair)
            elif pivot <= installed | available.keys():
                downloads.update(pivot - installed)
            else:
                raise RuntimeError(f"The Argos catalog has no {source} to {target} route.")

        for source, target in sorted(downloads):
            models = available[source, target]
            preferred = next((
                model for model in models
                if (source, target) == ("pt", "en") and model.package_version == MODEL_VERSION
            ), None)
            model = preferred or max(models, key=lambda item: Version(item.package_version))
            print(f"Downloading translation model: {source} -> {target} ({model.package_version})", flush=True)
            package.install_from_path(model.download())

    for source, target in sorted(required):
        translation_model(source, target)
    print("Verified translation models: " + ", ".join(f"{source} -> {target}" for source, target in sorted(required)))


def project_languages(repo):
    from .translate_comments import git

    repo = repository_root(repo)
    languages = set()
    index = git("ls-files", "--stage", "-z", cwd=repo)
    for entry in index.split(b"\0")[:-1]:
        metadata, path = entry.split(b"\t", 1)
        mode, oid, stage = metadata.split()
        if stage != b"0" or mode not in (b"100644", b"100755"):
            continue

        language = language_for(path)
        if language is None:
            command = ["git", "cat-file", "blob", oid.decode("ascii")]
            with subprocess.Popen(command, cwd=repo, stdout=subprocess.PIPE) as blob:
                prefix = blob.stdout.read(512)
                if len(prefix) < 512 and blob.wait():
                    raise subprocess.CalledProcessError(blob.returncode, command)
            language = language_from_shebang(prefix)

        if language is not None:
            languages.add(language)
    if "make" in languages:
        languages.add("bash")
    return sorted(languages)


def prepare_parsers(repo, install):
    languages = project_languages(repo)
    if install and languages:
        pack = parser_pack()
        missing = [language for language in languages if not pack.has_parser(language)]
        if missing:
            print(f"Downloading parsers: {', '.join(missing)}", flush=True)
            pack.download(missing)

    for language in languages:
        parser_for(language)
    if languages:
        print(f"Verified parsers: {', '.join(languages)}")
    else:
        print("No recognized languages in tracked files.")


def cli():
    parser = argparse.ArgumentParser(description="Set up or verify the local translator.")
    parser.add_argument(
        "--install", action="store_true", help="Install missing parsers and the translation model"
    )
    parser.add_argument(
        "--repo", type=Path, default=Path.cwd(), help="Git repository to set up"
    )
    args = parser.parse_args()
    configure_model_dir()
    try:
        repo = repository_root(args.repo)
        policies = read_config(repo)
        if any(policy.active for policy in policies):
            prepare_parsers(repo, args.install)
        prepare_models(policies, args.install)
    except (
        OSError, ParserError, RuntimeError, ValueError, subprocess.SubprocessError
    ) as error:
        print(f"git-text-normalizer-setup: {error}", file=sys.stderr)
        return 1
    return 0
