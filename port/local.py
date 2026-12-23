"""Finds the objects that never leave the block that makes them.

The port allocates every object of a class on a heap that nothing frees. Many live only as
long as one call: a traversal, a lookup, a list of what is still to do. `keep` proves this from
the generated text and gives such an object a place in a second stack instead, which the
block releases (`Locals` in src/runtime.rt).

The proof reads each place where the name of the object occurs. Every one must read or
write a field, call a method of a list or a map, or pass the object to a parameter for which the
same holds. Anything else counts as leaving, so a form that this file doesn't know costs
time but no correctness."""

import re

FUNCTION = re.compile(r"^pub (?:unsafe )?fn (\w+)(?:<[^\n(]*>)?\(([^\n]*?)\)(?: -> [^\n]*?)? \{", re.M)
MACRO = re.compile(r"^macro_rules! (early_\w+) \{ \(([^\n]*?)\) => \{ 'early: \{$", re.M)
CLASS = r"((?:\w+::)*[A-Z]\w*) \{"
LIST = r"(?:crate::)?(list_to_push|list_for|new_list|new_map|list)(?:::<[^=;\n]*?>)?\("
# Methods of lists and maps that keep neither the receiver nor a list they are given.
METHODS = {
    "push", "pop", "item", "at", "length", "walk", "identity_index", "clear", "expect", "replace",
    "remove_at", "concat", "slice", "lookup", "insert", "has", "delete", "keys", "values",
}  # fmt: skip
READS = {"concat"}
# Functions of the runtime that only read a list.
RUNTIME = {"crate::taken", "crate::join_bytes", "join_bytes", "crate::hash_types", "crate::hash_types_and_last", "crate::hash_declarations"}
METHOD = re.compile(r"\.(\w+)\(")
OPENS, CLOSES = "([{", ")]}"
PRESENT = re.compile(r" \{ Some\((_value\d+)\) => \1, None => ")
ALIAS = re.compile(r"let (?:mut )?(\w+)(?:: [^=;\n]+)? = $")
# A list of what a map holds, and the start of the statement that makes it.
HELD = re.compile(r"^(?:let (\w+)(: [^=;\n]+)? = |for (\w+) in )([^;\n]*?)\.(keys|values)\(\)(;|\.walk\(\) \{)$", re.M)


def blank(text):
    """The text with nothing in its comments and literals, at the same positions."""
    rule = r"//[^\n]*|b?\"(?:\\.|[^\"\\])*\"|b?'(?:\\.[^']*|[^\\'\n])'"
    return re.sub(rule, lambda m: "'" + " " * (len(m[0]) - 2) + "'", text, flags=re.S)


def closing(text, start):
    """Where the bracket at start closes."""
    depth = 0
    for m in re.compile(r"[()\[\]{}]").finditer(text, start):
        depth += 1 if m[0] in OPENS else -1
        if not depth:
            return m.start()
    raise ValueError("unbalanced text")


def fields(text):
    """The parts between the outer commas."""
    depth, start, out = 0, 0, []
    for m in re.finditer(r"->|[()\[\]{}<>,]", text):
        if m[0] == "->":
            continue
        if m[0] == ",":
            if not depth:
                out.append(text[start : m.start()])
                start = m.end()
        else:
            depth += 1 if m[0] in "([{<" else -1
    return [part.strip() for part in [*out, text[start:]] if part.strip()]


class Function:
    def __init__(self, text, start, end, params):
        self.body = text[start:end]
        self.start = start
        self.params = params
        self.words = None
        self.closures = None

    def uses(self, name):
        """Where a name occurs."""
        if self.words is None:
            self.words = {}
            for m in re.finditer(r"(?<![\w.:$])[a-z_]\w*", self.body):
                self.words.setdefault(m[0], []).append(m.start())
        return self.words.get(name, ())

    def closure(self, at):
        """The innermost closure around a position. It may outlive the call unless it runs at once."""
        if self.closures is None:
            self.closures = []
            for m in re.finditer(r"\|\||\|", self.body):
                before = self.body[: m.start()].rstrip()
                word = re.search(r"\w+$", before)
                if before[-1:] in ")]}'?" or word and word[0] not in ("return", "move", "in", "else", "break"):
                    continue  # An operator follows its left operand.
                end = self.after(m.start())
                if not self.body.startswith(")()", end):
                    self.closures.append((m.start(), end))
        return max((a for a, b in self.closures if a <= at < b), default=None)

    def after(self, start):
        """Where the expression around a position ends at the latest."""
        depth = 0
        for m in re.compile(r"[()\[\]{};]").finditer(self.body, start):
            if m[0] == ";":
                if not depth:
                    return m.start()
            elif m[0] in OPENS:
                depth += 1
            elif not depth:
                return m.start()
            else:
                depth -= 1
        return len(self.body)


class Proof:
    def __init__(self, texts, macros):
        self.functions = {}
        self.leaving = set()
        self.guesses = {}
        for name, text in texts.items():
            scope = name.split("/")[0].removesuffix(".rt")
            for m in FUNCTION.finditer(text):
                params = [re.match(r"(?:mut )?(\w+):", part)[1] for part in fields(m[2])]
                self.add(f"{scope}::{m[1]}", Function(text, m.end(), closing(text, m.end() - 1), params))
        for m in MACRO.finditer(macros):
            params = re.findall(r"\$(\w+):expr", m[2])
            start = macros.index("{", m.end() - 1)
            function = Function(macros, start + 1, closing(macros, start), params)
            # It first gives its arguments their names.
            for param in params:
                function.body = function.body.replace(f"= ${param};", ";")
            self.add(m[1] + "!", function)

    def add(self, key, function):
        if key in self.functions:
            raise ValueError("two functions named " + key)
        self.functions[key] = function

    def leaves(self, key, index):
        """Whether a function may keep the object that it gets as an argument."""
        place = key, index
        if key in RUNTIME:
            return False
        if place in self.leaving:
            return True
        if place not in self.guesses:
            # Recursion assumes that it doesn't. `settle` repeats the search if that was wrong.
            self.guesses[place] = False
            function = self.functions.get(key)
            if not function or index >= len(function.params) or self.escapes(function, function.params[index]):
                self.leaving.add(place)
                return True
        return False

    def escapes(self, function, name, start=0):
        home = function.closure(start) if start else None
        for at in function.uses(name):
            if at >= start and (
                function.closure(at) != home or self.leaves_at(function, at, at + len(name))
            ):
                return True
        return False

    def leaves_at(self, function, start, end):
        body = function.body
        if re.match(r": ?[^:]", body[end : end + 3]):
            # The name of a field, or a parameter that the start of a macro binds.
            return False
        if body[:start].endswith("put!("):
            return not body.startswith(",", end)
        # Take in what only passes the object on.
        while True:
            before = body[max(0, start - 200) : start]
            if body.startswith(").unwrap()", end) and before.endswith("("):
                start, end = start - 1, end + len(").unwrap()")
                continue
            wrapper = re.search(r"(?<![\w.:])(?:Some|pack|unpack(?:::<Id<[\w:]+>>)?)\($", before)
            if wrapper and body.startswith(")", end):
                start, end = start - len(wrapper[0]), end + 1
                continue
            # What `??` makes of it.
            if before.endswith("match ") and PRESENT.match(body, end):
                start, end = start - len("match "), closing(body, end + 1) + 1
                continue
            break
        alias = ALIAS.search(before)
        if alias and body.startswith(";", end):
            return self.escapes(function, alias[1], end)
        if body.startswith((".get().", ".tag.get()"), end):
            return False
        if body.startswith((").is_none()", ").is_some()"), end):
            return False
        if body.startswith((" == ", " != "), end) or body[:start].endswith((" == ", " != ")):
            return False
        method = METHOD.match(body, end)
        if method:
            return method[1] not in METHODS
        return self.argument(function, start, end)

    def argument(self, function, start, end):
        """Whether the object leaves by the call that has the text there as an argument."""
        body = function.body
        if body[end : end + 1] not in (",", ")"):
            return True
        index = depth = 0
        for at in range(start - 1, -1, -1):
            letter = body[at]
            if letter in CLOSES:
                depth += 1
            elif letter in OPENS:
                if not depth:
                    break
                depth -= 1
            elif letter == "," and not depth:
                index += 1
            elif letter == ";" and not depth:
                return True
        else:
            return True
        if letter != "(" or body[at + 1 : start].rstrip(" ")[-1:] not in ("", ","):
            return True
        called = re.search(r"(\.?)((?:\w+::)*\w+!?)$", body[max(0, at - 200) : at])
        if not called:
            return True
        if called[1]:
            return called[2] not in READS
        return self.leaves(called[2], index)

    def settle(self, ask):
        """Ask until no answer rests on a guess that turned out wrong."""
        while True:
            known = len(self.leaving)
            self.guesses = {}
            answer = ask()
            if len(self.leaving) == known:
                return answer

    def found(self, texts):
        """The edits that move objects, for each text."""
        edits = {}
        for key, function in self.functions.items():
            if key.endswith("!"):
                continue
            body = function.body
            rows = []
            for m in re.finditer(r"let (\w+)(: [^=;\n]+)? = ", body):
                made = re.compile(
                    rf"alloc\({CLASS}|{LIST}"
                ).match(body, m.end())
                if not made:
                    continue
                open_ = m.end() + made[0].index("(")
                close = closing(body, open_)
                if body[close + 1] == ";" and not self.escapes(function, m[1], close):
                    rows.append((m.start(), m.end(), close, m[1], made[2]))
            for m in re.finditer(rf"(?<=[(, ])(pack\()?(?:alloc\({CLASS}|{LIST})", body):
                close = closing(body, m.end() - 1) + (0 if m[3] else 1)
                end = close + 1 if m[1] else close
                if not m[3] and body[close] != ")":
                    continue
                start = m.start()
                if body[:start].endswith("Some(") and body[end + 1] == ")":
                    start, end = start - 5, end + 1
                if not self.argument(function, start, end + 1):
                    rows.append((None, m.start() + len(m[1] or ""), close, None, m[3]))
            for m in HELD.finditer(body):
                if m[1] and m[6] == ";" and not self.escapes(function, m[1], m.end() - 1):
                    rows.append((m.start(), m.start(4), m.end(4), m[1], m[5]))
                elif m[3] and m[6] != ";":
                    rows.append((m.start(), m.start(4), m.end(4), m[3], m[5]))
            edits[key] = rows
        return edits


def keep(texts, macros):
    """The texts with every such object moved, and how many there were."""
    plain = {name: blank(text) for name, text in texts.items()}
    proof = Proof(plain, blank(macros))
    found = proof.settle(lambda: proof.found(plain))
    count = 0
    changed = {}
    for name, text in texts.items():
        scope = name.split("/")[0].removesuffix(".rt")
        edits = []
        items = []
        for m in FUNCTION.finditer(plain[name]):
            for start, value, close, local, kind in found[f"{scope}::{m[1]}"]:
                count += 1
                value, close = value + m.end(), close + m.end()
                frame = "crate::locals()"
                if local:
                    start, frame = start + m.end(), f"_{local}_frame"
                    edits.append((start, start, f"let {frame} = crate::locals();\n"))
                    if kind in ("keys", "values"):
                        edits.append((value, value, f"{frame}.{kind}("))
                        edits.append((close, close + len(f".{kind}()"), ")"))
                        continue
                    if kind == "list":
                        items.append((value, close))
                    if not kind:
                        # What makes the fields may use the second stack too, so its place comes first.
                        edits.append((value, value + len("alloc("), f"{frame}.place();\ncrate::init({local}, "))
                        continue
                open_ = text.index("(", value)
                types = re.match(r"(?:crate::)?\w+(::<.*>)?$", text[value:open_])[1] or ""
                method = {None: "hold", "new_map": "map", "list": "items", "list_for": "list_for"}.get(kind, "list")
                edits.append((value, open_, f"{frame}.{method}{types}"))
        for start, end, new in sorted(edits, reverse=True):
            if not new.startswith("crate::locals()") or not any(a < start < b for a, b in items):
                text = text[:start] + new + text[end:]
        changed[name] = text
    return changed, count
