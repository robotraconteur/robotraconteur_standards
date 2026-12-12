#!/usr/bin/env python3
"""Check Robot Raconteur service definition (.robdef) files against the
normative grammar in service_definition.ebnf.

The grammar is read from the W3C EBNF file and converted to a Lark grammar at
load time, so the EBNF file is the only copy of the grammar.

Usage:
    python robdef_check.py FILE_OR_DIR [FILE_OR_DIR ...]

Exit status is 0 if every file parses, 1 otherwise.
"""

import argparse
import functools
import os
import re
import sys
from pathlib import Path

import lark

GRAMMAR_PATH = Path(__file__).with_name("service_definition.ebnf")

WORD_CHAR = "[A-Za-z0-9_]"

# ---------------------------------------------------------------------------
# Layer 1: line processing
# ---------------------------------------------------------------------------


class RobdefSyntaxError(Exception):
    def __init__(self, message, line=None):
        self.line = line
        super().__init__(f"line {line}: {message}" if line is not None else message)


_VALID_LINE = re.compile(r"[ -~\t]*")
_DOC_COMMENT = re.compile(r"[ \t]*##")
_COMMENT = re.compile(r"[ \t]*#")


def preprocess(text):
    """Apply the line processing rules of the specification.

    Returns ``(processed_text, line_map)`` where ``processed_text`` contains one
    statement per line, each terminated by ``\\n``, and ``line_map[i]`` is the
    1-based source line number of processed line ``i``.
    """
    if "\r\n" in text and re.search(r"(?<!\r)\n", text):
        raise RobdefSyntaxError("mixed UNIX and Windows line endings")
    physical = text.replace("\r\n", "\n").split("\n")
    if physical and physical[-1] == "":
        physical.pop()

    out_lines = []
    line_map = []
    i = 0
    while i < len(physical):
        start = i + 1
        line = physical[i]
        i += 1
        if not _VALID_LINE.fullmatch(line):
            raise RobdefSyntaxError("invalid character (only printable ASCII and tab allowed)", start)
        # Comment and documentation comment lines are removed before line
        # continuations are joined, matching the reference parser.
        if _DOC_COMMENT.match(line) or _COMMENT.match(line):
            continue
        while line.endswith("\\"):
            if i >= len(physical):
                raise RobdefSyntaxError("line continuation on last line", start)
            nxt = physical[i]
            i += 1
            if not _VALID_LINE.fullmatch(nxt):
                raise RobdefSyntaxError("invalid character (only printable ASCII and tab allowed)", i)
            line = line[:-1] + " " + nxt
        line = line.strip(" \t")
        if not line:
            continue
        out_lines.append(line)
        line_map.append(start)
    return "".join(l + "\n" for l in out_lines), line_map


# ---------------------------------------------------------------------------
# W3C EBNF reader
# ---------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>/\*.*?\*/)
  | (?P<define>::=)
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<lit>'[^']*'|"[^"]*")
  | (?P<cls>\[\^?(?:[^\]])*\])
  | (?P<hex>\#x[0-9a-fA-F]+)
  | (?P<op>[|()?*+\-])
    """,
    re.VERBOSE | re.DOTALL,
)


def _tokenize_ebnf(text):
    pos = 0
    toks = []
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise ValueError(f"EBNF syntax error at {text[pos:pos + 30]!r}")
        kind = m.lastgroup
        if kind not in ("ws", "comment"):
            toks.append((kind, m.group()))
        pos = m.end()
    return toks


def read_ebnf(text):
    """Return an ordered dict of rule name -> expression AST."""
    toks = _tokenize_ebnf(text)
    # Split into rules: a rule starts at NAME followed by '::='.
    starts = [i for i in range(len(toks) - 1) if toks[i][0] == "name" and toks[i + 1][0] == "define"]
    rules = {}
    for n, s in enumerate(starts):
        end = starts[n + 1] if n + 1 < len(starts) else len(toks)
        name = toks[s][1]
        if name in rules:
            raise ValueError(f"duplicate EBNF rule {name}")
        parser = _ExprParser(toks[s + 2 : end], name)
        rules[name] = parser.parse()
    return rules


class _ExprParser:
    # expr := seq ('|' seq)*
    # seq  := diff+
    # diff := post ('-' post)?
    # post := prim ('?' | '*' | '+')?
    # prim := name | lit | cls | hex | '(' expr ')'

    def __init__(self, toks, rule):
        self.toks = toks
        self.pos = 0
        self.rule = rule

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.pos += 1
        return t

    def parse(self):
        e = self.expr()
        if self.pos != len(self.toks):
            raise ValueError(f"EBNF rule {self.rule}: unexpected {self.peek()[1]!r}")
        return e

    def expr(self):
        alts = [self.seq()]
        while self.peek() == ("op", "|"):
            self.take()
            alts.append(self.seq())
        return alts[0] if len(alts) == 1 else ("alt", alts)

    def seq(self):
        items = []
        while True:
            kind, val = self.peek()
            if kind in ("name", "lit", "cls", "hex") or (kind, val) == ("op", "("):
                items.append(self.diff())
            else:
                break
        if not items:
            raise ValueError(f"EBNF rule {self.rule}: empty sequence")
        return items[0] if len(items) == 1 else ("seq", items)

    def diff(self):
        a = self.post()
        if self.peek() == ("op", "-"):
            self.take()
            b = self.post()
            return ("diff", a, b)
        return a

    def post(self):
        p = self.prim()
        kind, val = self.peek()
        if kind == "op" and val in "?*+":
            self.take()
            return ("rep", val, p)
        return p

    def prim(self):
        kind, val = self.take()
        if kind == "name":
            return ("ref", val)
        if kind == "lit":
            return ("lit", val[1:-1])
        if kind == "cls":
            return ("cls", val)
        if kind == "hex":
            return ("lit", chr(int(val[2:], 16)))
        if (kind, val) == ("op", "("):
            e = self.expr()
            if self.take() != ("op", ")"):
                raise ValueError(f"EBNF rule {self.rule}: missing ')'")
            return ("group", e)
        raise ValueError(f"EBNF rule {self.rule}: unexpected {val!r}")


# ---------------------------------------------------------------------------
# EBNF -> Lark conversion
# ---------------------------------------------------------------------------


def _is_terminal(name):
    return name.isupper()


def _keywords(rules):
    """Collect the keyword literals from the KEYWORD rule."""
    out = set()

    def walk(e):
        if e[0] == "lit":
            out.add(e[1])
        elif e[0] in ("alt", "seq"):
            for x in e[1]:
                walk(x)
        elif e[0] == "group":
            walk(e[1])

    if "KEYWORD" in rules:
        walk(rules["KEYWORD"])
    return out


def _class_to_regex(cls):
    body = cls[1:-1]
    neg = body.startswith("^")
    if neg:
        body = body[1:]
    body = re.sub(r"#x([0-9a-fA-F]+)", lambda m: "\\x%02x" % int(m.group(1), 16), body)
    # W3C EBNF has no escapes inside classes; a backslash is a literal backslash.
    body = re.sub(r"\\(?!x[0-9a-f]{2})", r"\\\\", body)
    return "[" + ("^" if neg else "") + body + "]"


class _TerminalCompiler:
    def __init__(self, rules, keywords):
        self.rules = rules
        self.keywords = keywords
        self.cache = {}

    def compile(self, name, stack=()):
        if name in self.cache:
            return self.cache[name]
        if name in stack:
            raise ValueError(f"recursive lexical rule {name}")
        r = self.regex(self.rules[name], stack + (name,))
        self.cache[name] = r
        return r

    def regex(self, e, stack):
        k = e[0]
        if k == "lit":
            r = "".join(re.escape(c) if " " <= c <= "~" else "\\x%02x" % ord(c) for c in e[1])
            if e[1] in self.keywords:
                r += f"(?!{WORD_CHAR})"
            return r
        if k == "cls":
            return _class_to_regex(e[1])
        if k == "ref":
            if not _is_terminal(e[1]):
                raise ValueError(f"lexical rule {stack[-1]} refers to syntactic rule {e[1]}")
            return "(?:" + self.compile(e[1], stack) + ")"
        if k == "group":
            return "(?:" + self.regex(e[1], stack) + ")"
        if k == "seq":
            return "".join(self.regex(x, stack) for x in e[1])
        if k == "alt":
            return "(?:" + "|".join(self.regex(x, stack) for x in e[1]) + ")"
        if k == "rep":
            return "(?:" + self.regex(e[2], stack) + ")" + e[1]
        if k == "diff":
            return "(?!" + self.regex(e[2], stack) + ")" + self.regex(e[1], stack)
        raise ValueError(k)


def _lark_lit(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _rule_to_lark(e, rule):
    k = e[0]
    if k == "lit":
        return _lark_lit(e[1])
    if k == "ref":
        return e[1]
    if k == "group":
        return "(" + _rule_to_lark(e[1], rule) + ")"
    if k == "seq":
        return " ".join(_rule_to_lark(x, rule) for x in e[1])
    if k == "alt":
        return " | ".join(_rule_to_lark(x, rule) for x in e[1])
    if k == "rep":
        return _rule_to_lark(e[2], rule) + e[1]
    raise ValueError(f"syntactic rule {rule}: {k} is only allowed in lexical rules")


def ebnf_to_lark(text):
    rules = read_ebnf(text)
    keywords = _keywords(rules)
    tc = _TerminalCompiler(rules, keywords)
    out = []
    for name, e in rules.items():
        if _is_terminal(name):
            rx = tc.compile(name).replace("/", "\\/")
            out.append(f"{name}: /{rx}/")
        else:
            out.append(f"{name}: {_rule_to_lark(e, name)}")
    return "\n".join(out) + "\n"


@functools.lru_cache(maxsize=None)
def get_parser(grammar_path=str(GRAMMAR_PATH)):
    lark_grammar = ebnf_to_lark(Path(grammar_path).read_text())
    return lark.Lark(lark_grammar, start="robdef", parser="earley", lexer="dynamic", ambiguity="resolve")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def check_text(text):
    """Raise RobdefSyntaxError if ``text`` does not match the grammar."""
    processed, line_map = preprocess(text)
    try:
        get_parser().parse(processed)
    except lark.exceptions.UnexpectedInput as e:
        pline = getattr(e, "line", None)
        src = line_map[pline - 1] if pline and 0 < pline <= len(line_map) else None
        if isinstance(e, lark.exceptions.UnexpectedEOF):
            raise RobdefSyntaxError("unexpected end of file") from None
        context = processed.splitlines()[pline - 1] if src else ""
        raise RobdefSyntaxError(f"syntax error: {context!r}", src) from None


def check_file(path):
    check_text(Path(path).read_text(encoding="ascii", errors="replace"))


def iter_robdefs(paths):
    for p in paths:
        p = Path(p)
        if p.is_dir():
            yield from sorted(p.rglob("*.robdef"))
        else:
            yield p


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help=".robdef files or directories to search")
    ap.add_argument("--print-lark", action="store_true", help="print the generated Lark grammar and exit")
    args = ap.parse_args(argv)
    if args.print_lark:
        print(ebnf_to_lark(GRAMMAR_PATH.read_text()))
        return 0
    failed = 0
    count = 0
    for f in iter_robdefs(args.paths):
        count += 1
        try:
            check_file(f)
        except RobdefSyntaxError as e:
            failed += 1
            print(f"FAIL {f}: {e}")
    print(f"{count - failed}/{count} files passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
