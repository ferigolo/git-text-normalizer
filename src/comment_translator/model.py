import argparse
import os
import subprocess
import sys
from pathlib import Path

from tree_sitter_language_pack import Error as ParserError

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


def prepare_model(install):
    from argostranslate import package

    from .translate_locally_support import translation_model

    installed = any(
        model.type == "translate" and (model.from_code, model.to_code) == ("pt", "en")
        for model in package.get_installed_packages()
    )
    if install and not installed:
        package.update_package_index()
        model = next((
            model for model in package.get_available_packages()
            if model.type == "translate" and (model.from_code, model.to_code) == ("pt", "en")
            and model.package_version == MODEL_VERSION
        ), None)
        if model is None:
            raise RuntimeError("The Portuguese-to-English model is unavailable.")
        package.install_from_path(model.download())
    translation_model("pt", "en")
    print("Verified translation model: pt -> en")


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
        "--install", action="store_true", help="Install missing parsers and the Portuguese-to-English model"
    )
    parser.add_argument(
        "--repo", type=Path, default=Path.cwd(), help="Git repository to set up"
    )
    args = parser.parse_args()
    configure_model_dir()
    try:
        repo = repository_root(args.repo)
        prepare_parsers(repo, args.install)
        prepare_model(args.install)
    except (
        OSError, ParserError, RuntimeError, ValueError, subprocess.SubprocessError
    ) as error:
        print(f"translate-comments-setup: {error}", file=sys.stderr)
        return 1
    return 0
