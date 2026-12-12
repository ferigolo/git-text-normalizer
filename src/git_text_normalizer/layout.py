def line_prefix(source, start):
    return source[source.rfind(b"\n", 0, start) + 1 : start]


def line_ending(source):
    first = source.find(b"\n")
    return b"\r\n" if first > 0 and source[first - 1 : first] == b"\r" else b"\n"


def columns(prefix):
    return len(prefix.decode("utf-8", errors="replace").expandtabs(8))
