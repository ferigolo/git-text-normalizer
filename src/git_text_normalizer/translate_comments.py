import json
import os
import re
import subprocess
import sys
from difflib import diff_bytes, unified_diff

from tree_sitter import Parser
from tree_sitter_language_pack import Error as ParserError

from .config import read_config
from .hook_lifecycle import hook_enabled
from .model import configure_model_dir, repository_root
from .parsers import language_for, language_from_shebang, parse_make_recipe, parser_for
from .string_literals import is_string_literal, translate_string

BLOCK_DELIMITERS = {
    b"/*": b"*/",
    b"<!--": b"-->",
    b"(*": b"*)",
    b"{-": b"-}",
    b"<#": b"#>",
    b"#=": b"=#",
    b"#[": b"]#",
    b"##[": b"]##",
    b"#|": b"|#",
    b"=begin": b"=end",
    b"{#": b"#}",
    b"{": b"}",
}
BLOCK_OPENING = re.compile(
    rb"(?P<bracket>(?:--|#)\[(?P<equals>=*)\[)"
    rb"|(?P<block>/\*(?:[*!]<?)?|<!--|\(\*|\{-|<#|#=|##?\[|#\||=begin(?=\s)|\{#|\{)"
)
LINE_OPENING = re.compile(rb"/{2,}[!<]*|-{2,}[|^]?|[#!;%]+")
LINE_PARTS = re.compile(
    rb"([ \t]*(?:\*[ \t]*)?(?:(?:TODO|FIXME|NOTE|XXX):[ \t]*)?)"
    rb"(.*?)"
    rb"([ \t\r]*)"
)
DIRECTIVE = re.compile(
    rb"(?:\b(?:NOLINT\w*|IWYU|clang-format|SPDX-[\w-]+)\b"
    rb"|(?:^|\s)[@\\][a-zA-Z]\w*)"
)
COMMENT_DIRECTIVE = re.compile(
    rb"^(?:#!|#;|#(?:region|endregion)\b|\{-#|!\$|/\*\+|--\+|"
    rb"//(?:go:|line\s|export\s)|///[ \t]*<|"
    rb"(?:#|//|--|/\*)[ \t]*(?:-\*-[ \t]*)?(?:coding[:=]|"
    rb"noqa\b|type:\s*ignore\b|fmt:\s*(?:on|off|skip)\b|"
    rb"pylint:|shellcheck\b|eslint[\w-]*\b|prettier-ignore\b|"
    rb"rubocop:|frozen_string_literal:|typed:|\+build\b|sourceMappingURL=|"
    rb"syntax=|escape=|check=))"
)
PYTHON_METADATA = re.compile(
    rb"^# /// [a-zA-Z0-9-]+[ \t]*\r?\n(?:^#(?: [^\r\n]*)?\r?\n)*?^# ///[ \t]*\r?$",
    re.MULTILINE,
)
CGO_IMPORT = re.compile(rb'[ \t\r\n]*import[ \t]+"C"')
HTML_COMMENT = re.compile(rb"<!--(?:(?!-->).)*-->[ \t\r\n]*", re.DOTALL)
IGNORE_STRINGS = re.compile(rb"\b(?:git-text-normalizer|comment-translator):[ \t]*ignore\b")
SPLICE = re.compile(rb"\\[ \t]*(?:\r?\n|$)")


def git(*args, patch=None, cwd=None):
    return subprocess.run(
        ["git", *args],
        input=patch,
        cwd=cwd,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout


def staged_files():
    raw = git(
        "diff",
        "--cached",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--diff-filter=AMT",
        "-z",
        "--",
    )
    fields = iter(raw.split(b"\0")[:-1])
    for metadata, path in zip(fields, fields):
        _, new_mode, _, new_oid, _ = metadata[1:].split()
        if new_mode not in (b"100644", b"100755"):
            continue

        staged = git("cat-file", "blob", new_oid.decode("ascii"))
        language = language_for(path) or language_from_shebang(staged[:512])
        if language is None or b"\0" in staged:
            continue

        rows = changed_rows(path)
        if rows:
            yield path, language, staged, rows


def lines(data):
    # Git splits lines on LF. Preserve CRLF and missing final newlines.
    return re.findall(rb"[^\n]*\n|[^\n]+$", data)


def changed_rows(path):
    patch = git(
        "--literal-pathspecs", "diff", "--cached", "--no-ext-diff", "--no-textconv",
        "--no-color", "--no-renames", "--unified=0", "--inter-hunk-context=0",
        "--", os.fsdecode(path),
    )
    return {
        row
        for start, length in re.findall(rb"^@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", patch, re.MULTILINE)
        for row in range(int(start) - 1, int(start) - 1 + int(length or b"1"))
    }


class SourceSyntaxError(ValueError):
    pass


def source_nodes(parser, language, source, strings):
    root = parser.parse(source).root_node
    if root.has_error:
        raise SourceSyntaxError(f"Tree-sitter found a syntax error in {language}")

    comments = []
    literals = []
    pending = [root]
    recipe_parser = None
    while pending:
        node = pending.pop()
        kind = node.type.lower()
        if (
            kind.endswith("comment")
            or kind.startswith(("comment_", "commentline", "commentblock"))
            or (language == "sql" and kind == "marginalia")
            or (kind == "html_block" and HTML_COMMENT.fullmatch(node.text))
        ):
            comments.append(node)
        elif strings and is_string_literal(node):
            literals.append(node)
        elif strings and language == "make" and kind == "recipe_line":
            if recipe_parser is None:
                recipe_parser = Parser(parser_for("bash", fetch_missing=True).language)
            recipe = parse_make_recipe(recipe_parser, node, source)
            if recipe is not None:
                pending.append(recipe)
        else:
            pending.extend(reversed(node.named_children))
    return comments, literals


def translate_batch(requests):
    if not requests:
        return {}

    try:
        result = subprocess.run(
            [sys.executable, "-m", "git_text_normalizer.translate_locally"],
            input=json.dumps([
                (text, languages.source, languages.target, languages.auto_sources)
                for languages, text in requests
            ]),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=90,
            check=True,
        )
        translated = json.loads(result.stdout)
    except subprocess.CalledProcessError as error:
        detail = error.stderr.strip() or f"exit code {error.returncode}"
        raise RuntimeError(f"Local translation failed: {detail}") from error
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as error:
        raise RuntimeError(f"Local translation failed: {error}") from error

    if not isinstance(translated, list) or len(translated) != len(requests):
        raise RuntimeError("The translator returned an invalid batch")

    translations = {}
    for request, value in zip(requests, translated):
        _, original = request
        if (
            not isinstance(value, str)
            or not value.strip()
            or any(char in value for char in "\r\n\0")
        ):
            raise RuntimeError("The translator returned an invalid line")
        translations[request] = original if value == original else value.strip()

    return translations


def comment_body_bounds(comment):
    opening = BLOCK_OPENING.match(comment)
    if opening is None:
        opening = LINE_OPENING.match(comment)
        if opening is not None:
            return opening.end(), len(comment)
        return None

    if opening.group("bracket"):
        closing = b"]" + opening.group("equals") + b"]"
    else:
        delimiter = opening.group("block")
        if delimiter.startswith(b"/*"):
            delimiter = b"/*"
        closing = BLOCK_DELIMITERS[delimiter]

    trimmed = comment.rstrip(b" \t\r\n")
    end = len(trimmed) - len(closing)
    if end < opening.end() or not trimmed.endswith(closing):
        return None
    return opening.end(), end


def translate_comment(comment, translate, first_row, rows):
    # Preserve compiler instructions and explicitly marked code samples.
    if (
        COMMENT_DIRECTIVE.match(comment)
        or IGNORE_STRINGS.search(comment)
        or b"```" in comment
        or re.search(rb"[@\\](?:code|verbatim)\b", comment)
    ):
        return comment
    if comment.startswith(b"/") and SPLICE.search(comment):
        return comment

    bounds = comment_body_bounds(comment)
    if bounds is None:
        return comment
    start, end = bounds

    result = []
    for row, line in enumerate(comment[start:end].split(b"\n"), start=first_row):
        if row not in rows:
            result.append(line)
            continue
        prefix, body, suffix = LINE_PARTS.fullmatch(line).groups()
        text = body.decode("utf-8")
        if (
            not any(char.isalpha() for char in text)
            or "`" in text
            or DIRECTIVE.search(body)
        ):
            result.append(line)
            continue

        translated = translate(text).encode("utf-8")
        if translated != body and (
            translated.endswith(b"\\") or DIRECTIVE.search(translated)
        ):
            raise ValueError("the translation introduced a directive or line continuation")
        result.append(prefix + translated + suffix)

    return comment[:start] + b"\n".join(result) + comment[end:]


def source_signature(source, nodes):
    """Record bytes outside editable nodes and the types of those nodes."""
    signature = []
    cursor = 0
    for node in nodes:
        signature.append((source[cursor : node.start_byte], node.type))
        cursor = node.end_byte
    return signature, source[cursor:]


def rewrite(language, source, rows, comments_transform, strings_transform):
    parser = parser_for(language, fetch_missing=True)
    strings = strings_transform is not None
    comments, literals = source_nodes(parser, language, source, strings)
    ignored_rows = set()
    if strings:
        ignored_rows = {
            node.start_point.row + offset
            for node in comments
            for offset, line in enumerate(node.text.split(b"\n"))
            if IGNORE_STRINGS.search(line)
        }
    metadata = (
        tuple(match.span() for match in PYTHON_METADATA.finditer(source))
        if language == "python"
        else ()
    )
    edits = []
    for node in comments if comments_transform is not None else ():
        start, end = node.start_byte, node.end_byte
        first_row = node.start_point.row
        last_row = node.end_point.row
        if node.end_point.column == 0:
            last_row -= 1

        if (
            rows.isdisjoint(range(first_row, last_row + 1))
            or any(first <= start < last for first, last in metadata)
            or (language == "go" and CGO_IMPORT.match(source, end))
        ):
            continue

        replacement = translate_comment(source[start:end], comments_transform, first_row, rows)
        edits.append((start, end, replacement))

    for node in literals:
        row = node.start_point.row
        if row in rows and row not in ignored_rows:
            edits.append((node.start_byte, node.end_byte, translate_string(node, strings_transform)))

    output = []
    cursor = 0
    for start, end, replacement in sorted(edits):
        output.extend((source[cursor:start], replacement))
        cursor = end
    output.append(source[cursor:])
    updated = b"".join(output)
    if updated != source:
        updated_comments, updated_literals = source_nodes(parser, language, updated, strings)
        before = sorted(comments + literals, key=lambda node: node.start_byte)
        after = sorted(updated_comments + updated_literals, key=lambda node: node.start_byte)
        if source_signature(source, before) != source_signature(updated, after):
            raise ValueError("the translation changed a comment or string boundary")
    return updated


def quote_git_path(path):
    # Quote paths in the format Git accepts in patches.
    quoted = b"".join(
        bytes([byte])
        if 32 <= byte < 127 and byte not in (ord('"'), ord("\\"))
        else f"\\{byte:03o}".encode("ascii")
        for byte in path
    )
    return b'"' + quoted + b'"'


def make_patch(path, before, after):
    diff = diff_bytes(
        unified_diff,
        lines(before),
        lines(after),
        fromfile=quote_git_path(b"a/" + path),
        tofile=quote_git_path(b"b/" + path),
    )
    return b"".join(
        line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n"
        for line in diff
    )


def transform_for(policy, translate, *, formatting):
    if not policy.active:
        return None

    translate_enabled = policy.translate and bool(policy.languages.model_pairs())

    def transform(text):
        if translate_enabled:
            text = translate(policy.languages, text)
        return policy.format(text) if formatting else text

    return transform


def main():
    root = repository_root(None)
    if not hook_enabled(root):
        return
    os.chdir(root)
    policies = read_config(root)
    if not any(policy.active for policy in policies):
        return
    requests = {}
    files = []

    def collect(languages, text):
        requests.setdefault((languages, text), None)
        return text

    collect_transforms = [transform_for(policy, collect, formatting=False) for policy in policies]
    for path, language, staged, rows in staged_files():
        try:
            rewrite(language, staged, rows, *collect_transforms)
        except SourceSyntaxError as error:
            if language in {"cpp", "cmake"}:
                raise RuntimeError(f"{os.fsdecode(path)!r}: {error}") from error
            print(f"pre-commit: {os.fsdecode(path)!r} skipped ({error})", file=sys.stderr)
            continue
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{os.fsdecode(path)!r}: {error}") from error

        files.append((path, language, staged, rows))

    translations = translate_batch(requests)
    if (
        all(language_text[1] == result for language_text, result in translations.items())
        and all(policy.initial_case == policy.punctuation == "preserve" for policy in policies)
    ):
        return

    transforms = [
        transform_for(policy, lambda languages, text: translations[languages, text], formatting=True)
        for policy in policies
    ]

    patches = []
    paths = []
    for path, language, staged, rows in files:
        try:
            updated = rewrite(language, staged, rows, *transforms)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{os.fsdecode(path)!r}: {error}") from error

        if updated != staged:
            patches.append(make_patch(path, staged, updated))
            paths.append(os.fsdecode(path))

    if not patches:
        return

    patch = b"".join(patches)
    apply_args = ("apply", "--index", "--whitespace=nowarn")
    try:
        git(*apply_args, "--check", patch=patch)
        git(*apply_args, patch=patch)
    except subprocess.CalledProcessError as error:
        raise RuntimeError(
            "Git could not apply the translations. "
            "Run git diff on the files listed above."
        ) from error

    content = "text" if policies[1].active else "comments"
    for path in paths:
        print(f"pre-commit: translated {content} in {path!r}")


def cli():
    configure_model_dir()
    try:
        main()
    except (
        OSError, ParserError, RuntimeError, subprocess.CalledProcessError
    ) as error:
        print(f"pre-commit: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
