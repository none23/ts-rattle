"""Rebuild the standalone compiler source. No BAML toolchain or runtime is linked."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
import re
import sys
import subprocess

from local import keep
from emit import (
    FIRST,
    ORDER,
    Expr,
    LITERALS,
    Lower,
    Port,
    MAPPERS,
    PLACES,
    RARE,
    SMALL,
    ROOT,
    bare,
    element,
    fn_name,
    path,
    parts,
    pretty,
    rust,
    split,
    translate,
)

SRC = ROOT / "src"
GENERATED = {}
ENTRIES = [
    "compile",
    "compiler_request",
    "fixture_assertions",
    "command_serve",
    "watch_serve",
    "native_api_serve",
    "native_api_command_serve",
    "native_api_flags",
    "language_server_serve",
]


def write(name, body):
    GENERATED[name] = body.rstrip() + "\n"


def save():
    """Write the files that changed, after moving short-lived objects to the second stack."""
    units = {name: text for name, text in GENERATED.items() if "/unit_" in name}
    moved, count = keep(units, GENERATED["early.rt"])
    # A list that gets room right after it is made can have it from the start.
    roomy = re.compile(r"let (\w+)(: [^;=\n]+)? = (?:new_list|list_to_push)::<([^\n]+)>\(\);\n\1\.expect\(([^\n]*)\);")
    for name, text in (units | moved).items():
        moved[name] = roomy.sub(r"let \1\2 = crate::list_for::<\3>(\4);", text)
    for name, text in (GENERATED | moved).items():
        f = SRC / name
        f.parent.mkdir(parents=True, exist_ok=True)
        if not f.exists() or f.read_text() != text:
            f.write_text(text)
    for f in SRC.glob("*/unit_*.rt"):
        if str(f.relative_to(SRC)) not in GENERATED:
            f.unlink()
    print(count, "places make a local object")


def dispatch(p, sig):
    c = p.c
    args = [f"{rust(k)}: {p.rt(t)}" for k, t, _ in sig.args]
    name = fn_name(sig)
    # With one or two classes to choose from, the choice costs less than the call.
    few = "#[inline(always)]\n" if len(c.impls[sig.owner]) < 3 else ""
    out = [f"{few}pub fn {name}({', '.join(args)}) -> {p.rt(sig.result)} {{", "match self_.tag.get() {"]
    for owner in c.impls[sig.owner]:
        options = [item for item in c.methods[owner].get(sig.name, []) if item.interface == sig.owner]
        if not options and sig.fn.body:
            continue
        if len(options) != 1:
            raise ValueError(f"No unique method {sig.owner}.{sig.name} on {owner}")
        impl = options[0]
        p.called[sig.key].add(impl.key)
        args = ["unpack(self_)"] + [rust(k) for k, _, _ in sig.args[1:]]
        callee = rust(impl.ns) + "::" + fn_name(impl)
        call = f"{callee}({', '.join(args)})"
        if impl.result != sig.result:
            call = Lower(p, sig).cast(Expr(impl.result, call), sig.result).code
        out.append(f"<{path(owner)} as Stored>::TAG => {call},")
    out.append(f'_ => unreachable!("invalid receiver for {sig.key}"),')
    return "\n".join(out + ["}", "}"])


def schema(p, sym):
    if sym == "checker.TypeMapper":
        return "pub use crate::TypeMapper;"
    fields = {name: ty for name, ty in p.c.classes[sym].items() if (sym, name) not in PLACES}
    title = rust(sym.split(".")[-1])

    def struct(title, names, derived="Clone, Copy"):
        out = [f"#[derive({derived})]", f"pub struct {title} {{"]
        if sym in FIRST or sym in ORDER:
            out.insert(0, "#[repr(C)]")
        for name in names:
            ty = path(fields[name]) if FIRST.get(sym) == name else p.rt(fields[name])
            small = p.stored(sym, name)
            if (sym, name) in SMALL:
                ty = "Small"
            out.append(f"pub {rust(name)}: {ty.replace('i64', small) if small else ty},")
        return out

    rare = RARE.get(sym, ())
    first = ORDER.get(sym, "").split()
    names = [*first, *(name for name in fields if name not in first)]
    out = struct(title, [name for name in names if name not in rare])
    if rare:
        out.append(f"pub rare: Option<Id<{path(sym)}Rare>>,")
        out += ["}", *struct(title + "Rare", [n for n in fields if n in rare], "Clone, Copy, Default")]
    out.append("}")
    return "\n".join(out)


def enumeration(p, sym):
    values = p.c.enums[sym]
    name = rust(sym.split(".")[-1])
    out = ["#[derive(Clone, Copy, PartialEq, Eq)]", f"pub enum {name} {{"]
    out.extend(f"{rust(k)}," for k in values)
    out += ["}"]
    if sym in p.packed_enums:
        tag = 110000 + sorted(p.c.enums).index(sym)
        out += [
            f"impl Pack for {name} {{",
            f"const KIND: u32 = {tag};",
            "#[inline(always)] fn variant(self) -> Variant { tagged(Self::KIND, self as u32) }",
            "fn from_variant(value: Variant) -> Self { match enum_bits(value) {",
        ]
        out.extend(f"{i} => Self::{rust(k)}," for i, k in enumerate(values))
        out += ["_ => unreachable!(),", "} }", "}"]
    if (sym, "to_string") in p.intrinsics:
        out += [f"impl Show for {name} {{", "fn show(self) -> Text { match self {"]
        out.extend(f"{name}::{rust(k)} => " + LITERALS.text(f'"{k}"') + "," for k in values)
        out += ["} }", "}"]
    return "\n".join(out)


def compiler(p):
    modules = defaultdict(list)
    generics = defaultdict(list)
    for (key, t), (sig, stem) in p.generics.items():
        generics[id(sig.fn)].append(t)
    done = set()
    for file, (ns, decls) in p.c.files.items():
        parts = []
        if ns == "identity":
            continue
        for decl in decls:
            sym = ns + "." + decl.name
            items = []
            if decl.kind == "class":
                items.append(schema(p, sym))
            if decl.kind == "enum":
                items.append(enumeration(p, sym))
            if decl.kind == "interface":
                for name, sig in p.c.faces[sym].items():
                    if (sym, name) in p.used_ifaces and sig.fn.body is None:
                        items.append(dispatch(p, sig))
            functions = decl.methods if decl.kind != "function" else [decl.data]
            for fn in functions:
                if fn.body is not None:
                    for t in generics[id(fn)] if fn.generic else [""]:
                        items.append(p.functions[id(fn), t])
                        done.add((id(fn), t))
            if items:
                parts.extend("//" + x.lstrip("/") for x in decl.comments)
                parts.append("\n\n".join(items))
        if not parts:
            continue
        folder = rust(ns)
        name = "unit_" + re.sub("[^a-zA-Z0-9_]", "_", Path(file).stem)
        if name in modules[folder]:
            raise ValueError(f"Ambiguous module name for {file}")
        modules[folder].append(name)
        write(
            folder + "/" + name + ".rt", f"// Ported from {file}\nuse crate::*;\n\n" + "\n".join(parts)
        )
    if len(done) != len(p.functions):
        raise ValueError("Dropped functions during module assembly")
    for ns, items in modules.items():
        write(ns + ".rt", "\n".join(f"mod {i};\npub use self::{i}::*;" for i in items))
    write(
        "main.rt",
        """#[macro_use]
mod runtime;
pub use runtime::*;
#[macro_use]
mod early;
mod tags;
mod entry;
mod equality;
mod driver;
mod native;

#[unconfined]
fn main() { driver::run(); }

""" + "\n".join(f"pub mod {ns};" for ns in modules),
    )
    return modules


def early(p):
    """Write the starts of functions that callers copy."""
    write("early.rt", "\n".join(p.early[k] for k in sorted(p.early)))


def stores(p):
    """Number the classes and collections that can stand behind a union."""
    first = [path(t) for t in MAPPERS]
    rows = first + sorted(path(t) for t in p.c.classes if path(t) not in first)
    code = ["use crate::*;"]
    for tag, t in enumerate(rows + sorted(p.stores), 1):
        if t.startswith(("List<", "Map<")):
            t = ("Array<" if t[0] == "L" else "Table<") + t.split("<", 1)[1]
        code.append(f"impl Stored for {t} {{ const TAG: u32 = {tag}; }}")
    code.append("impl Stored for Big { const TAG: u32 = 100009; }")
    write("tags.rt", "\n".join(code))
    (SRC / "literals.bin").write_bytes(LITERALS.image)
    print(len(LITERALS.known), "literals,", len(LITERALS.image), "bytes")


def equality(p):
    """Follow only data reachable from a structural comparison."""
    seen = set()
    dynamic = set()
    out = ["use crate::*;"]
    reader = Lower(p, next(iter(p.c.index)))

    def visit(ty):
        t = p.only.get(bare(ty), bare(ty))
        if t in seen or t in ("null", "bigint", "uint8array"):
            return
        seen.add(t)
        if p.dynamic(t):
            for item in split(t):
                if item in p.c.classes:
                    dynamic.add(item)
                visit(item)
        elif t.endswith("[]"):
            visit(element(t))
        elif t.startswith("map<"):
            visit(parts(t)[1])
        else:
            lines = [
                f"impl Equivalent for {p.rt(t)} {{",
                "fn equivalent(self, other: Self, seen: &mut Compared) -> bool {",
            ]
            if t in p.c.classes:
                if t not in p.values:
                    lines.append(
                        "if self == other || !seen.insert((<Self as Pack>::KIND, self.slot(), other.slot())) { return true; }"
                    )
                for key, field in p.c.classes[t].items():
                    visit(field)
                    left, right = (reader.field(Expr(t, code), key).code for code in ("self", "other"))
                    lines.append(f"if !({left}).equivalent({right}, seen) {{ return false; }}")
                lines.append("true")
            else:
                lines.append("self == other")
            out.extend(lines + ["}", "}"])

    for t in sorted(p.compared):
        visit(t)
    out.extend(
        [
            "impl Equivalent for Variant {",
            "fn equivalent(self, other: Self, seen: &mut Compared) -> bool {",
            "if self.tag != other.tag { return false; }",
            "match self.tag.get() {",
        ]
    )
    for t in ["uint8array", "bigint", "float", *sorted(dynamic)]:
        out.append(
            f"<{p.packed(t)} as Pack>::KIND => unpack::<{p.packed(t)}>(self).equivalent(unpack(other), seen),"
        )
    out.extend(["_ => self == other,", "}", "}", "}"])
    write("equality.rt", "\n".join(out))


def records(p, types, read):
    done = set()
    out = []

    def visit(ty):
        if ty in done:
            return
        done.add(ty)
        if ty.endswith("?"):
            visit(bare(ty))
        elif ty.endswith("[]"):
            p.rt(ty)
            visit(element(ty))
        elif ty.startswith("map<"):
            p.rt(ty)
            for item in parts(ty):
                visit(item)
        elif ty in p.c.enums and not read:
            out.extend(
                [
                    f"impl ToJson for {path(ty)} {{",
                    "fn to_json(self) -> Json {",
                    "let name = match self {",
                ]
            )
            for item in p.c.enums[ty]:
                out.append(f'Self::{rust(item)} => "{item}",')
            out.extend(["};", "Json::String(name.to_string())", "}", "}"])
        elif ty in p.c.classes:
            fields = p.c.classes[ty]
            if read:
                out.extend(
                    [
                        f"impl FromJson for Id<{path(ty)}> {{",
                        "fn from_json(value: &Json) -> Res<Self> {",
                        "value.check_object()?;",
                        "Ok(alloc(" + path(ty) + " {",
                    ]
                )
                for key, ty2 in fields.items():
                    out.append(f'{rust(key)}: FromJson::from_json(value.field("{key}"))?,')
                out.extend(["}))", "}", "}"])
            else:
                out.extend(
                    [
                        f"impl ToJson for Id<{path(ty)}> {{",
                        "fn to_json(self) -> Json {",
                        "let value = self.get();",
                        "Json::Object(vec![",
                    ]
                )
                for key in fields:
                    out.append(f'("{key}".to_string(), value.{rust(key)}.to_json()),')
                out.extend(["])", "}", "}"])
            for ty2 in fields.values():
                visit(ty2)
        elif ty not in (
            "string",
            "int",
            "bigint",
            "float",
            "bool",
            "uint8array",
            "void",
            "baml.panics.Panic",
            "baml.panics.UserPanic",
        ):
            raise ValueError("JSON " + ty)

    for ty in sorted(types):
        visit(ty)
    return "\n".join(out)


def entry(p, extra):
    entries = [*("cli." + key for key in ENTRIES), *extra]
    names = ", ".join(f'"{p.c.functions[entry].name}"' for entry in entries)
    dispatch = [
        f"pub const NAMES: &[&str] = &[{names}];",
        "pub fn run(entry: &str, input: &Json) -> Res<Json> {",
        "match entry {",
    ]
    for entry in entries:
        sig = p.c.functions[entry]
        key = sig.name
        call = []
        dispatch.append(f'"{key}" => {{')
        lower = Lower(p, sig)
        for name, t, default in sig.args:
            p.json_in.add(t)
            read = f'FromJson::from_json(input.field("{name}"))?'
            if default:
                read = f'if input.has("{name}") {{ {read} }} else {{ {lower.value(default,t)} }}'
            dispatch.append(f"let {rust(name)}: {p.rt(t)} = {read};")
            call.append(rust(name))
        dispatch.extend([f"Ok({path(entry)}({', '.join(call)}).to_json())", "},"])
        p.json_out.add(sig.result)
    dispatch.extend(['_ => Err(error(Reason::InvalidArgument,"unknown compiler entry")),', "}", "}"])
    write(
        "entry.rt",
        "use crate::*;\n"
        + records(p, p.json_in, True)
        + "\n"
        + records(p, p.json_out, False)
        + "\n"
        + "\n".join(dispatch),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-format", action="store_true", help="Skip rustfmt for development builds")
    parser.add_argument(
        "--entry", action="append", default=[], help="Additional qualified test entry point"
    )
    args = parser.parse_args()
    p = translate()
    if p.unhandled:
        print((ROOT / "target/issues.txt").read_text()[:3000])
        sys.exit(1)
    modules = compiler(p)
    entry(p, args.entry)
    equality(p)
    stores(p)
    early(p)
    save()
    if not args.no_format:
        command = ["rustfmt", "--edition=2024", "--config", "max_width=120,skip_children=true"]
        files = [SRC / name for name in GENERATED]
        parts = [files[start : start + 100] for start in range(0, len(files), 100)]
        with ThreadPoolExecutor() as pool:
            list(pool.map(lambda part: subprocess.run([*command, *part], check=True), parts))
    print(len(modules), "namespaces,", len(p.used_ifaces), "interface methods")
    print("input", sorted(p.json_in), "output", sorted(p.json_out))


if __name__ == "__main__":
    main()
