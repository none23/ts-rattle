"""Parser for the expression-language subset used by the frozen compiler.

Every declaration is consumed. Unknown syntax stops the port with the original
file and line. Type names stay local until all namespaces have been indexed.
"""

from dataclasses import dataclass
import json
import re
import sys
from source import sources

TOKENS = re.compile(
    r"""`[^`]*`|\s+|//[^\n]*|/\*.*?\*/|b?"(?:[^"\\]|\\.)*"|[a-zA-Z_]\w*|(?:0[xX][\da-fA-F_]+|0[bB][01_]+|\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?)n?|\.\.\.|->|=>|\?\?|\?\.|&&|\|\||<<=?|>>=?|[-+*/%<>=!^|&]=|.""",
    re.S,
)
PRIORITY = {
    op: i
    for i, group in enumerate(
        (
            "catch catch_all_panics",
            "??",
            "||",
            "&&",
            "|",
            "^",
            "&",
            "== !=",
            "< <= > >= is",
            "<< >>",
            "+ -",
            "* / %",
        ),
        start=1,
    )
    for op in group.split()
}
ASSIGN = set("= += -= *= /= %= &= |= ^= <<= >>=".split())


@dataclass(slots=True)
class Function:
    name: str
    params: list
    result: str
    throws: str
    body: tuple | None
    generic: str
    line: int


@dataclass(slots=True)
class Decl:
    kind: str
    name: str
    data: object
    methods: list
    line: int
    comments: list


class Parser:
    def __init__(self, text):
        self.words = []
        self.lines = []
        self.notes = {}
        self.pos = 0
        line = 1
        for m in TOKENS.finditer(text):
            word = m[0]
            if word.startswith("//"):
                self.notes.setdefault(len(self.words), []).append(word)
            elif not word.isspace() and not word.startswith("/*"):
                self.words.append(sys.intern(word) if len(word) < 100 else word)
                self.lines.append(line)
            line += word.count("\n")
        self.words.extend(["<eof>"] * 4)
        self.lines.extend([line] * 4)

    def fail(self, message):
        near = " ".join(w[:70] for w in self.words[max(0, self.pos - 5) : self.pos + 6])
        raise SyntaxError(f"{self.lines[self.pos]}: {message} near {near}")

    @property
    def word(self):
        return self.words[self.pos]

    def eat(self, word):
        if self.words[self.pos] == word:
            self.pos += 1
            return True
        return False

    def take(self, expected=None):
        word = self.words[self.pos]
        if expected is not None and word != expected:
            self.fail(f"Expected {expected!r}, got {word[:40]!r}")
        self.pos += 1
        return word

    def ident(self):
        if self.word[0] != "_" and not self.word[0].isalpha():
            self.fail("Expected identifier")
        return self.take()

    def path(self):
        name = self.ident()
        while self.eat("."):
            name += "." + self.ident()
        return name

    def type_atom(self):
        if self.eat("("):
            items = self.types(")")
            name = "(" + ",".join(items) + ")"
            if self.eat("->"):
                name += "->" + self.ty()
                if self.eat("throws"):
                    self.ty()
                return name
        elif self.word.startswith('"') or self.word[0].isdigit():
            name = self.take()
        else:
            name = self.path()
            if self.eat("<"):
                name += "<" + ",".join(self.types(">")) + ">"
        while True:
            if self.eat("?"):
                name += "?"
            elif self.eat("["):
                self.take("]")
                name += "[]"
            else:
                return name

    def types(self, end):
        items = []
        while self.word != end:
            items.append(self.ty())
            if not self.eat(","):
                break
        if end == ">" and self.word in (">>", ">="):
            self.words[self.pos] = self.word[1:]
        else:
            self.take(end)
        return items

    def ty(self):
        name = self.type_atom()
        while self.eat("|"):
            name += "|" + self.type_atom()
        return sys.intern(name)

    def function(self, owner=None):
        line = self.lines[self.pos]
        self.take("function")
        name = self.ident()
        generic = ""
        if self.eat("<"):
            generic = self.ident()
            if self.eat("extends"):
                self.ty()
            self.take(">")
        params = []
        self.take("(")
        while not self.eat(")"):
            key = self.ident()
            if key == "self" and owner:
                kind = owner
            else:
                self.take(":")
                kind = self.ty()
            default = self.expr() if self.eat("=") else None
            params.append((key, kind, default))
            if not self.eat(","):
                self.take(")")
                break
        self.take("->")
        result = self.ty()
        throws = self.ty() if self.eat("throws") else ""
        body = None if self.eat(";") else self.block()
        return Function(name, params, result, throws, body, generic, line)

    def module(self):
        decls = []
        while self.word != "<eof>":
            notes = self.notes.get(self.pos, [])
            line = self.lines[self.pos]
            methods = []
            kind = self.word
            if self.eat("test"):
                # The BAML packer exposes run_control, never standalone test declarations.
                self.take()
                self.block()
                continue
            if kind == "function":
                data = self.function()
                name = data.name
            elif kind in ("class", "interface", "implement", "enum"):
                self.take()
                name = self.path()
                data = {}
                if kind == "implement":
                    self.take("for")
                    data = self.path()
                self.take("{")
                while not self.eat("}"):
                    if self.word == "function" and self.words[self.pos + 1] != ":":
                        methods.append(self.function(data if kind == "implement" else name))
                    else:
                        key = self.ident()
                        if kind == "enum":
                            data[key] = len(data)
                        else:
                            self.take(":")
                            data[key] = self.ty()
                        self.eat(",")
            elif kind in ("type", "const"):
                self.take()
                name = self.ident()
                if self.eat(":"):
                    self.ty()
                self.take("=")
                data = self.ty() if kind == "type" else self.expr()
                self.eat(";")
            else:
                self.fail("Unknown declaration")
            decls.append(Decl(kind, name, data, methods, line, notes))
        return decls

    def expr(self, precedence=1):
        tok = self.word
        if tok in ("-", "!", "~", "+", "await"):
            self.take()
            left = ("unary", tok, self.expr(13))
        elif tok == "if":
            self.take()
            cond = self.binding() if self.word == "let" else self.condition()
            yes = self.block()
            no = None
            if self.eat("else"):
                no = self.expr(13) if self.word == "if" else self.block()
            left = ("if", cond, yes, no)
        elif tok == "match":
            self.take()
            left = ("match", self.condition(), self.arms())
        elif tok == "spawn":
            self.take()
            limit = self.ident() if self.eat("with") else None
            left = ("spawn", limit, self.block())
        elif tok.startswith("`"):
            parts = re.split(r"\$\{([^}]+)\}", self.take()[1:-1])
            left = ("literal", json.dumps(parts[0]))
            for i in range(1, len(parts), 2):
                part = Parser(parts[i]).expr()
                left = ("binary", "+", left, ("call", ("field", part, "to_string", False), [], []))
                if parts[i + 1]:
                    left = ("binary", "+", left, ("literal", json.dumps(parts[i + 1])))
        elif tok == "(":
            if self.words[self.pos + 2] == ":" or self.words[self.pos + 2 : self.pos + 4] == [")", "->"]:
                self.take()
                params = []
                while not self.eat(")"):
                    name = self.ident()
                    annotation = self.ty() if self.eat(":") else None
                    params.append((name, annotation))
                    if not self.eat(","):
                        self.take(")")
                        break
                self.take("->")
                result = self.ty() if self.word != "{" else None
                if self.eat("throws"):
                    self.ty()
                left = ("lambda", params, result, self.block())
            else:
                left = self.condition()
        elif tok == "[":
            self.take()
            values = []
            while not self.eat("]"):
                values.append(self.expr())
                if not self.eat(","):
                    self.take("]")
                    break
            left = ("list", values)
        elif tok == "{":
            if self.map_start():
                self.take()
                entries = []
                while not self.eat("}"):
                    key = self.expr()
                    self.take(":")
                    entries.append((key, self.expr()))
                    if not self.eat(","):
                        self.take("}")
                        break
                left = ("map", entries)
            else:
                left = self.block()
        elif tok[0].isdigit() or tok.startswith(('"', 'b"')) or tok in ("true", "false", "null"):
            left = ("literal", self.take())
        else:
            name = self.ident()
            if name in ("baml", "root") and self.words[self.pos + 2] == "." and self.eat("."):
                name += "." + self.ident()
                self.take(".")
                name += "." + self.ident()
            if self.word == "{" and name.split(".")[-1][0].isupper():
                left = ("new", name, self.fields())
            else:
                left = ("id", name)

        # A single ?. short-circuits the rest of this member/call chain.
        safe = False
        while True:
            op = self.word
            if (
                tok != "("
                and left[0] in ("if", "match", "block")
                and op in ("[", "(", "-")
                and self.lines[self.pos] > self.lines[self.pos - 1]
            ):
                return left
            if op in (".", "?."):
                self.take()
                safe = safe or op == "?."
                left = ("field", left, self.ident(), safe)
            elif op == "[":
                self.take()
                left = ("index", left, self.expr())
                self.take("]")
            elif op == "(" or (op == "<" and self.generic_call(left)):
                targs = self.types(">") if self.eat("<") else []
                self.take("(")
                args = []
                while not self.eat(")"):
                    key = None
                    if self.words[self.pos + 1] == "=":
                        key = self.ident()
                        self.take("=")
                    args.append((key, self.expr()))
                    if not self.eat(","):
                        self.take(")")
                        break
                left = ("call", left, args, targs)
            elif PRIORITY.get(op, 0) >= precedence:
                safe = False
                self.take()
                if op == "is":
                    left = ("is", left, self.type_atom())
                elif op in ("catch", "catch_all_panics"):
                    self.take("(")
                    error = self.ident()
                    context = self.ident() if self.eat(",") else None
                    self.take(")")
                    left = ("catch", left, error, self.arms(), context, op)
                else:
                    left = ("binary", op, left, self.expr(PRIORITY[op] + (op != "??")))
            else:
                return left

    def condition(self):
        self.take("(")
        x = self.expr()
        self.take(")")
        return x

    def generic_call(self, left):
        if left[0] not in ("id", "field"):
            return False
        depth = 1
        for i in range(self.pos + 1, len(self.words) - 1):
            tok = self.words[i]
            if tok == "<":
                depth += 1
            elif tok in (">", ">>"):
                depth -= len(tok)
                if depth <= 0:
                    return depth == 0 and self.words[i + 1] == "("
            elif tok not in (".", "[", "]", "?", "|", ",") and not tok.isidentifier():
                return False
        return False

    def map_start(self):
        # A key can be any expression, including a call or a concatenation.
        # Stop at a block, statement or binding before looking at nested fields.
        if self.words[self.pos + 1] == "}":
            return True
        for i in range(self.pos + 1, len(self.words)):
            tok = self.words[i]
            if tok == ":":
                return True
            if tok in (";", "{", "}", "let", "return", "throw", "=", "if", "match", "for", "while"):
                return False
        return False

    def fields(self):
        self.take("{")
        fields = []
        while not self.eat("}"):
            if self.eat("..."):
                fields.append((None, self.expr()))
            else:
                key = self.take()
                value = self.expr() if self.eat(":") else ("id", key)
                fields.append((key, value))
            if not self.eat(","):
                self.take("}")
                break
        return fields

    def arms(self):
        self.take("{")
        arms = []
        while not self.eat("}"):
            labels = []
            while True:
                if self.word.startswith(('"', 'b"')) or self.word[0].isdigit():
                    labels.append(self.take())
                elif self.eat("-"):
                    labels.append("-" + self.take())
                else:
                    if self.eat("let"):
                        labels.append("let " + self.ident())
                    else:
                        labels.append(self.type_atom())
                if not self.eat("|"):
                    break
            guard = self.expr() if self.eat("if") else None
            self.take("=>")
            if self.word in ("return", "break", "continue", "throw"):
                body = ("block", [self.statement()], None)
            else:
                body = self.block() if self.word == "{" else self.expr()
            arms.append((labels, guard, body))
            self.eat(",")
        return arms

    def binding(self):
        self.take("let")
        key = self.ident()
        annotation = self.ty() if self.eat(":") else None
        self.take("=")
        val = self.expr()
        other = self.block() if self.eat("else") else None
        return ("let", key, annotation, val, other)

    def assignment(self):
        val = self.expr()
        if self.word in ASSIGN:
            return ("assign", self.take(), val, self.expr())
        return ("eval", val)

    def statement(self):
        word = self.word
        if word == "let":
            return self.binding()
        if word in ("break", "continue"):
            return (self.take(),)
        if word in ("return", "throw"):
            self.take()
            return (word, self.expr() if self.word not in (";", "}", ",") else None)
        if self.eat("defer"):
            return ("defer", self.block())
        if self.eat("while"):
            return ("loop", None, self.condition(), None, self.block())
        if self.eat("for"):
            self.take("(")
            if self.word == "let" and self.words[self.pos + 2] == "in":
                self.take()
                key = self.ident()
                self.take("in")
                collection = self.expr()
                self.take(")")
                return ("for", key, collection, self.block())
            init = (
                self.binding()
                if self.word == "let"
                else (None if self.word == ";" else self.assignment())
            )
            self.take(";")
            test = self.expr() if self.word != ";" else None
            self.take(";")
            step = self.assignment() if self.word != ")" else None
            self.take(")")
            return ("loop", init, test, step, self.block())
        return self.assignment()

    def block(self):
        self.take("{")
        statements = []
        while not self.eat("}"):
            if self.eat(";"):
                continue
            notes = self.notes.get(self.pos)
            if notes:
                statements.append(("comments", notes))
            stmt = self.statement()
            if not self.eat(";") and self.word == "}" and stmt[0] == "eval":
                self.take()
                return ("block", statements, stmt[1])
            statements.append(stmt)
        return ("block", statements, None)


def parse(name, text):
    try:
        return Parser(text).module()
    except SyntaxError as err:
        raise SyntaxError(f"{name}:{err}") from None


if __name__ == "__main__":
    from collections import Counter

    counts = Counter()
    errors = []
    for file, text in sources():
        try:
            for decl in parse(file, text):
                counts[decl.kind] += 1
                counts["methods"] += len(decl.methods)
        except SyntaxError as err:
            errors.append(str(err))
    print(counts)
    for err in errors[:35]:
        print(err)
    print(f"{len(errors)} files with syntax errors")
    sys.exit(bool(errors))
