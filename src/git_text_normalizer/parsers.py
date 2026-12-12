import os
import sys
from functools import cache
from pathlib import Path, PurePosixPath

from tree_sitter import Parser, Range
from tree_sitter_language_pack import (
    CacheMissError,
    PackConfig,
    detect_language,
    detect_language_from_content,
    pack_with_config,
)

# These cases are ambiguous or incorrectly detected by the catalog.
LANGUAGE_OVERRIDES = {
    "CMakeLists.txt": "cmake",
    ".C": "cpp",
    ".H": "cpp",
    ".h": "cpp",
    ".jsx": "tsx",
}


def language_for(path):
    name = PurePosixPath(os.fsdecode(path))
    override = LANGUAGE_OVERRIDES.get(name.name) or LANGUAGE_OVERRIDES.get(name.suffix)
    return override or detect_language(os.fsencode(name.name).decode("utf-8", "replace"))


def language_from_shebang(source):
    if not source.startswith((b"#!", b"\xef\xbb\xbf#!")):
        return None
    shebang = source.split(b"\n", 1)[0].decode("utf-8-sig", "replace")
    return detect_language_from_content(shebang + "\n")


@cache
def parser_pack():
    cache_dir = (
        os.environ.get("GIT_TEXT_NORMALIZER_PARSER_CACHE")
        or os.environ.get("COMMENT_TRANSLATOR_PARSER_CACHE")
        or str(Path(sys.prefix) / "parsers")
    )
    return pack_with_config(PackConfig(cache_dir=cache_dir))


@cache
def parser_for(language):
    try:
        return Parser(parser_pack().language_cache_only(language))
    except CacheMissError as error:
        raise RuntimeError(
            f"The {language} parser is missing. "
            "Run make setup or git-text-normalizer-setup --install."
        ) from error


def parse_make_recipe(parser, node, source):
    shell_start = next((child for child in node.named_children if child.type == "shell_text"), None)
    if shell_start is None:
        return None

    # Start after the Make recipe modifiers and retain the file's byte offsets.
    parser.included_ranges = [
        Range(shell_start.start_point, node.end_point, shell_start.start_byte, node.end_byte)
    ]
    root = parser.parse(source).root_node
    return None if root.has_error else root
