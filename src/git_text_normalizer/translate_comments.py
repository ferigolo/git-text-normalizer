import json
import os
import re
import subprocess
import sys
from textwrap import wrap

from tree_sitter import Parser
from tree_sitter_language_pack import Error as ParserError

from .config import read_config
from .git_patch import apply_edits, make_patch
from .hook_lifecycle import hook_enabled
from .layout import columns, line_ending, line_prefix, line_suffix
from .model import configure_model_dir, repository_root
from .parsers import language_for, language_from_shebang, parse_make_recipe, parser_for
from .string_literals import literal_parts, translate_string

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
SLASH_BLOCK_LANGUAGES = {
    "c", "cpp", "csharp", "dart", "go", "java", "javascript", "kotlin", "php",
    "rust", "swift", "tsx", "typescript",
}
PLAIN_LINE_COMMENT = re.compile(rb"(//|#|--|[!;%]) ([^\r\n]+)\r?\n?")
STRUCTURED_COMMENT_LINE = re.compile(rb"^(?:[-+*>|][ \t]|\d+[.)][ \t]|(?:TODO|FIXME|NOTE|XXX):)")
CODE_FENCE = re.compile(rb"[ \t]*(`{3,})([^\r\n]*)\r?\n?")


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
        elif strings and literal_parts(node, language) is not None:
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


def protected_comment(comment):
    return (
        COMMENT_DIRECTIVE.match(comment)
        or IGNORE_STRINGS.search(comment)
        or b"```" in comment
        or re.search(rb"[@\\](?:code|verbatim)\b", comment)
        or (comment.startswith(b"/") and SPLICE.search(comment))
    )


def prose(line):
    body = line.strip(b" \t\r")
    if (
        not body
        or body != line.rstrip(b" \t\r")
        or b"`" in body
        or DIRECTIVE.search(body)
        or STRUCTURED_COMMENT_LINE.match(body)
    ):
        return False
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return any(char.isalpha() for char in text)


def row_range(node):
    end = node.end_point.row + (node.end_point.column != 0)
    return range(node.start_point.row, end)


def translate_comment(comment, translate, first_row, rows, *, initial, terminal):
    if protected_comment(comment):
        return comment
    bounds = comment_body_bounds(comment)
    if bounds is None:
        return comment
    start, end = bounds

    raw = comment[start:end].split(b"\n")
    eligible = []
    for index, line in enumerate(raw):
        prefix, body, suffix = LINE_PARTS.fullmatch(line).groups()
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            return comment
        if any(char.isalpha() for char in text) and "`" not in text and not DIRECTIVE.search(body):
            eligible.append((index, prefix, body, suffix, text))

    for position, (index, prefix, body, suffix, text) in enumerate(eligible):
        if first_row + index not in rows:
            continue
        translated = translate(
            text, initial=initial and position == 0, terminal=terminal and position == len(eligible) - 1
        ).encode("utf-8")
        if translated != body and (
            translated.endswith(b"\\") or DIRECTIVE.search(translated)
        ):
            raise ValueError("the translation introduced a directive or line continuation")
        raw[index] = prefix + translated + suffix

    return comment[:start] + b"\n".join(raw) + comment[end:]


def line_comment(node, source):
    match = PLAIN_LINE_COMMENT.fullmatch(node.text)
    indent = line_prefix(source, node.start_byte)
    if (
        match is not None and not indent.strip(b" \t")
        and not protected_comment(node.text) and prose(match[2])
    ):
        return match[1], indent, match[2].rstrip().decode("utf-8")
    return None


def outside_code_fences(comments, source):
    # A Markdown fence can span multiple Tree-sitter nodes in line comments.
    fence = None
    for node in comments:
        raw = node.text
        if fence is None and b"```" not in raw:
            yield node
            continue

        opening = None if BLOCK_OPENING.match(raw) else LINE_OPENING.match(raw)
        indent = line_prefix(source, node.start_byte)
        standalone = opening is not None and not indent.strip(b" \t")
        marker = (indent, opening[0]) if standalone else None
        row = node.start_point.row
        delimiter = CODE_FENCE.fullmatch(raw, opening.end()) if standalone else None

        if fence is not None:
            fence_marker, width, previous_row = fence
            if marker == fence_marker and row == previous_row + 1:
                if delimiter and len(delimiter[1]) >= width and not delimiter[2].strip():
                    fence = None
                else:
                    fence = marker, width, row
                continue
            fence = None

        if delimiter:
            fence = marker, len(delimiter[1]), row
        else:
            yield node


def comment_runs(comments, source):
    group = []
    previous = None
    for node in outside_code_fences(comments, source):
        line = line_comment(node, source)
        if group and (
            previous is None or line is None or line[:2] != previous[:2]
            or node.start_point.row != group[-1][0].start_point.row + 1
        ):
            yield group
            group = []
        group.append((node, line))
        previous = line
    if group:
        yield group


def block_paragraphs(node, source, language):
    raw = node.text
    indent = line_prefix(source, node.start_byte)
    tail = line_suffix(source, node.end_byte).strip()
    if (
        language not in SLASH_BLOCK_LANGUAGES or indent.strip(b" \t") or tail
        or not raw.startswith(b"/*") or raw.startswith((b"/**", b"/*!"))
        or not raw.endswith(b"*/") or protected_comment(raw)
    ):
        return None

    paragraphs = []
    words = []
    for line in raw[2:-2].splitlines():
        line = line.lstrip(b" \t")
        if line.startswith(b"*"):
            line = line[1:].removeprefix(b" ")
        if not line.strip():
            if words:
                paragraphs.append(" ".join(words))
                words = []
            continue
        if not prose(line):
            return None
        words.append(line.rstrip().decode("utf-8"))
    if words:
        paragraphs.append(" ".join(words))
    return (indent, paragraphs) if paragraphs else None


def reflow_comment(group, source, language, translate, policy):
    first, line = group[0]
    last = group[-1][0]
    original = source[first.start_byte : last.end_byte]
    if line is None:
        layout = block_paragraphs(first, source, language) if policy.wrap_column else None
        if layout is None:
            return None
        indent, paragraphs = layout
        marker = b""
        block = True
    else:
        marker, indent, _ = line
        block = (
            policy.multiline_style == "block"
            and marker == b"//"
            and language in SLASH_BLOCK_LANGUAGES
        )
        if not policy.wrap_column and (not block or len(group) == 1):
            return None
        parts = [item[2] for _, item in group]
        paragraphs = [" ".join(parts)] if policy.wrap_column else parts

    text_prefix = b" * " if block else marker + b" "
    width = max(8, policy.wrap_column - columns(indent + text_prefix))
    rendered = []
    text_changed = False
    for index, paragraph in enumerate(paragraphs):
        text = translate(paragraph, initial=index == 0, terminal=index == len(paragraphs) - 1)
        encoded = text.encode("utf-8")
        text_changed |= text != paragraph
        if (
            not text.strip() or DIRECTIVE.search(encoded)
            or encoded.endswith(b"\\") or (block and b"*/" in encoded)
        ):
            return original
        if index and policy.wrap_column:
            rendered.append("")
        if policy.wrap_column:
            rendered.extend(wrap(text, width=width, break_long_words=False, break_on_hyphens=False))
        else:
            rendered.extend(text.splitlines())

    converting = block and line is not None and len(group) > 1
    if (
        not text_changed and not converting
        and max(map(columns, (indent + original).splitlines())) <= policy.wrap_column
    ):
        return original

    eol = line_ending(source)
    last_ending = re.search(rb"[\r\n]+$", last.text)
    ending = last_ending[0] if last_ending else b""
    if block and (line is None or len(group) > 1 or len(rendered) > 1):
        if (
            line is None and b"\n" not in original and len(rendered) == 1
            and columns(indent) + len(rendered[0]) + 6 <= policy.wrap_column
        ):
            return b"/* " + rendered[0].encode("utf-8") + b" */" + ending
        inner = [b" * " + item.encode("utf-8") if item else b" *" for item in rendered]
        return (eol + indent).join([b"/*", *inner, b" */"]) + ending

    return (eol + indent).join(marker + b" " + item.encode("utf-8") for item in rendered) + ending


def source_signature(source, comments, literals):
    """Keep code bytes and text boundaries while allowing adjacent comments to reflow."""
    nodes = sorted(
        [
            (node.start_byte, node.start_byte + len(node.text.rstrip(b"\r\n")), "comment")
            for node in comments
        ]
        + [(node.start_byte, node.end_byte, "string") for node in literals]
    )
    signature = []
    cursor = 0
    for start, end, kind in nodes:
        gap = source[cursor:start]
        if kind != "comment" or not signature or signature[-1][1] != "comment" or gap.strip():
            signature.append((gap, kind))
        cursor = end
    return signature, source[cursor:]


def rewrite_edits(
    language, source, rows, policies, comments_transform, strings_transform, *, collect_only=False
):
    comment_policy, string_policy = policies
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

    def record_edit(start, end, replacement):
        if not collect_only and replacement != source[start:end]:
            edits.append((start, end, replacement))

    if comments_transform is not None:
        for group in comment_runs(comments, source):
            if any(
                any(first <= node.start_byte < last for first, last in metadata)
                or (language == "go" and CGO_IMPORT.match(source, node.end_byte))
                for node, _ in group
            ):
                continue
            if all(rows.issuperset(row_range(node)) for node, _ in group):
                replacement = reflow_comment(group, source, language, comments_transform, comment_policy)
                if replacement is not None:
                    record_edit(group[0][0].start_byte, group[-1][0].end_byte, replacement)
                    continue

            for index, (node, _) in enumerate(group):
                if rows.isdisjoint(row_range(node)):
                    continue
                replacement = translate_comment(
                    node.text, comments_transform, node.start_point.row, rows,
                    initial=index == 0, terminal=index == len(group) - 1,
                )
                record_edit(node.start_byte, node.end_byte, replacement)

    for node in literals:
        covered = row_range(node)
        if rows.issuperset(covered) and ignored_rows.isdisjoint(covered):
            replacement = translate_string(node, language, source, strings_transform, string_policy.wrap_column)
            record_edit(node.start_byte, node.end_byte, replacement)

    edits.sort()
    if edits:
        updated = apply_edits(source, edits)
        try:
            updated_comments, updated_literals = source_nodes(parser, language, updated, strings)
        except SourceSyntaxError as error:
            raise ValueError(f"the rewrite produced invalid syntax: {error}") from error
        if source_signature(source, comments, literals) != source_signature(
            updated, updated_comments, updated_literals
        ):
            raise ValueError("the translation changed a comment or string boundary")
    return edits


def translation_enabled(policy):
    return policy.translate and bool(policy.languages.model_pairs())


def transform_for(policy, translate):
    if not policy.active:
        return None

    translate_enabled = translation_enabled(policy)

    def transform(text, *, initial=True, terminal=True):
        if translate_enabled:
            text = translate(policy.languages, text)
        return policy.format(text, initial=initial, terminal=terminal)

    return transform


def staged_rewrites(policies):
    translating = any(map(translation_enabled, policies))
    requests = {}
    translations = {}
    files = []

    def collector_for(policy):
        if not policy.active:
            return None
        translate_enabled = translation_enabled(policy)
        has_style = policy.has_style

        def collect(text, **_):
            nonlocal file_has_style
            file_has_style |= has_style
            if translate_enabled:
                request = (policy.languages, text)
                file_requests.add(request)
                requests.setdefault(request, None)
            return text

        return collect

    collectors = [collector_for(policy) for policy in policies] if translating else []
    transforms = [
        transform_for(policy, lambda languages, text: translations[languages, text])
        for policy in policies
    ]
    for path, language, staged, rows in staged_files():
        file_requests = set()
        file_has_style = False
        try:
            edits = rewrite_edits(
                language, staged, rows, policies, *(collectors if translating else transforms),
                collect_only=translating,
            )
        except SourceSyntaxError as error:
            if language in {"cpp", "cmake"}:
                raise RuntimeError(f"{os.fsdecode(path)!r}: {error}") from error
            print(f"pre-commit: {os.fsdecode(path)!r} skipped ({error})", file=sys.stderr)
            continue
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{os.fsdecode(path)!r}: {error}") from error

        if edits:
            yield path, staged, edits
        elif file_has_style or file_requests:
            files.append((path, language, staged, rows, file_has_style, file_requests))

    if not files:
        return

    translations = translate_batch(requests)
    for path, language, staged, rows, has_style, candidates in files:
        if not has_style and all(request[1] == translations[request] for request in candidates):
            continue
        try:
            edits = rewrite_edits(language, staged, rows, policies, *transforms)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{os.fsdecode(path)!r}: {error}") from error
        if edits:
            yield path, staged, edits


def main():
    root = repository_root(None)
    if not hook_enabled(root):
        return
    os.chdir(root)
    policies = read_config(root)
    if not any(policy.active for policy in policies):
        return

    patches = []
    paths = []
    for path, staged, edits in staged_rewrites(policies):
        patches.append(make_patch(path, staged, edits))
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
