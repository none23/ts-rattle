"""Resolve source namespaces, named types and method owners before lowering bodies."""

from collections import defaultdict
from dataclasses import dataclass
from functools import cache
import re
from source import sources
from syntax import parse, Function

PRIMITIVES = {
    "bool",
    "int",
    "bigint",
    "string",
    "uint8array",
    "float",
    "void",
    "null",
    "unknown",
    "never",
    "T",
    "_",
}
PATH = re.compile(r'"[^"]*"|\b(?:root\.\w+\.|baml\.\w+\.)?[A-Za-z_]\w*')


def split(ty, sep="|"):
    depth = start = 0
    for i, c in enumerate(ty):
        if c in "(<":
            depth += 1
        elif c in ")>":
            if c == ">" and i and ty[i - 1] == "-":
                continue
            depth -= 1
        elif c == sep and not depth:
            yield ty[start:i]
            start = i + 1
    yield ty[start:]


def element(ty):
    assert ty.endswith("[]"), ty
    return ungroup(ty[:-2])


def ungroup(ty):
    if ty.startswith("(") and ty.endswith(")") and "->" not in ty:
        return ty[1:-1]
    return ty


def group(ty):
    return f"({ty})" if "|" in ty and len(list(split(ty))) > 1 else ty


def optional(ty):
    if ty.endswith("?") or ty in ("null", "never", "void"):
        return ty
    return group(ty) + "?"


def bare(ty):
    return ungroup(ty[:-1]) if ty.endswith("?") else ungroup(ty)


@cache
def union(*types):
    members = []
    nullable = False
    for ty in types:
        for member in split(ungroup(ty)):
            nullable |= member == "null" or member.endswith("?")
            if member in ("null", "never"):
                continue
            for item in split(bare(member)):
                if item not in members:
                    members.append(item)
    if not members:
        return "null" if nullable else "never"
    ty = "|".join(sorted(members))
    return optional(ty) if nullable else ty


@dataclass
class Signature:
    path: str
    ns: str
    owner: str
    interface: str
    name: str
    args: list
    result: str
    fn: Function

    @property
    def key(self):
        return self.owner + "." + self.name if self.owner else self.ns + "." + self.name

    @property
    def location(self):
        return f"{self.path}:{self.fn.line}"


class Catalog:
    def __init__(self):
        self.files = {}
        self.classes = {}
        self.enums = {}
        self.faces = defaultdict(dict)
        self.impls = defaultdict(list)
        self.aliases = {}
        self.consts = {}
        self.functions = {}
        self.methods = defaultdict(dict)
        self.index = []
        self.definition = {}
        for path, text in sources():
            ns = path.split("/")[0].removeprefix("ns_")
            # Rattle has no regex accelerator. Always select the compiler's
            # complete NFA execution path after the normal Go pattern parser.
            if path == "ns_go_regex/matcher.baml":
                text = text.replace("fast: baml.regex.Regex?, ", "")
                text = text.replace("fast: null, ", "")
                text = re.sub(
                    r"    let translated = lower.*?\n    Compiled .*?\n",
                    "    Compiled { valid: true, machine: compile(ast, unicode) }\n",
                    text,
                    flags=re.S,
                )
                text = re.sub(r"    let fast = compiled.fast;.*?\n", "", text)
            decls = parse(path, text)
            self.files[path] = (ns, decls)
            for decl in decls:
                sym = ns + "." + decl.name
                if decl.kind != "implement":
                    self.definition[sym] = path
                if decl.kind == "class":
                    self.classes[sym] = decl.data
                elif decl.kind == "interface":
                    self.faces[sym] = {}
                elif decl.kind == "enum":
                    self.enums[sym] = decl.data
                elif decl.kind == "type":
                    self.aliases[sym] = decl.data
                elif decl.kind == "const":
                    self.consts[sym] = decl.data

        for path, (ns, decls) in self.files.items():
            for decl in decls:
                owner = face = ""
                if decl.kind == "class":
                    owner = ns + "." + decl.name
                    self.classes[owner] = {k: self.type(ns, v) for k, v in decl.data.items()}
                if decl.kind == "interface":
                    owner = face = ns + "." + decl.name
                if decl.kind == "implement":
                    face = self.type(ns, decl.name)
                    owner = self.type(ns, decl.data)
                    self.impls[face].append(owner)
                for fn in decl.methods if decl.kind != "function" else [decl.data]:
                    args = [(name, self.type(ns, ty), d) for name, ty, d in fn.params]
                    sig = Signature(path, ns, owner, face, fn.name, args, self.type(ns, fn.result), fn)
                    if decl.kind == "interface":
                        self.faces[face][fn.name] = sig
                        if fn.body is None:
                            continue
                    if owner:
                        self.methods[owner].setdefault(fn.name, []).append(sig)
                    else:
                        assert sig.key not in self.functions, sig.key
                        self.functions[sig.key] = sig
                    self.index.append(sig)

    @cache
    def type(self, ns, ty):
        def resolve(m):
            term = m[0]
            if term.startswith('"'):
                return "string"
            if term in PRIMITIVES or term == "map" or term.startswith("baml."):
                return term
            name = term[5:] if term.startswith("root.") else ns + "." + term
            if name in self.aliases:
                return group(self.type(name.split(".")[0], self.aliases[name]))
            return name

        normalized = PATH.sub(resolve, ty)
        if "->" in normalized:
            return normalized
        return self.normalize(normalized)

    @cache
    def normalize(self, ty):
        ty = ungroup(ty)
        parts = list(split(ty))
        if len(parts) > 1:
            return union(*(self.normalize(p) for p in parts))
        if ty.endswith("?"):
            return optional(self.normalize(ty[:-1]))
        if ty.endswith("[]"):
            return group(self.normalize(ty[:-2])) + "[]"
        if "<" in ty:
            name, args = ty[:-1].split("<", 1)
            args = [self.normalize(p) for p in split(args, ",")]
            if name == "baml.future.Future":
                args = args[:1]
            return name + "<" + ",".join(args) + ">"
        return ty


if __name__ == "__main__":
    from collections import Counter

    c = Catalog()
    print(len(c.classes), "classes", len(c.faces), "interfaces", len(c.index), "bodies")
    print("unknown owners", set(c.methods) - set(c.classes) - set(c.faces))
    print("missing impls", [(k, len(v)) for k, v in c.faces.items() if k not in c.impls][:25])
    duplicates = [
        (owner, k, [s.interface for s in sigs])
        for owner, ms in c.methods.items()
        for k, sigs in ms.items()
        if len(sigs) > 1
    ]
    print("duplicate methods", len(duplicates), duplicates[:8])
    alltypes = Counter(ty for sig in c.index for ty in [sig.result] + [a[1] for a in sig.args])
    alltypes.update(ty for fields in c.classes.values() for ty in fields.values())
    tokens = set(tok for ty in alltypes for tok in re.findall(r"[\w.]+", ty))
    print("other", sorted(tokens - set(c.classes) - set(c.faces) - set(c.enums) - PRIMITIVES))
    print("function types", [x for x in alltypes if "->" in x])
    print(
        "unions",
        len([x for x in alltypes if "|" in x]),
        "collections",
        len([x for x in alltypes if "[]" in x or "<" in x]),
    )
    print("types", alltypes.most_common(20))
