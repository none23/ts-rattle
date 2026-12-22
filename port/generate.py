"""Rebuild the standalone compiler source. No BAML toolchain or runtime is linked."""

import argparse
from collections import defaultdict
from pathlib import Path
import json
import re
import sys
import subprocess

from emit import (
    Expr,
    Lower,
    Port,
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
GENERATED = []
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
    f = SRC / name
    GENERATED.append(f)
    f.parent.mkdir(parents=True, exist_ok=True)
    text = body.rstrip() + "\n"
    if not f.exists() or f.read_text() != text:
        f.write_text(text)


def dispatch(p, sig):
    c = p.c
    args = ["h: &Heap"] + [f"{rust(k)}: {p.rt(t)}" for k, t, _ in sig.args]
    name = fn_name(sig)
    out = [f"pub fn {name}({', '.join(args)}) -> Res<{p.rt(sig.result)}> {{", "match self_.tag.get() {"]
    for owner in c.impls[sig.owner]:
        options = [item for item in c.methods[owner].get(sig.name, []) if item.interface == sig.owner]
        if not options and sig.fn.body:
            continue
        if len(options) != 1:
            raise ValueError(f"No unique method {sig.owner}.{sig.name} on {owner}")
        impl = options[0]
        p.called[sig.key].add(impl.key)
        args = ["h", "unpack(self_)"] + [rust(k) for k, _, _ in sig.args[1:]]
        callee = rust(impl.ns) + "::" + fn_name(impl)
        call = f"{callee}({', '.join(args)})"
        if impl.result != sig.result:
            converted = Lower(p, sig).cast(Expr(impl.result, call + "?"), sig.result)
            call = "Ok(" + converted.code + ")"
        out.append(f"<{path(owner)} as Stored>::TAG => {call},")
    out.append(f'_ => unreachable!("invalid receiver for {sig.key}"),')
    return "\n".join(out + ["}", "}"])


def schema(p, sym):
    fields = p.c.classes[sym]
    out = ["#[derive(Clone, Copy)]", "pub struct " + rust(sym.split(".")[-1]) + " {"]
    for name, ty in fields.items():
        out.append(f"pub {rust(name)}: {p.rt(ty)},")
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
            "fn bits(self) -> u64 { self as u64 }",
            "fn from_bits(bits: u64) -> Self { match bits {",
        ]
        out.extend(f"{i} => Self::{rust(k)}," for i, k in enumerate(values))
        out += ["_ => unreachable!(),", "} }", "}"]
    if (sym, "to_string") in p.intrinsics:
        out += [f"impl Show for {name} {{", "fn show(self, h: &Heap) -> Text { h.text(match self {"]
        out.extend(f'{name}::{rust(k)} => "{k}",' for k in values)
        out += ["}) }", "}"]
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
mod heap;
pub use heap::Pools;
mod entry;
mod equality;
mod driver;

#[unconfined]
fn main() { driver::run(); }

""" + "\n".join(f"pub mod {ns};" for ns in modules),
    )
    return modules


def stores(p):
    rows = sorted(path(t) for t in p.c.classes)
    buckets = (
        rows
        + sorted(p.stores | {"Vec<i64>", "Vec<Text>", "Vec<u8>", "Task<()>", "Vec<DirItem>"})
        + ["Big"]
    )
    code = ["use crate::*;"]
    # Backing already requires droppable cells. Deriving another bound for
    # each cell overflows Rattle's per-function limit in the heap destructor.
    top = ["#[derive_where(Drop)]", "pub struct Pools<S: Backing> {"]
    init = ["impl<S: Backing> Pools<S> {", "pub fn new() -> Self {", "Self {"]

    def access(field):
        return (
            "match &h.inner {"
            f"Storage::Local(p) => Slot::Local(&p.{field}),"
            f"Storage::Shared(p) => Slot::Shared(&p.{field}),"
            "}"
        )

    code.append("impl Heap {")
    for key, ty, value in [
        ("strings", "Interner", "Interner::new()"),
        ("wide", "Vec<Wide>", "Vec::new()"),
        ("files", "Files", "Vec::new()"),
        ("permits", "Permits", "Vec::new()"),
        ("js_case_data", "Option<text::JSCaseTables>", "None"),
    ]:
        top.append(f"{key}: S::Cell<{ty}>,")
        init.append(f"{key}: S::new_cell({value}),")
        code.append(f"pub fn {key}(&self) -> Slot<'_, {ty}> {{ let h = self; {access(key)} }}")
    code.append("}")
    # Reserve each source type's tag even if all its values are inline.
    inline = {path(t) for t in p.values}
    for start in range(0, len(buckets), 64):
        i = start // 64
        group = [
            (slot, t) for slot, t in enumerate(buckets[start : start + 64], start + 1)
            if t not in inline
        ]
        code += ["#[derive_where(Drop)]", f"struct Group{i}<S: Backing> {{"]
        code += [f"field_{slot}: S::Cell<Vec<{t}>>," for slot, t in group]
        code += ["}", f"impl<S: Backing> Group{i}<S> {{", "fn new() -> Box<Self> {", "Box::new(Self {"]
        code += [f"field_{slot}: S::new_cell(Vec::new())," for slot, t in group]
        code += ["})", "}", "}"]
        for slot, t in group:
            code += [
                f"impl Stored for {t} {{",
                f"const TAG: u32 = {slot};",
                "#[inline(always)]",
                "fn pool(h: &Heap) -> Slot<'_, Vec<Self>> {",
                access(f"group_{i}.field_{slot}"),
                "}",
                "}",
            ]
        top.append(f"group_{i}: Box<Group{i}<S>>,")
        init.append(f"group_{i}: Group{i}::new(),")
    write("heap.rt", "\n".join(code + top + ["}"] + init + ["}", "}", "}"]))
    print(len(buckets) - len(inline), "typed storage pools")


def equality(p):
    """Follow only data reachable from a structural comparison."""
    seen = set()
    dynamic = set()
    out = ["use crate::*;"]

    def visit(ty):
        t = bare(ty)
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
                "fn equivalent(self, h: &Heap, other: Self, seen: &mut Compared) -> bool {",
            ]
            if t in p.c.classes:
                lines += [
                    "if self == other || !seen.insert((<Self as Pack>::KIND, self.index(), other.index())) { return true; }",
                    "let a = self.read(h);",
                    "let b = other.read(h);",
                ]
                for key, field in p.c.classes[t].items():
                    visit(field)
                    lines.append(
                        f"if !a.{rust(key)}.equivalent(h, b.{rust(key)}, seen) {{ return false; }}"
                    )
                lines.append("true")
            else:
                lines.append("self == other")
            out.extend(lines + ["}", "}"])

    for t in sorted(p.compared):
        visit(t)
    out.extend(
        [
            "impl Equivalent for Variant {",
            "fn equivalent(self, h: &Heap, other: Self, seen: &mut Compared) -> bool {",
            "if self.tag != other.tag { return false; }",
            "match self.tag.get() {",
        ]
    )
    for t in ["uint8array", "bigint", "float", *sorted(dynamic)]:
        out.append(
            f"<{p.packed(t)} as Pack>::KIND => unpack::<{p.packed(t)}>(self).equivalent(h, unpack(other), seen),"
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
                    "fn to_json(self, h: &Heap) -> Json {",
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
                        "fn from_json(h: &Heap, value: &Json) -> Res<Self> {",
                        "value.check_object(h)?;",
                        "Ok(alloc(h, " + path(ty) + " {",
                    ]
                )
                for key, ty2 in fields.items():
                    out.append(f'{rust(key)}: FromJson::from_json(h, value.field("{key}"))?,')
                out.extend(["}))", "}", "}"])
            else:
                out.extend(
                    [
                        f"impl ToJson for Id<{path(ty)}> {{",
                        "fn to_json(self, h: &Heap) -> Json {",
                        "let value = self.read(h);",
                        "Json::Object(vec![",
                    ]
                )
                for key in fields:
                    out.append(f'("{key}".to_string(), value.{rust(key)}.to_json(h)),')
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
    dispatch = ["pub fn run(h: &Heap, entry: &str, input: &Json) -> Res<Json> {", "match entry {"]
    for entry in [*("cli." + key for key in ENTRIES), *extra]:
        sig = p.c.functions[entry]
        key = sig.name
        call = ["h"]
        dispatch.append(f'"{key}" => {{')
        lower = Lower(p, sig)
        for name, t, default in sig.args:
            p.json_in.add(t)
            read = f'FromJson::from_json(h, input.field("{name}"))?'
            if default:
                read = f'if input.has("{name}") {{ {read} }} else {{ {lower.value(default,t)} }}'
            dispatch.append(f"let {rust(name)}: {p.rt(t)} = {read};")
            call.append(rust(name))
        dispatch.extend([f"Ok({path(entry)}({', '.join(call)})?.to_json(h))", "},"])
        p.json_out.add(sig.result)
    dispatch.extend(['_ => Err(h.error(Reason::InvalidArgument,"unknown compiler entry")),', "}", "}"])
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
    if not args.no_format:
        for start in range(0, len(GENERATED), 100):
            subprocess.run(
                [
                    "rustfmt",
                    "--edition=2024",
                    "--config",
                    "max_width=120,skip_children=true",
                    *GENERATED[start : start + 100],
                ],
                check=True,
            )
    print(len(modules), "namespaces,", len(p.used_ifaces), "interface methods")
    print("input", sorted(p.json_in), "output", sorted(p.json_out))


if __name__ == "__main__":
    main()
