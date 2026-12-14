import re
from textwrap import wrap

from .layout import columns, line_ending, line_prefix, line_suffix

STRING_NODES = {
    "encapsed_string",
    "interpreted_string_literal",
    "line_string_literal",
    "quoted_argument",
    "raw_string",
    "string",
    "string_literal",
}
TECHNICAL_CONTEXTS = {
    "attribute",
    "command_name",
    "import_declaration",
    "import_spec",
    "import_statement",
    "literal_type",
    "user_defined_literal",
    "linkage_specification",
    "preproc_include",
    "type_annotation",
}
PLAIN_LITERAL = re.compile(rb"""(["'])([^\r\n]*)\1""")
EDGE_WHITESPACE = re.compile(rb"^((?:[ \t]|\\[nrt])*)(.*?)((?:[ \t]|\\[nrt])*)$")
TECHNICAL_CHARACTERS = re.compile(rb"[\\/`$%{}\[\]<>@*|=&]")
QUALIFIED_IDENTIFIER = re.compile(rb"\w+(?:\.\w+)+")


ADJACENT_LITERAL_LANGUAGES = {"c", "cpp", "python"}


def literal_parts(node, language):
    wrapped = (
        language == "python"
        and node.type == "parenthesized_expression"
        and len(node.named_children) == 1
    )
    inner = node.named_children[0] if wrapped else node
    if inner.type == "concatenated_string" and language in ADJACENT_LITERAL_LANGUAGES:
        items = inner.named_children
    else:
        items = [inner]

    quote = None
    bodies = []
    for item in items:
        match = PLAIN_LITERAL.fullmatch(item.text) if item.type in STRING_NODES else None
        if match is None:
            return None
        delimiter, body = match.groups()
        if quote is not None and delimiter != quote:
            return None
        quote = delimiter
        bodies.append(body)

    return (quote, b"".join(bodies), wrapped) if quote is not None else None


def is_technical_context(node):
    parent = node.parent
    while parent is not None:
        if (
            parent.type in TECHNICAL_CONTEXTS
            or parent.type.startswith("preproc_")
            or parent.child_by_field_name("key") == node
            or (parent.type == "export_statement" and parent.child_by_field_name("source") == node)
        ):
            return True
        node, parent = parent, parent.parent
    return False


def translate_string(node, language, source, translate, wrap_column):
    literal = node.text
    if is_technical_context(node):
        return literal

    quote, original, wrapped = literal_parts(node, language)
    prefix, body, suffix = EDGE_WHITESPACE.fullmatch(original).groups()
    if quote in body or TECHNICAL_CHARACTERS.search(body) or QUALIFIED_IDENTIFIER.search(body):
        return literal

    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return literal

    # A single ASCII word is often a command, key, or protocol token.
    if not any(char.isalpha() for char in text) or (
        len(text.split()) < 2 and text.isascii() and text[-1:] not in "!?.,"
    ):
        return literal

    translated = translate(text).encode("utf-8")
    if quote in translated or re.search(rb"[\\`$%{}\x00-\x1f]", translated):
        return literal
    content = prefix + translated + suffix
    if wrap_column and language in ADJACENT_LITERAL_LANGUAGES:
        replacement = wrap_literal(node, language, source, quote, content, wrap_column)
        if replacement is not None:
            return replacement
    if content == original:
        return literal
    single = quote + content + quote
    return b"(" + single + b")" if wrapped else single


def wrap_literal(node, language, source, quote, content, width):
    prefix = line_prefix(source, node.start_byte)
    indent = re.match(rb"[ \t]*", prefix).group() + b"    "
    parenthesized = language == "python"
    wrappers = int(parenthesized)
    text = content.decode("utf-8")
    first = columns(prefix)
    right = line_suffix(source, node.end_byte).rstrip(b"\r")
    if first + len(text) + 2 + wrappers * 2 + columns(right) <= width:
        return None

    available = min(width - first, width - columns(indent)) - 2 - wrappers
    if available < 8:
        return None

    chunks = wrap(
        text,
        width=available,
        replace_whitespace=False,
        drop_whitespace=False,
        break_long_words=False,
        break_on_hyphens=False,
    )
    if len(chunks) < 2 or "".join(chunks) != text:
        return None

    joined = (line_ending(source) + indent).join(
        quote + chunk.encode("utf-8") + quote for chunk in chunks
    )
    return b"(" + joined + b")" if parenthesized else joined
