import re
from bisect import bisect_right

type Edit = tuple[int, int, bytes]


def apply_edits(source: bytes, edits: list[Edit], start=0, end=None) -> bytes:
    output = []
    cursor = start
    for first, last, replacement in edits:
        output.extend((source[cursor:first], replacement))
        cursor = last
    output.append(source[cursor:end])
    return b"".join(output)


def quote_git_path(path):
    # Git uses C-style quoting with octal escapes for arbitrary path bytes.
    quoted = b"".join(
        bytes([byte])
        if 32 <= byte < 127 and byte not in (ord('"'), ord("\\"))
        else f"\\{byte:03o}".encode("ascii")
        for byte in path
    )
    return b'"' + quoted + b'"'


def changed_blocks(offsets, edits):
    start = end = 0
    block = []
    for edit in edits:
        first, last, _ = edit
        first_row = bisect_right(offsets, first) - 1
        # If the edit ends just past a newline, include the next line in case
        # the replacement changes that newline and joins the two lines.
        end_row = min(bisect_right(offsets, last), len(offsets) - 1)
        if block and first_row > end:
            yield start, end, block
            block = []
        if not block:
            start = first_row
        end = end_row
        block.append(edit)
    if block:
        yield start, end, block


def hunk_blocks(blocks, context):
    hunk = []
    for block in blocks:
        if hunk and block[0] > hunk[-1][1] + 2 * context:
            yield hunk
            hunk = []
        hunk.append(block)
    if hunk:
        yield hunk


def patch_lines(prefix, data):
    for match in re.finditer(rb"[^\n]*\n|[^\n]+$", data):
        line = match[0]
        yield prefix + line
        if not line.endswith(b"\n"):
            yield b"\n\\ No newline at end of file\n"


def git_range(start, count):
    if count == 0:
        return f"{start},0"
    if count == 1:
        return str(start + 1)
    return f"{start + 1},{count}"


def make_patch(path: bytes, source: bytes, edits: list[Edit]) -> bytes:
    """Build a unified diff from sorted, non-overlapping replacements."""
    offsets = [0, *(match.end() for match in re.finditer(b"\n", source))]
    if offsets[-1] != len(source):
        offsets.append(len(source))

    context = 3
    patch = [
        b"--- " + quote_git_path(b"a/" + path) + b"\n",
        b"+++ " + quote_git_path(b"b/" + path) + b"\n",
    ]
    shift = 0
    for hunk in hunk_blocks(changed_blocks(offsets, edits), context):
        start = max(0, hunk[0][0] - context)
        end = min(len(offsets) - 1, hunk[-1][1] + context)
        cursor = start
        delta = 0
        body = []
        for first, last, block in hunk:
            original = source[offsets[first]:offsets[last]]
            replacement = apply_edits(source, block, offsets[first], offsets[last])
            body.extend(patch_lines(b" ", source[offsets[cursor]:offsets[first]]))
            body.extend(patch_lines(b"-", original))
            body.extend(patch_lines(b"+", replacement))
            delta += replacement.count(b"\n") + bool(replacement and not replacement.endswith(b"\n"))
            delta -= last - first
            cursor = last
        body.extend(patch_lines(b" ", source[offsets[cursor]:offsets[end]]))
        old = git_range(start, end - start)
        new = git_range(start + shift, end - start + delta)
        patch.append(f"@@ -{old} +{new} @@\n".encode("ascii"))
        patch.extend(body)
        shift += delta
    return b"".join(patch)
