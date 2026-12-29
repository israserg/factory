"""Split source files into pieces small enough to embed."""
import ast

MAX = 1500  # characters per chunk


def pack(lines, first):
    """Join lines into pieces of at most MAX characters. -> (line number, text)"""
    piece, start = "", first
    for number, line in enumerate(lines, first):
        if piece and len(piece) + len(line) > MAX:
            yield start, piece
            piece, start = "", number
        piece += line[:MAX]
    if piece.strip():
        yield start, piece


def split(path, text):
    """Python: one block per function, method or class header. Other files: blocks of lines."""
    lines = text.splitlines(keepends=True)
    cuts = {0, len(lines)}
    if path.endswith(".py"):
        try:
            for node in ast.walk(ast.parse(text)):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    first = min([node.lineno] + [d.lineno for d in node.decorator_list])
                    cuts |= {first - 1, node.end_lineno}
        except SyntaxError:
            pass
    cuts = sorted(cuts)
    for a, b in zip(cuts, cuts[1:]):
        yield from pack(lines[a:b], a + 1)
