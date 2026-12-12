import re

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
    "preproc_include",
    "type_annotation",
}
PLAIN_LITERAL = re.compile(rb"""(["'])([^\r\n]*)\1""")
EDGE_WHITESPACE = re.compile(rb"^((?:[ \t]|\\[nrt])*)(.*?)((?:[ \t]|\\[nrt])*)$")
TECHNICAL_CHARACTERS = re.compile(rb"[\\/`$%{}\[\]<>@*|=&]")
QUALIFIED_IDENTIFIER = re.compile(rb"\w+(?:\.\w+)+")


def is_string_literal(node):
    return node.type in STRING_NODES and PLAIN_LITERAL.fullmatch(node.text) is not None


def is_technical_context(node):
    parent = node.parent
    while parent is not None:
        if (
            parent.type in TECHNICAL_CONTEXTS
            or parent.child_by_field_name("key") == node
            or (parent.type == "export_statement" and parent.child_by_field_name("source") == node)
        ):
            return True
        node, parent = parent, parent.parent
    return False


def translate_string(node, translate):
    literal = node.text
    if is_technical_context(node):
        return literal

    quote, body = PLAIN_LITERAL.fullmatch(literal).groups()
    prefix, body, suffix = EDGE_WHITESPACE.fullmatch(body).groups()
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
    return quote + prefix + translated + suffix + quote
