import os
import sys
from functools import cache
from pathlib import Path, PurePosixPath

from tree_sitter import Parser
from tree_sitter_language_pack import (
    CacheMissError,
    PackConfig,
    pack_with_config,
)

CPP_EXTENSIONS = {
    ".c++", ".cc", ".cpp", ".cxx", ".C", ".H", ".h", ".h++", ".hh", ".hpp",
    ".hxx", ".inl", ".ipp", ".tpp", ".ixx", ".cppm", ".mpp",
}


def language_for(path):
    name = PurePosixPath(os.fsdecode(path))
    if name.name == "CMakeLists.txt" or name.suffix == ".cmake":
        return "cmake"
    if name.suffix in CPP_EXTENSIONS:
        return "cpp"
    return None


@cache
def parser_pack():
    cache_dir = os.environ.get("COMMENT_TRANSLATOR_PARSER_CACHE") or str(
        Path(sys.prefix) / "parsers"
    )
    return pack_with_config(PackConfig(cache_dir=cache_dir))


@cache
def parser_for(language):
    try:
        return Parser(parser_pack().language_cache_only(language))
    except CacheMissError as error:
        raise RuntimeError(
            f"The {language} parser is missing. "
            "Run make setup or translate-comments-setup --install."
        ) from error
