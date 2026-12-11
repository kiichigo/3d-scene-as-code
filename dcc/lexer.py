"""Lexer for the scene-program language."""
from dataclasses import dataclass


class CompileError(Exception):
    def __init__(self, msg, line=None, col=None, file=None):
        self.msg = msg
        self.line = line
        self.col = col
        self.file = file
        loc = ""
        if file is not None:
            loc += f"{file}:"
        if line is not None:
            loc += f"{line}:{col}: "
        super().__init__(loc + msg)


@dataclass
class Token:
    kind: str  # 'ident', 'number', 'string', 'sym', 'eof'
    text: str
    line: int
    col: int


KEYWORDS = {
    "compound", "scene", "let", "return", "if", "else",
    "true", "false", "instance", "output", "assert", "for", "in", "range",
    "collect", "import", "splats", "fold", "geometry",
}

MULTI_SYMS = ["->", "<=", ">=", "==", "!=", "&&", "||"]
SINGLE_SYMS = set("(){}[],:;.=<>+-*/!%")


def tokenize(src: str):
    toks = []
    i, line, col = 0, 1, 1
    n = len(src)

    def adv(k=1):
        nonlocal i, line, col
        for _ in range(k):
            if i < n and src[i] == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1

    while i < n:
        c = src[i]
        if c in " \t\r\n":
            adv()
            continue
        if src.startswith("//", i):
            while i < n and src[i] != "\n":
                adv()
            continue
        start_line, start_col = line, col
        if c.isalpha() or c == "_":
            j = i
            while i < n and (src[i].isalnum() or src[i] == "_"):
                adv()
            toks.append(Token("ident", src[j:i], start_line, start_col))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i
            seen_dot = False
            while i < n and (src[i].isdigit() or (src[i] == "." and not seen_dot)):
                if src[i] == ".":
                    seen_dot = True
                adv()
            if i < n and src[i] in "eE":
                adv()
                if i < n and src[i] in "+-":
                    adv()
                while i < n and src[i].isdigit():
                    adv()
            toks.append(Token("number", src[j:i], start_line, start_col))
            continue
        if c == '"':
            adv()
            j = i
            while i < n and src[i] != '"' and src[i] != "\n":
                adv()
            if i >= n or src[i] != '"':
                raise CompileError("unterminated string literal", start_line, start_col)
            text = src[j:i]
            adv()
            toks.append(Token("string", text, start_line, start_col))
            continue
        matched = False
        for s in MULTI_SYMS:
            if src.startswith(s, i):
                toks.append(Token("sym", s, start_line, start_col))
                adv(len(s))
                matched = True
                break
        if matched:
            continue
        if c in SINGLE_SYMS:
            toks.append(Token("sym", c, start_line, start_col))
            adv()
            continue
        raise CompileError(f"unexpected character {c!r}", line, col)
    toks.append(Token("eof", "", line, col))
    return toks
