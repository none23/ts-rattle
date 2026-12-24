"""Lower the pinned compiler's expressions to plain Rattle."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path
import json
import re
import struct
import sys
from inventory import (
    Catalog,
    Signature,
    PRIMITIVES,
    bare,
    element,
    group,
    optional,
    split,
    union,
    ungroup,
)
from source import ROOT

KEYWORDS = set("""
as break const continue crate else enum extern false fn for if impl in let loop match mod move mut
pub ref return self Self static struct super trait true type unsafe use where while async await dyn
abstract become box do final macro override priv typeof unsized virtual yield try gen union
ghost pin throws requires ensures spec forall default h
""".split())


def rust(name):
    return name + "_" if name in KEYWORDS or name == "_" else name


def path(sym):
    return "::".join(rust(x) for x in sym.split("."))


def string_literal(word):
    # A few localized diagnostics contain invisible characters that Rattle
    # disallows literally in .rt files. Keep the same bytes at runtime.
    word = re.sub(
        r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028-\u202e\u2066-\u2069]",
        lambda match: "\\u{" + format(ord(match[0]), "x") + "}",
        word,
    )
    # Unicode escapes in BAML use the JSON spelling.
    return re.sub(r"(?<!\\)\\u([a-fA-F0-9]{4})", r"\\u{\1}", word)


def literal_type(s):
    if s.startswith('b"'):
        return "uint8array"
    if s.startswith('"'):
        return "string"
    if s in ("true", "false"):
        return "bool"
    if s == "null":
        return "null"
    if s.endswith("n"):
        return "bigint"
    return "float" if "." in s or ("e" in s.lower() and not s.startswith("0x")) else "int"


def literal(s):
    ty = literal_type(s)
    if ty == "uint8array":
        return Expr(ty, LITERALS.bytes(s))
    if ty == "string":
        return Expr(ty, LITERALS.text(s))
    if ty == "null":
        return Expr(ty, "None")
    if ty == "bigint":
        return Expr(ty, "Big(" + s[:-1] + "i128)")
    if ty == "int":
        return Expr(ty, s + "i64")
    if ty == "float":
        return Expr(ty, s + "f64")
    return Expr(ty, s)


class Literals:
    """Lay out every literal as the runtime would, at the start of the heap.

    A header holds the address and length of its bytes. A text also holds its
    hash, and a buffer the mark that nothing may write to it. The program gets
    each handle as a constant.
    """

    start = 0x1_0000_0000 + 4096

    def __init__(self):
        self.image = bytearray()
        self.known = {}

    @staticmethod
    def decode(s):
        """The value of a source literal, with JSON's and Rust's escapes."""
        simple = {"n": "\n", "r": "\r", "t": "\t", "0": "\0", "b": "\b", "f": "\f"}

        def escape(m):
            code = m[1] or m[2] or m[3]
            return chr(int(code, 16)) if code else simple.get(m[4], m[4])

        pattern = r"\\(?:u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|(.))"
        return re.sub(pattern, escape, s, flags=re.S)

    @staticmethod
    def hash(data):
        """hash_text in strings.rt"""
        mask = (1 << 64) - 1
        k = 0x9E3779B97F4A7C15
        if re.fullmatch(rb"0|[1-9][0-9]{0,17}", data):
            return (int(data) * k & mask) >> 34 | 1
        n = len(data)
        h = n * k & mask

        def mix(v):
            nonlocal h
            h = (((h << 5 | h >> 59) & mask) ^ v) * k & mask

        def word(i, size=8):
            return int.from_bytes(data[i : i + size], "little")

        if n >= 8:
            for i in range(0, n - 8, 8):
                mix(word(i))
            mix(word(n - 8))
        elif n >= 4:
            mix(word(0, 4) << 32 | word(n - 4, 4))
        elif n:
            mix(data[0] << 16 | data[n // 2] << 8 | data[n - 1])
        return ((h >> 32) ^ h) & 0x3FFFFFFF | 1

    def add(self, data, extra, key):
        if key not in self.known:
            at = self.start + len(self.image)
            self.image += struct.pack("<QII", at + 16, len(data), extra) + data
            self.image += bytes(-len(self.image) % 8)
            self.known[key] = at >> 3
        return self.known[key]

    def text(self, s):
        data = self.decode(s[1:-1]).encode()
        return f"text!({self.add(data, self.hash(data), ('text', data))}, {string_literal(s)})"

    def bytes(self, s):
        # A byte escape stands for itself. Anything else is UTF-8.
        data = b"".join(
            bytes([int(part[2:], 16)]) if part.startswith("\\x") else self.decode(part).encode()
            for part in re.split(r"(?<!\\)((?:\\\\)*)(\\x[0-9a-fA-F]{2})", s[2:-1])
            if part
        )
        return f"bytes!({self.add(data, 3 << 30, ('bytes', data))}, {string_literal(s)})"


LITERALS = Literals()
# The terms of each string concatenation by its code.
SUMS = {}
# The source only declares these. They are written by hand in Rattle.
NATIVE = {
    **{
        f"watch_host.native_{name}": f"native::{name}"
        for name in (
            "call helper is_file is_directory read entries real_path write print"
        ).split()
    },
    "checker.empty_member_list": "list_of_none",
    "checker.numbers_to": "numbers_to",
    "checker.same_numbers": "same_numbers",
    "checker.numbers_at": "numbers_at",
    "checker.empty_type_list": "list_of_none",
    "checker.type_list_prefix": "list_prefix",
    "ast.taken": "taken",
    "compiler.prebuilt_files": "prebuilt_files",
    "ast.jsdoc_admission": "jsdoc_admission",
    "binder.own_symbol_number": "own_number",
    "binder.own_node_number": "own_number",
    "compiler.as_name": "as_name",
    "compiler.processor_count": "processor_count",
    "compiler.start_workers": "start_workers",
    "compiler.use_own_room": "use_own_room",
    "compiler.post_task": "post_task",
    "compiler.post_no_more_tasks": "post_no_more_tasks",
    "compiler.next_task": "next_task",
    "compiler.take": "take",
    "compiler.is_taken": "is_taken",
    "compiler.hand_over": "hand_over",
    "compiler.handed_over": "handed_over",
    "compiler.copied_bytes": "copied_bytes",
    **{
        f"compiler.{name}": name
        for name in (
            "post_file posted_file start_file_workers take_file take_any_file next_file finish_file"
            " end_worker finished_file wait_for_files loaded_file end_file_workers has_threads"
        ).split()
    },
    "checker.push_key_word": "push_key_word",
    "checker.push_key_text": "push_key_text",
    "checker.cache_key_text": "cache_key_text",
    "checker.hash_types": "hash_types",
    "checker.hash_types_and_last": "hash_types_and_last",
    "checker.rising_positions": "rising_positions",
    "checker.number_key": "number_key",
    "scanner.plain_integer": "plain_integer",
    "scanner.whole_number": "float_from_int",
    "scanner.whole_part": "float_to_int",
    "bytes.join": "join_bytes",
    "bytes.repeat": "repeat_byte",
    "bytes.extend": "extend_bytes",
    "path.compare_bytes": "compare_bytes",
    "checker.same_type_lists": "same_type_lists",
    "ast.kind_value": "kind_number",
    "scanner.scan_plain_name": "scan_plain_name",
    "scanner.after_spaces": "after_spaces",
    "scanner.comment_end": "comment_end",
    "scanner.last_line_start": "last_line_start",
    "scanner.next_byte": "next_byte",
    "scanner.jsdoc_text_end": "jsdoc_text_end",
    "text.next_line_end": "next_line_end",
    "text.encode_rune": "encode_rune",
    "path.index_byte": "index_byte",
    "path.last_index_byte": "last_index_byte",
    "path.index_multibyte_sequence": "index_sequence",
    "packagejson.plain_json_end": "plain_json_end",
    "scanner.plain_name_end": "plain_name_end",
    "scanner.source_range": "source_range",
    "scanner.name_range": "name_range",
    "scanner.name_kind": "name_kind",
    "scanner.plain_string_end": "plain_string_end",
    "parser.next_import_or_require": "next_import_or_require",
}


# Maps from a number that nothing ever lists or deletes from. They need no order.
LINES = {
    "checker.TypeFactory": "known",
    "checker.Relation": "results settled",
    "checker.SignatureInstantiator": "instantiations",
    "checker.PropertyKeyTypes": "types",
    "checker.CheckerMemos": "property_names modules indexed_accesses contextual_properties "
    "contextual_elements unrelated",
    "checker.Checker": "instantiated_signatures discriminated_contextual_types source_file_checks "
    "module_symbol_links declared_type_parameters declared_class_interface_types declared_type_aliases "
    "declared_alias_types members_and_exports_links",
    "checker.GenericIndexTypes": "types",
    "checker.CheckerIterationProtocolState": "cache",
    "checker.CheckerFlowReachability": "shared effects",
    "checker.ApparentTypes": "intersection_types",
    "checker.CheckerTypeNormalization": "equivalent_base_types",
    "checker.TypeSimplification": "reading writing",
    "compiler.CompilerCheckerProgram": "file_metadata",
    "printer.EmitNodes": "table",
    "printer.NameGenerator": "node_names private_node_names auto_names",
}

# The largest of them grow with the program. For each of their entries, it loads about so many bytes.
SHARES = {"checker.TypeFactory": {"known": 512}, "checker.Relation": {"results": 1024}}

# Tables that nothing changes. A process needs each of them once.
ONCE = [
    "text.case_tables",
    "scanner.character_tables",
    "diagnostics.message_catalog",
    "options.option_catalog",
    "locale.create_tables",
]


# Small functions that run very often. Each caller gets a copy.
INLINE = {
    "checker.checker_get_index_infos_of_type",
    "checker.TypeInstantiationEngine.instantiate_type",
    "checker.existing_symbol_links",
    "checker.map_type_leaf",
    "checker.non_distributed_type_parameter",
}
# How many statements at the start of a function decide most of its calls. A macro puts a copy
# of those into each caller. The rest is a function that starts over, so they must not change
# anything. The compiler can't inline them itself: these functions and their callers call each
# other in a circle.
EARLY = {
    "ast.Node.text": 2,
    "ast.combined_modifier_flags": 2,
    "ast.is_dynamic_name": 1,
    "binder.bind": 2,
    "checker.ApparentTypes.get": 1,
    "checker.CheckerTypeNormalization.get": 2,
    "checker.GenericTypeQueries.is_generic_mapped_type": 1,
    "checker.GenericTypeQueries.object_flags": 2,
    "checker.TypeOrdering.compare_types": 5,
    "checker.TypeReduction.reduce": 1,
    "checker.TypeVariableQueries.could_contain_type_variables": 3,
    "checker.IndexedAccessTypes.actual_type_variable": 1,
    "checker.checker_get_late_bound_symbol": 1,
    "checker.checker_identifier_declaration_modifiers": 3,
    "checker.checker_is_const_type_variable": 1,
    "checker.checker_member_shape": 2,
    "checker.checker_resolve_structured_type_members": 2,
    "checker.checker_structured_reduced_apparent_type": 1,
    "checker.checker_structured_reference_has_generic_arguments": 2,
    "checker.get_type_of_symbol": 2,
    "checker.has_matching_recursion_key": 1,
    "checker.is_deeply_nested_type": 1,
    "checker.is_generic_tuple_type": 1,
    "checker.recursion_identity_target": 1,
    "checker.recursion_key": 1,
}


def parts(ty):
    return list(split(ty[ty.index("<") + 1 : -1], ","))


def seq(ty):
    return group(ty) + "[]"


def future(ty):
    return "baml.future.Future<" + ty + ">"


def pretty(s):
    return s if len(s) < 200 else s[:100] + "..." + s[-70:]


@dataclass(frozen=True, slots=True)
class Expr:
    ty: str
    code: str


UNIT = Expr("void", "()")


def fn_name(sig):
    if not sig.owner:
        return rust(sig.name)
    owner = sig.owner.replace(".", "_")
    if sig.interface and sig.interface != sig.owner:
        owner += "_" + sig.interface.replace(".", "_")
    return owner + "_" + sig.name


def terminates(block):
    if block[0] == "block":
        return terminates(block[2]) if block[2] else bool(block[1]) and terminates(block[1][-1])
    if block[0] in ("return", "throw", "break", "continue"):
        return True
    if block[0] == "eval":
        return terminates(block[1])
    if block[0] == "call":
        return block[1] == ("id", "baml.sys.panic")
    if block[0] == "if":
        return bool(block[3]) and terminates(block[2]) and terminates(block[3])
    if block[0] == "match":
        return all(terminates(arm[-1]) for arm in block[2])
    return False


# Classes with many objects keep their integers in 32 bits. A value that doesn't fit stops
# the compiler. Bit sets have no sign.
NARROW = {
    "ast.Node", "ast.NodeList", "ast.Symbol", "ast.FlowNode",
    "scanner.State", "scanner.Mark", "scanner.ScannedToken", "parser.ParserState", "binder.NameLookup",
    "checker.Type", "checker.StructuredType", "checker.Signature", "checker.CheckerSymbolLinks",
    "checker.CheckerNodeLinks", "checker.ReferenceFlowTraversal",
    "checker.InferenceInfo", "checker.CheckerInferenceWork", "checker.CheckerInferenceStep",
    "checker.TypeMapper", "checker.CheckerInferenceState", "checker.CheckerConditionalEvaluation",
    "checker.IntersectionConstruction", "checker.InterfaceType", "printer.EmitNode",
}
UNSIGNED = {"flags", "check_flags", "object_flags", "id", "recursion_key", "cached_subtree_facts"}
# Optional fields that most objects of a class never set live in a second object, which the
# first of them allocates.
RARE = {
    "ast.Node": {
        "local_symbol", "locals", "next_container", "end_flow_node", "return_flow_node",
        "fallthrough_flow_node", "cached_subtree_facts", "emit",
    },
    "printer.EmitNode": {
        "type_node", "text_source", "helpers", "external_helpers_module_name", "snippet", "auto_generate",
    },
    "ast.Symbol": {"export_symbol", "api_id", "has_merge_entry"},
    "checker.CheckerSymbolLinks": {
        "write_type", "name_type", "containing_type", "deferred_type", "key_type", "alias", "second_origin",
    },
}
# What a checker writes to objects that may come with the program. Those have a table for it
# (`aside`).
ASIDE = {("ast.Node", "links"), ("ast.Symbol", "links")}
# Numbers that only tell the objects of a class apart and say which of two is older. The address
# does that too, so these fields don't exist.
PLACES = {
    ("ast.Node", "id"), ("ast.Symbol", "id"),
    ("checker.CheckerSymbolLinks", "key"), ("checker.CheckerNodeLinks", "key"),
}  # fmt: skip
# References to one of several classes that leave two bytes for another field.
SMALL = {("ast.Node", "data")}
# A payload of a type begins with the payload it extends, as in Go. The address of the one is
# the address of the other.
FIRST = {
    "checker." + owner: key
    for key, owners in {
        "constrained": "StructuredType TypeParameter IndexType IndexedAccessType TemplateLiteralType "
        "StringMappingType SubstitutionType ConditionalType",
        "structured": "ObjectType UnionOrIntersectionType",
        "object": "TypeReference InstantiationExpressionType MappedType ReverseMappedType EvolvingArrayType",
        "reference": "InterfaceType",
        "interface_type": "TupleType",
        "union_or_intersection": "UnionType IntersectionType",
    }.items()
    for owner in owners.split()
}
# The fields that most code reads come first in these, so that they share a cache line. The
# others follow in the order of the source. A type fills one line and starts one (`alloc_line`).
ORDER = {
    "checker.Type": "flags object_flags alias data id symbol structured instantiated instantiated_by "
    "instantiated_serial recursion_key permissive restrictive factory generic_arguments is_marker own_form "
    "never_const",
    "ast.Node": "kind data flags parent flow_node symbol start end links",
    "ast.Symbol": "flags check_flags links value_declaration name declarations members parent exports",
}
# The data of a type mapper follows it in the same object (`type_mapper`). The generator gives
# these classes the first tags in this order.
MAPPERS = [
    "checker." + kind + "TypeMapper"
    for kind in "Identity Simple Array ArrayToSingle Deferred Function Merged Composite".split()
]
LINE = {"checker.Type"}


class Port:
    # Short immutable values have no observable object identity in either
    # source revision. A write or identity comparison would fail to compile.
    values = {
        "text.Rune", "checker.MatchedMembers", "checker.MemberPlace", "scanner.Mark", "scanner.ScannedToken", "parser.ParserState",
        "checker.TypeOptionality", "checker.CacheKeyBuilder",
        "checker.StringIndexSignatureQueries", "checker.IndexInfoQueries",
        "checker.TypeFactsEvaluator", "checker.CheckerModuleValueSpreadFactsHost",
        "checker.UnionTypeMapping", "checker.SignatureArity",
        "checker.CheckerSignatureMinimumArgumentCountHost", "checker.SignatureResolution",
        "checker.CheckerSignatureResolutionHost",
    }

    def stored(self, owner, key):
        """The 32-bit type that holds an integer field, if its class is a narrow one."""
        if owner in NARROW and bare(self.c.classes[owner][key]) == "int":
            return "u32" if key in UNSIGNED else "i32"
        return None

    def storing(self, owner, key, code):
        """A field's value as its class stores it."""
        if (owner, key) in SMALL:
            return f"Small::new({code})"
        small = self.stored(owner, key)
        if not small:
            return code
        if self.c.classes[owner][key].endswith("?"):
            return code if code == "None" else f"({code}).map(to_{small})"
        number = re.fullmatch(r"(\d+)i64", code)
        return number[1] if number else f"to_{small}({code})"

    def __init__(self, catalog):
        self.c = catalog
        for owner, keys in LINES.items():
            for key in keys.split():
                catalog.classes[owner][key] = catalog.classes[owner][key].replace("map<", "lines<", 1)
        # Collections that go into a union, which needs a tag for each.
        self.stores = set()
        self.intrinsics = Counter()
        self.unhandled = Counter()
        self.examples = {}
        self.written = {name for sig in catalog.index for name in written(sig.fn.body)}
        self.generics = {}
        # The macros of EARLY, and the functions that have one.
        self.early = {}
        self.starts = {rust(sig.ns) + "::" + fn_name(sig) for sig in catalog.index if sig.key in EARLY}
        self.json_in = set()
        self.json_out = set()
        self.casts = Counter()
        self.functions = {}
        self.tags = {}
        self.called = defaultdict(set)
        self.class_fields = Counter()
        self.accessed = set()
        self.used_ifaces = set()
        self.packed_enums = set()
        self.compared = set()
        # An interface with one implementer needs no tag and no dispatch.
        self.only = {
            face: owners[0]
            for face, owners in catalog.impls.items()
            if len(owners) == 1 and face in catalog.faces and owners[0] in catalog.classes
        }

    @cache
    def dynamic(self, ty):
        if ty in self.only:
            return False
        return ty in self.c.faces or ty == "unknown" or ("|" in ty and len(list(split(ty))) > 1)

    def packed(self, ty):
        return "Id<Big>" if ty == "bigint" else self.rt(ty)

    def tagged(self, ty):
        if ty.endswith("[]") or ty.startswith("map<"):
            self.stores.add(self.rt(ty))

    def structural(self, ty):
        t = self.only.get(bare(ty), bare(ty))
        if t in self.c.classes or t.endswith("[]") or t.startswith("map<") or self.dynamic(t):
            self.compared.add(t)
            return True
        return False

    @cache
    def rt(self, ty):
        if ty.startswith("(") and ty.endswith(")") and "->" not in ty:
            return self.rt(ungroup(ty))
        if ty.endswith("?") and "->" not in ty:
            return "Option<" + self.rt(bare(ty)) + ">"
        if self.dynamic(ty):
            return "Variant"
        ty = self.only.get(ty, ty)
        if ty in self.values:
            return path(ty)
        if ty in self.c.classes:
            return "Id<" + path(ty) + ">"
        if ty in self.c.enums:
            return path(ty)
        if ty.endswith("[]") and "->" not in ty:
            return f"List<{self.rt(element(ty))}>"
        if ty.startswith("map<"):
            k, v = [self.rt(t) for t in parts(ty)]
            return f"Map<{k}, {v}>"
        if ty.startswith("lines<"):
            return f"Lines<{self.rt(parts(ty)[1])}>"
        if ty.startswith("baml.future.Future<"):
            return f"Job<{self.rt(parts(ty)[0])}>"
        if ty == "baml.errors.StackTrace":
            return "List<Text>"
        if ty == "baml.errors.StackFrame":
            return "Text"
        if ty.startswith(("baml.errors.", "baml.panics.", "baml.json.", "baml.regex.Error")):
            return "Fault"
        if "->" in ty:
            args, res = ty.split("->")
            params = [self.rt(t) for t in split(args[1:-1], ",") if t]
            return "&dyn Fn(" + ", ".join(params) + ") -> " + self.rt(res)
        builtin = {
            "int": "i64",
            "bigint": "Big",
            "float": "f64",
            "bool": "bool",
            "string": "Text",
            "uint8array": "Bytes",
            "void": "()",
            "null": "Option<()>",
            "never": "()",
            "baml.sync.Semaphore": "Permit",
            "baml.time.Instant": "Tick",
            "baml.time.Duration": "Big",
            "baml.fs.File": "FileId",
            "baml.fs.DirEntry": "DirItem",
            "baml.sys.Subprocess": "ProcessId",
            "baml.sys.ReadPipeLines": "PipeId",
            "baml.sys.WritePipe": "PipeId",
            "baml.sys.ReadPipe": "PipeId",
            "baml.sys.Status": "ProcessStatus",
            "baml.sys.Output": "CommandOutput",
            "baml.iter.Done": "EndOfInput",
            "baml.ops.Ordering": "std::cmp::Ordering",
            "baml.regex.Regex": "Regex",
            "baml.io.Read": "FileId",
            "baml.io.Write": "FileId",
            "T": "T",
        }
        if ty not in builtin:
            raise ValueError("no native type for " + pretty(ty))
        return builtin[ty]

    def note(self, code, where):
        self.unhandled[code] += 1
        self.examples[code] = self.examples.get(code, "")[:390] + where + " "


def assigned(node):
    """Only rebinding a local requires mut. Updating an object goes through the heap."""
    if isinstance(node, (tuple, list)):
        if isinstance(node, tuple) and node[0] == "assign" and node[2][0] == "id":
            yield node[2][1]
        for child in node:
            yield from assigned(child)


def written(node):
    """Names of the locals and fields whose items something changes in place."""
    if isinstance(node, (tuple, list)):
        target = None
        if isinstance(node, tuple) and node:
            if node[0] == "assign" and node[2][0] == "index":
                target = node[2][1]
            elif node[0] == "call" and node[1][0] == "field" and node[1][2] == "push":
                target = node[1][1]
        if target and target[0] in ("id", "field"):
            yield target[1] if target[0] == "id" else target[2]
        for child in node:
            yield from written(child)


# Methods that leave a list alone and return nothing that shares it.
READS = {"length", "slice", "concat", "at"}


def unchanged(body):
    """The empty lists after ?? that nothing can keep or change, so that all can be one."""
    found = set()
    uses = Counter()
    reads = Counter()
    bound = defaultdict(list)

    def read(node):
        while node[0] == "binary" and node[1] == "??":
            if node[3] == ("list", []):
                found.add(id(node[3]))
            node = node[2]
        if node[0] == "id":
            reads[node[1]] += 1

    def visit(node):
        if not isinstance(node, (tuple, list)):
            return
        if isinstance(node, tuple) and node:
            if node[0] == "id" and isinstance(node[1], str):
                uses[node[1]] += 1
            elif node[0] == "for":
                read(node[2])
            elif node[0] == "index":
                read(node[1])
            elif node[0] == "assign" and node[2][0] == "index":
                uses[repr(node[2][1])] += 1
                if node[2][1][0] == "id":
                    uses[node[2][1][1]] += 1
            elif node[0] == "call" and node[1][0] == "field" and node[1][2] in READS:
                read(node[1][1])
            elif node[0] == "call" and node[1] in IDENTITY_READS:
                read(node[2][0][1])
            elif node[0] == "let" and node[3][0] == "binary" and node[3][1] == "??":
                bound[node[1]].append(node[3])
        for child in node:
            visit(child)

    visit(body)
    for name, values in bound.items():
        if uses[name] == reads[name]:
            for value in values:
                read(value)
    return found


# Functions that give out lists of others, so that no caller changes the result. When there is
# none, they all give the same empty list.
LENDERS = {
    "ast.Node.children", "ast.node_list_nodes", "ast.type_declaration_arguments", "ast.eager_jsdoc",
    "ast.node_statements", "ast.node_parameters", "ast.node_arguments", "checker.no_types",
}


def lent(node):
    """The empty lists of a function's body that no local holds."""
    if isinstance(node, (tuple, list)) and node[:1] != ("let",):
        if node == ("list", []):
            yield id(node)
        for child in node:
            yield from lent(child)


def pushed(node):
    """The names of the lists that a method call adds to."""
    if isinstance(node, (tuple, list)):
        if isinstance(node, tuple) and node[:1] == ("call",) and node[1][0] == "field":
            if node[1][2] == "push" and node[1][1][0] == "id":
                yield node[1][1][1]
        for child in node:
            yield from pushed(child)


def always_pushed(body):
    """The names of the lists that every run of a loop's body adds an item to."""
    if body[0] != "block":
        return
    for item in [*body[1], ("eval", body[2])]:
        if item[0] in ("return", "break", "continue") or item[0] == "eval" and may_leave(item[1]):
            return
        if item[0] == "eval" and item[1]:
            yield from (name for name in [next(pushed(item[1][:2]), None)] if name)


def may_leave(node):
    if isinstance(node, (tuple, list)):
        if isinstance(node, tuple) and node[:1] in (("return",), ("break",), ("continue",)):
            return True
        return any(may_leave(child) for child in node)
    return False


IDENTITY_READS = [("id", "root.identity.contains"), ("id", "root.identity.index_of")]


class Lower:
    def __init__(self, port, sig, specialization=""):
        self.port = port
        self.c = port.c
        self.rt = port.rt
        self.sig = sig
        self.ns = sig.ns
        self.spec = specialization
        self.result = self.special(sig.result)
        self.mutable = set(assigned(sig.fn.body))
        self.env = {n: Expr(self.special(t), rust(n)) for n, t, _ in sig.args}
        self.declared = self.env.copy()
        self.flow = {}
        self.unchanged = set()
        self.pushed = set()
        self.step = False
        self.control = []
        self.leaves = False
        self.temp = 0
        self.location = sig.location + " " + sig.key

    def binding(self, name):
        return ("mut " if name in self.mutable else "") + rust(name)

    def fresh(self, stem):
        self.temp += 1
        return f"_{stem}{self.temp}"

    def special(self, ty):
        if not self.spec or "T" not in ty:
            return ty
        return self.c.normalize(re.sub(r"\bT\b", lambda _: group(self.spec), ty))

    def ty(self, ty):
        return self.special(self.c.type(self.ns, ty))

    def save(self):
        return (self.env.copy(), self.declared.copy(), self.flow.copy(), self.step)

    def restore(self, state):
        self.env, self.declared, self.flow, self.step = state

    def problem(self, name, detail=""):
        self.port.note(name, self.location + " " + detail[:250])

    def after_null(self, before, result):
        if before.code == "None":
            return result
        return Expr(result.ty, f"{{ let _: Option<()> = {before.code}; {result.code} }}")

    def cast(self, x, ty):
        if not ty or ty == x.ty or x.ty == "never":
            return x
        value, old = x.code, x.ty
        if "->" in old and "->" in ty:
            src_arg, src_ret = old.split("->")
            dst_arg, dst_ret = ty.split("->")
            arg = self.cast(Expr(dst_arg[1:-1], "_arg"), src_arg[1:-1])
            call = Expr(src_ret, f"({value})({arg.code})")
            return Expr(
                ty,
                f"&|_arg: {self.rt(dst_arg[1:-1])}| -> {self.rt(dst_ret)} {{ {self.cast(call,dst_ret).code} }}",
            )
        if old == "null":
            # A block can update a work frame before yielding null. Only a
            # literal can disappear when the enclosing expression widens.
            if ty == "void":
                result = UNIT
            elif ty.endswith("?"):
                result = Expr(ty, "None")
            elif self.port.dynamic(ty):
                result = Expr(ty, "Variant::NULL")
            else:
                raise ValueError("null for " + pretty(ty))
            return self.after_null(x, result)
        if ty == "void":
            return Expr("void", f"{{ {value}; }}")
        if ty.endswith("?"):
            if old.endswith("?"):
                if self.rt(old) == self.rt(ty):
                    return Expr(ty, value)
                unwrapped = self.cast(Expr(bare(old), "it"), bare(ty))
                return Expr(ty, f"({value}).map(|it| {unwrapped.code})")
            return Expr(ty, "Some(" + self.cast(x, bare(ty)).code + ")")
        if old.endswith("?"):
            return self.cast(self.present(x), ty)
        if self.rt(old) == self.rt(ty):
            return Expr(ty, value)
        if self.port.dynamic(ty):
            if old in self.c.enums:
                self.port.packed_enums.add(old)
            # An interface dispatches only to the classes that implement it.
            if ty in self.c.faces and old in self.c.classes and old not in self.c.impls.get(ty, []):
                self.problem("conversion " + pretty(old) + " -> " + pretty(ty), value)
            if old == "bigint":
                value = f"alloc({value})"
            self.port.tagged(old)
            return Expr(ty, f"pack({value})")
        if self.port.dynamic(old):
            self.port.tagged(ty)
            code = f"unpack::<{self.port.packed(ty)}>({value})"
            return Expr(ty, f"(*{code}.get())" if ty == "bigint" else code)
        if old in ("int", "bigint", "float") and ty in ("int", "bigint", "float"):
            if ty == "bigint":
                return Expr(ty, f"Big({value} as i128)")
            if old == "bigint":
                return Expr(ty, f"{value}.as_{ty}()")
            method = "float_from_int" if ty == "float" else "float_to_int"
            return Expr(ty, f"{method}({value})")
        if old.endswith("[]") and ty.endswith("[]"):
            item = self.cast(Expr(element(old), "it"), element(ty))
            return Expr(ty, f"({value}).convert(|it| {item.code})")
        self.problem("conversion " + pretty(old) + " -> " + pretty(ty), value)
        return Expr(ty, value)

    def present(self, x):
        return Expr(bare(x.ty), f"({x.code}).unwrap()") if x.ty.endswith("?") else x

    def make(self, x, hint=None):
        out = self.lower(x, hint)
        if x and x[0] in ("id", "field", "index") and self.flow:
            key = repr(x)
            if key in self.flow:
                out = self.cast(out, self.flow[key])
        return out

    def value(self, x, ty=None, name=None):
        return self.cast(self.fresh_bytes(self.make(x, ty), name), ty).code

    def fresh_bytes(self, value, name):
        # Every use of a literal has the same buffer. One that may change
        # needs a header of its own.
        if value.code.startswith("bytes!(") and name in self.port.written:
            return Expr(value.ty, value.code + ".suffix(0)")
        return value

    def narrow(self, test, positive):
        if not test:
            return
        mode = test[0]
        if mode == "unary" and test[1] == "!":
            self.narrow(test[2], not positive)
        elif mode == "binary":
            op, a, b = test[1:]
            if op == ("&&" if positive else "||"):
                self.narrow(a, positive)
                self.narrow(b, positive)
            elif op in ("==", "!=") and b == ("literal", "null") and ((op == "!=") == positive):
                if a[0] == "id" and a[1] in self.env:
                    self.flow[repr(a)] = bare(self.env[a[1]].ty)
        elif mode == "is" and positive:
            self.flow[repr(test[1])] = self.ty(test[2])

    def lower(self, x, hint=None):
        if not x:
            return UNIT
        mode, *args = x
        if mode == "literal":
            return literal(args[0])
        if mode == "id":
            name = args[0]
            if name in self.env:
                return self.env[name]
            if (
                name.startswith("root.")
                and "root" in self.env
                and name.split(".")[1] not in self.namespaces
            ):
                _, a, b = name.split(".")
                return self.make(("field", ("field", ("id", "root"), a, False), b, False))
            key = self.symbol(name)
            if key in self.c.consts:
                return self.const(key)
            if key in self.c.functions:
                return self.fn_value(self.c.functions[key], None)
            raise ValueError("unknown name " + name)
        if mode == "field":
            obj, key, safe = args
            if obj[0] == "id" and obj[1] not in self.env:
                owner = self.ty(obj[1])
                if owner in self.c.enums:
                    return Expr(owner, path(owner) + "::" + rust(key))
            receiver = self.make(obj)
            if safe and receiver.ty.endswith("?"):
                value = self.field(Expr(bare(receiver.ty), "it"), key)
                op = "and_then" if value.ty.endswith("?") else "map"
                return Expr(optional(value.ty), f"({receiver.code}).{op}(|it| {value.code})")
            return self.field(self.present(receiver), key)
        if mode == "index":
            obj, off = args
            r = self.present(self.make(obj))
            if r.ty.endswith("[]"):
                return Expr(element(r.ty), f"{r.code}.item({self.value(off,'int')})")
            if r.ty == "uint8array":
                return Expr("int", f"{r.code}.byte({self.value(off,'int')})")
            if r.ty.startswith("map<"):
                k, v = parts(r.ty)
                return Expr(v, f"{r.code}.lookup({self.value(off,k)}).unwrap()")
            raise ValueError("index into " + pretty(r.ty))
        if mode == "call":
            return self.call(*args, hint)
        if mode == "new":
            return self.construct(*args)
        if mode == "binary":
            return self.binary(*args, hint)
        if mode == "unary":
            op, operand = args
            val = self.present(self.make(operand))
            if op == "await":
                if not val.ty.startswith("baml.future.Future<"):
                    raise ValueError("await " + pretty(val.ty))
                return Expr(parts(val.ty)[0], f"{val.code}.wait()")
            if op == "+":
                return val
            if val.ty == "bigint":
                operation = "negated" if op == "-" else "complement"
                return Expr(val.ty, f"{val.code}.{operation}()")
            if op == "-" and val.ty == "int":
                return Expr("int", f"({val.code}).checked_neg().unwrap()")
            if op == "-" and val.ty == "float":
                return Expr("float", f"float_neg({val.code})")
            return Expr(val.ty, f"({'!' if op == '~' else op}{val.code})")
        if mode == "is":
            return Expr("bool", self.test(self.make(args[0]), self.ty(args[1])))
        if mode == "list":
            items = args[0]
            ty = bare(hint) if hint else ""
            if ty == "uint8array" and not items:
                return literal('b""')
            want = element(ty) if ty.endswith("[]") else None
            values = [self.make(it, want) for it in items]
            if not want and values:
                want = union(*(v.ty for v in values))
            if not want:
                raise ValueError("array without element type")
            if id(x) in self.unchanged:
                return Expr(seq(want), f"no_items::<{self.rt(want)}>()")
            code = ", ".join(self.cast(v, want).code for v in values)
            return Expr(
                seq(want),
                f"crate::list([{code}])" if values else f"new_list::<{self.rt(want)}>()",
            )
        if mode == "map":
            ty = bare(hint) if hint else ""
            if ty.startswith("lines<") and not args[0]:
                return Expr(ty, f"new_lines::<{self.rt(parts(ty)[1])}>()")
            if not ty.startswith("map<"):
                if not args[0] and ty in ("", "void"):
                    return UNIT
                if not args[0]:
                    raise ValueError("map without type " + pretty(ty))
                keys, vals = zip(*args[0])
                key_ty, item_ty = (union(*(self.make(x).ty for x in group)) for group in (keys, vals))
                ty = f"map<{key_ty},{item_ty}>"
            k, v = parts(ty)
            code = f"new_map::<{self.rt(k)}, {self.rt(v)}>()"
            if args[0]:
                temp = self.fresh("map")
                lines = [f"let {temp} = {code};"]
                for key, val in args[0]:
                    lines.append(f"{temp}.insert({self.value(key,k)}, {self.value(val,v)});")
                code = "{ " + " ".join(lines) + " " + temp + " }"
            return Expr(ty, code)
        if mode == "if":
            return self.conditional(*args, hint)
        if mode == "match":
            return self.match(self.make(args[0]), args[0], args[1], hint)
        if mode == "block":
            return self.block(x, hint)
        if mode == "spawn":
            return self.spawn(*args, hint)
        if mode == "catch":
            return self.catch(*args, hint)
        if mode == "lambda":
            return self.closure(*args, hint)
        raise ValueError("expression " + mode)

    def symbol(self, name):
        return name[5:] if name.startswith("root.") else self.ns + "." + name

    def const(self, key):
        ns = self.ns
        self.ns = key.split(".")[0]
        out = self.make(self.c.consts[key])
        self.ns = ns
        return out

    def field(self, r, key):
        fields = self.c.classes.get(r.ty)
        if fields is not None and key in fields:
            self.port.class_fields[(r.ty, key)] += 1
            value = r.code if r.ty in self.port.values else r.code + ".get()"
            code = f"{value}.{rust(key)}"
            if FIRST.get(r.ty) == key:
                code = f"crate::first::<{path(fields[key])}, _>({r.code})"
            if key in RARE.get(r.ty, ()):
                code = f"{value}.rare.and_then(|rare| rare.get().{rust(key)})"
            if (r.ty, key) in PLACES:
                return Expr("int", f"crate::place_number({r.code})")
            if (r.ty, key) in ASIDE:
                return Expr(fields[key], f"crate::aside({r.code}, &{code})")
            if (r.ty, key) in SMALL:
                return Expr(fields[key], f"{code}.variant()")
            if r.ty == "checker.TypeMapper" and key == "data":
                return Expr(fields[key], f"crate::mapper_data({r.code})")
            if r.ty == "checker.TypeMapper" and key == "serial":
                return Expr(fields[key], code + "()")
            if self.port.stored(r.ty, key):
                code = f"{code}.map(|it| it as i64)" if fields[key].endswith("?") else f"({code} as i64)"
            return Expr(fields[key], code)
        method = self.method(r.ty, key)
        if method:
            return self.fn_value(method, r)
        if r.ty == "baml.errors.Context" and key == "stack_trace":
            return Expr("baml.errors.StackTrace", f"{r.code}.trace()")
        if r.ty == "baml.errors.StackTrace" and key == "frames":
            return Expr("baml.errors.StackFrame[]", r.code)
        if r.ty == "baml.errors.StackFrame" and key == "function_name":
            return Expr("string", r.code)
        if r.ty == "baml.sys.Output" and key == "stdout":
            return Expr("uint8array", r.code + ".stdout")
        if r.ty.startswith(("baml.errors.", "baml.json.", "baml.panics.", "baml.regex.Error")):
            return Expr("string", f"{r.code}.message")
        if r.ty.startswith("baml."):
            self.port.intrinsics[(r.ty, "field:" + key)] += 1
            return self.external_field(r, key)
        raise ValueError("unknown field " + pretty(r.ty) + "." + key)

    def construct(self, name, fields):
        ty = self.ty(name)
        if ty.startswith("baml."):
            message = dict(fields).get("message", ("literal", '""'))
            return Expr(ty, f"Fault::new(Reason::{ty.rsplit('.',1)[1]}, {self.value(message,'string')})")
        schema = self.c.classes[ty]
        args = []
        rare = {}
        base = None
        used = {key for owner, key in PLACES if owner == ty}
        if ty == "checker.TypeMapper":
            values = {key: self.value(item, schema[key]) for key, item in fields}
            data = re.fullmatch(r"pack\(alloc\((.*)\)\)", values["data"], re.S)
            assert values["serial"] == "0i64" and values["spilled"] == "None" and data, values
            return Expr(ty, f"crate::type_mapper({data[1]})")
        for key, item in fields:
            if key is None:
                base = self.value(item, ty)
            elif (ty, key) in PLACES:
                continue
            else:
                used.add(key)
                val = self.port.storing(ty, key, self.value(item, schema[key], key))
                if key in SHARES.get(ty, ()) and val.startswith("new_lines::"):
                    val = val.replace("new_lines::", "lines_for::").replace("()", f"({SHARES[ty][key]})")
                if FIRST.get(ty) == key:
                    val = re.fullmatch(r"(checker::\w+)_data(\(.*\))", val).expand(r"\1_record\2")
                if key in RARE.get(ty, ()):
                    rare[key] = val
                    continue
                args.append(rust(key) if val == rust(key) else rust(key) + ": " + val)
        if ty in RARE:
            if base:
                raise ValueError("a copy would share the rare fields of " + ty)
            if all(val == "None" for val in rare.values()):
                args.append("rare: None")
            else:
                names = [f"{rust(key)}: {rare.get(key, 'None')}" for key in schema if key in RARE[ty]]
                args.append(f"rare: Some(alloc({path(ty)}Rare {{ {', '.join(names)} }}))")
        if base:
            args.append(".." + (base if ty in self.port.values else f"*{base}.get()"))
        else:
            for key in schema:
                if key not in used and key not in RARE.get(ty, ()):
                    if not schema[key].endswith("?"):
                        raise ValueError(f"missing {ty}.{key}")
                    args.append(rust(key) + ": None")
        record = f"{path(ty)} {{ " + ", ".join(args) + " }"
        if ty in self.port.values:
            return Expr(ty, f"({record})")
        if self.sig.key == "text.js_case_tables" and ty == "text.JSCaseTables":
            # Each watch edit builds a checker. Decode the read-only Unicode
            # data once per heap and keep a fresh wrapper for every checker.
            record = f"""{{
                let tables = unsafe {{ &raw mut (*root()).case_tables }};
                unsafe {{
                    if (*tables).is_none() {{ *tables = Some(alloc({record})); }}
                    *(*tables).unwrap().get()
                }}
            }}"""
        if ty == "ast.Identifier":
            return Expr(ty, f"crate::identifier({record})")
        return Expr(ty, f"alloc{"_line" if ty in LINE else ""}({record})")

    def method(self, ty, name):
        choices = self.c.methods.get(ty, {}).get(name)
        if choices:
            if len(choices) == 1:
                return choices[0]
            matching = [s for s in choices if s.interface == self.sig.interface]
            if matching:
                return matching[0]
            return choices[0]
        return self.c.faces.get(ty, {}).get(name)

    def ref(self, sig, spec=""):
        only = self.port.only.get(sig.owner)
        if only:
            for own in self.c.methods[only].get(sig.name, []):
                if own.interface == sig.owner:
                    sig = own
        if sig.owner in self.c.faces:
            self.port.used_ifaces.add((sig.owner, sig.name))
        stem = fn_name(sig)
        if spec:
            base = (sig.key, spec)
            if base not in self.port.generics:
                self.port.generics[base] = (sig, stem + "_" + str(len(self.port.generics)))
            stem = self.port.generics[base][1]
        self.port.called[self.sig.key].add(sig.key)
        return rust(sig.ns) + "::" + stem

    def fn_value(self, sig, r):
        params = sig.args[1:] if r else sig.args
        ty = "(" + ",".join(k for _, k, _ in params) + ")->" + sig.result
        names = [f"_p{i}" for i in range(len(params))]
        args = ([r.code] if r else []) + names
        return Expr(ty, f"&|{', '.join(names)}| {self.ref(sig)}({', '.join(args)})")

    def call(self, callee, args, targs, hint):
        r = None
        name = ""
        if callee[0] == "id":
            name = callee[1]
            if name in self.env and "->" in self.env[name].ty:
                return self.invoke(self.make(callee), args)
            if name.startswith("baml."):
                return self.builtin(name, None, args, targs, hint)
            sig = self.c.functions.get(self.symbol(name))
            if not sig:
                raise ValueError("unknown function " + self.symbol(name))
        elif callee[0] == "field":
            _, obj, name, safe = callee
            if obj == ("id", "assert") and name == "equal":
                a, b = args[0][1], args[1][1]
                if a[0] in ("list", "map") and b[0] not in ("list", "map"):
                    rhs = self.make(b)
                    lhs = self.make(a, rhs.ty)
                else:
                    lhs = self.make(a)
                    rhs = self.make(b, lhs.ty if b[0] in ("list", "map") else None)
                eq = self.equality(lhs, rhs, True)
                return Expr(
                    "void",
                    f'if !({eq.code}) {{ raise(crate::error(Reason::AssertionFailed, "{self.sig.key}")) }}',
                )
            if (
                obj[0] == "id"
                and obj[1] not in self.env
                and (obj[1] in PRIMITIVES or obj[1].startswith("baml."))
            ):
                return self.builtin(obj[1] + "." + name, None, args, targs, hint)
            r = self.make(obj)
            if safe and r.ty.endswith("?"):
                it = self.fresh("it")
                self.env[it] = Expr(bare(r.ty), it)
                result = self.call(("field", ("id", it), name, False), args, targs, hint)
                del self.env[it]
                ty = optional(result.ty)
                return Expr(
                    ty, f"match {r.code} {{ Some({it}) => {self.cast(result,ty).code}, None => None }}"
                )
            r = self.present(r)
            sig = self.method(r.ty, name)
            if not sig:
                return self.builtin(name, r, args, targs, hint)
        else:
            return self.invoke(self.make(callee), args)
        if sig.ns == "identity":
            return self.identity(sig.name, args)
        constant = self.fold(sig, [x for _, x in args]) if not r else None
        if constant is not None:
            return Expr("int", f"{constant}i64")
        params = sig.args[1:] if r else sig.args
        by_name = {k: v for k, v in args if k}
        positioned = [v for k, v in args if k is None]
        if len(positioned) > len(params) or set(by_name) - {p[0] for p in params}:
            raise ValueError("wrong arguments for " + sig.key)
        spec = self.ty(targs[0]) if targs else ""
        if sig.fn.generic and not spec:
            for i, (key, ty, _) in enumerate(params):
                if ty not in ("T", "T?", "T[]", "T[]?"):
                    continue
                src = positioned[i] if i < len(positioned) else by_name.get(key)
                if src:
                    spec = self.make(src).ty
                    if ty.endswith("?"):
                        spec = bare(spec)
                    if "[]" in ty:
                        spec = element(spec)
                    break
            if not spec and hint:
                spec = bare(hint)
                if sig.result.startswith("T[]"):
                    spec = element(spec)
            if not spec and sig.name == "array_of":
                spec = self.make(positioned[1]).ty.split("->")[-1]
            if not spec:
                raise ValueError("unresolved generic " + sig.key)

        def concretize(t):
            if not spec:
                return t
            return (
                self.c.normalize(re.sub(r"\bT\b", lambda _: group(spec), t))
                if "->" not in t
                else re.sub(r"\bT\b", lambda _: group(spec), t)
            )

        items = []
        if r:
            items.append(self.cast(r, sig.args[0][1]).code)
        for i, (key, ty, default) in enumerate(params):
            supplied = positioned[i] if i < len(positioned) else by_name.get(key)
            want = concretize(ty)
            if supplied:
                value = self.fresh_bytes(self.make(supplied, want), key)
                if sig.key == "bytes.pack" and value.ty == "uint8array":
                    # pack creates a snapshot, independent of later writes.
                    return Expr("uint8array", f"{value.code}.suffix(0)")
                items.append(self.cast(value, want).code)
            elif default is not None:
                ns = self.ns
                self.ns = sig.ns
                items.append(self.value(default, want))
                self.ns = ns
            else:
                raise ValueError("missing " + sig.key + "(" + key + ")")
        target = self.ref(sig, spec)
        if target in self.port.starts:
            target = "early_" + target.split("::")[-1] + "!"
        code = target + "(" + ", ".join(items) + ")"
        result = concretize(sig.result)
        if sig.owner in self.port.only:
            for own in self.c.methods[self.port.only[sig.owner]].get(sig.name, []):
                if own.interface == sig.owner and own.result != sig.result:
                    return self.cast(Expr(own.result, code), result)
        return Expr(result, code)

    def fold(self, sig, args):
        """The number that a table function gives for a known enum member."""
        if len(args) != 1 or len(sig.args) != 1 or sig.result != "int":
            return None
        (key, ty, _), arg = sig.args[0], args[0]
        if arg[0] != "field" or arg[1][0] != "id" or arg[1][1] in self.env or ty not in self.c.enums:
            return None
        if self.ty(arg[1][1]) != ty or sig.fn.body[1] or not sig.fn.body[2]:
            return None
        kind, *rest = sig.fn.body[2]
        if kind != "match" or rest[0] != ("id", key):
            return None
        for labels, guard, body in rest[1]:
            if guard or body[0] != "literal":
                return None
            if any(label == "_" or label.rsplit(".", 1)[-1] == arg[2] for label in labels):
                return int(body[1], 0)
        return None

    def identity(self, name, args):
        if name == "key_of":
            value = self.present(self.make(args[0][1]))
            # A union of classes holds the same handle beside its tag.
            slot = "bits()" if self.port.dynamic(value.ty) else "slot()"
            return Expr("int", f"({value.code}.{slot} as i64)")
        a, b = [self.make(v) for _, v in args]
        if name == "make_room":
            return Expr("void", f"{a.code}.expect({b.code})")
        if name == "same":
            if a.ty == "null" or b.ty == "null":
                return self.equality(a, b, True)
            want = union(a.ty, b.ty)
            return Expr("bool", f"({self.cast(a,want).code} == {self.cast(b,want).code})")
        a = self.present(a)
        t = element(a.ty)
        code = f"{a.code}.identity_index({self.cast(b,t).code})"
        if name == "contains":
            return Expr("bool", code + ".is_some()")
        return Expr("int?", code)

    def invoke(self, fn, args):
        types, result = fn.ty.split("->")
        params = list(split(types[1:-1], ","))
        return Expr(
            result,
            f"({fn.code})("
            + ", ".join(self.value(a, t) for (_, a), t in zip(args, params, strict=True))
            + ")",
        )

    def equality(self, a, b, equal):
        if a.ty == "null" and a.code != "None":
            return self.after_null(a, self.equality(Expr("null", "None"), b, equal))
        if b.ty == "null" and b.code != "None":
            tmp = self.fresh("test")
            expression = self.after_null(b, self.equality(Expr(a.ty, tmp), Expr("null", "None"), equal))
            return Expr("bool", f"{{ let {tmp}: {self.rt(a.ty)} = {a.code}; {expression.code} }}")
        if a.ty == "null" or b.ty == "null":
            other = b if a.ty == "null" else a
            if other.ty == "null":
                return Expr("bool", str(equal).lower())
            if other.ty.endswith("?"):
                return Expr("bool", f"({other.code}).is_{'none' if equal else 'some'}()")
            if self.port.dynamic(other.ty):
                return Expr("bool", f"({other.code} {'==' if equal else '!='} Variant::NULL)")
            return Expr("bool", "{ let _ = " + other.code + "; " + str(not equal).lower() + " }")
        if bare(a.ty) == bare(b.ty):
            ty = union(a.ty, b.ty)
        elif bare(a.ty).endswith("[]") and bare(b.ty).endswith("[]"):
            # A byte list and a list of string-or-byte values can be equal.
            # Widen the elements before comparing the lists by value.
            ty = seq(union(element(bare(a.ty)), element(bare(b.ty))))
            if a.ty.endswith("?") or b.ty.endswith("?"):
                ty = optional(ty)
        elif {bare(a.ty), bare(b.ty)} <= {"int", "bigint", "float"}:
            ty = "float" if "float" in (bare(a.ty), bare(b.ty)) else "bigint"
            if a.ty.endswith("?") or b.ty.endswith("?"):
                ty = optional(ty)
        else:
            ty = union(a.ty, b.ty)
        av, bv = self.cast(a, ty).code, self.cast(b, ty).code
        if bare(ty) == "bigint":
            return Expr("bool", ("" if equal else "!") + f"same_big({av}, {bv})")
        if bare(ty) == "uint8array":
            return Expr("bool", ("" if equal else "!") + f"same_bytes({av}, {bv})")
        if self.port.structural(ty):
            return Expr("bool", ("" if equal else "!") + f"equivalent({av}, {bv})")
        return Expr("bool", f"({av} {'==' if equal else '!='} {bv})")

    def range(self, x):
        """The operands of a byte slice that is only compared."""
        if x[0] == "call" and x[1][0] == "field" and x[1][2] == "slice" and len(x[2]) == 2:
            value = self.make(x[1][1])
            if value.ty == "uint8array":
                return [value.code, *(self.value(arg, "int") for _, arg in x[2])]
        return None

    def binary(self, op, a, b, hint):
        if op in ("==", "!="):
            part, whole = self.range(a), b
            if not part:
                part, whole = self.range(b), a
            if part:
                other = self.make(whole)
                if other.ty == "uint8array":
                    return Expr("bool", f"{'!' if op == '!=' else ''}same_range({', '.join(part)}, {other.code})")
        left = self.make(a)
        if op == "??":
            if left.ty == "null":
                return self.after_null(left, self.make(b, hint))
            if not left.ty.endswith("?"):
                return left
            item = bare(left.ty)
            right = self.make(b, item if b[0] in ("list", "map") else None)
            target = (
                item
                if right.ty == "never" or right.ty in self.c.impls.get(item, [])
                else union(item, right.ty)
            )
            if hint and hint != "void":
                target = hint
            tmp = self.fresh("value")
            yes = self.cast(Expr(item, tmp), target).code
            return Expr(
                target,
                f"match {left.code} {{ Some({tmp}) => {yes}, None => {self.cast(right,target).code} }}",
            )
        if op in ("&&", "||"):
            state = self.save()
            self.narrow(a, op == "&&")
            value = self.value(b, "bool")
            self.restore(state)
            return Expr("bool", f"({self.cast(left,'bool').code} {op} {value})")
        right = self.make(b)
        if op in ("==", "!="):
            return self.equality(left, right, op == "==")
        return self.arithmetic(left, right, op)

    def arithmetic(self, left, right, op):
        a, b = self.present(left), self.present(right)
        if op == "+" and a.ty == "string":
            # Flatten a chain so that it writes its text once.
            parts = SUMS.pop(a.code, [a.code]) + [b.code]
            code = "crate::sum([" + ", ".join(parts) + "])"
            SUMS[code] = parts
            return Expr("string", code)
        if op in ("<", ">", "<=", ">=") and a.ty in ("string", "uint8array"):
            return Expr("bool", f"({a.code}.compare({b.code}) {op} 0)")
        ty = a.ty
        if op not in ("<<", ">>") and a.ty != b.ty:
            if "float" in (a.ty, b.ty):
                ty = "float"
            elif "bigint" in (a.ty, b.ty):
                ty = "bigint"
            a, b = self.cast(a, ty), self.cast(b, ty)
        arithmetic = {"+": "add", "-": "sub", "*": "mul", "%": "rem", "/": "div"}
        shifts = {"<<": "shl", ">>": "shr"}
        if ty == "bigint":
            self.port.casts[self.ns, op] += 1
            ops = {**arithmetic, **shifts, "&": "and", "|": "or", "^": "xor"}
            if op in ("<", ">", "<=", ">="):
                return Expr("bool", f"({a.code}.compare({b.code}) {op} 0)")
            if self.ns == "hash" or self.sig.path == "ns_runtime_profiling/trace_hash.baml":
                # Both XXH3 implementations pass products to hash.wrap64 as
                # raw u128 bits. A handle to a wide integer is not a product.
                x = f"{a.code}.0.cast_unsigned()"
                y = f"{b.code}.0.cast_unsigned()" if b.ty == "bigint" else b.code
                if op in shifts or op in ("+", "-", "*"):
                    y = f"(({y} & 127) as u32)" if op in shifts else y
                    result = f"{x}.wrapping_{ops[op]}({y})"
                elif op in ("/", "%"):
                    result = f"{x}.checked_{ops[op]}({y}).unwrap()"
                else:
                    result = f"({x} {op} {y})"
                return Expr(ty, f"Big::from_product({result})")
            b = self.cast(b, ty)
            return Expr(ty, f"{a.code}.big_{ops[op]}({b.code})")
        if op in shifts:
            return Expr(ty, f"({a.code}).wrapping_{shifts[op]}(({b.code} & 63) as u32)")
        if op in arithmetic:
            if ty == "float":
                return Expr(ty, f"float_{arithmetic[op]}({a.code}, {b.code})")
            if ty == "int":
                return Expr(ty, f"({a.code}).checked_{arithmetic[op]}({b.code}).unwrap()")
        return Expr("bool" if op in ("<", ">", "<=", ">=") else ty, f"({a.code} {op} {b.code})")

    def test(self, val, ty):
        if ty == "_":
            return "true"
        if ty == "null":
            return self.equality(val, Expr("null", "None"), True).code
        if val.ty.endswith("?"):
            if ty == bare(val.ty):
                return f"({val.code}).is_some()"
            check = self.test(Expr(bare(val.ty), "it"), ty)
            return f"matches!({val.code}, Some(it) if {check})"
        if val.ty.startswith(("baml.errors.", "baml.panics.", "baml.json.", "baml.regex.Error")):
            kind = ty.rsplit(".", 1)[-1]
            if kind == "Panic":
                return f"{val.code}.is_panic()"
            return f"{val.code}.reason == Reason::{kind}"
        if val.ty in self.port.only:
            return "true" if ty in (val.ty, self.port.only[val.ty]) else "false"
        if self.port.dynamic(val.ty):
            if self.port.dynamic(ty):
                tests = self.c.impls.get(ty, []) if ty in self.c.faces else list(split(ty))
                return "(" + " || ".join(self.test(val, t) for t in tests) + ")" if tests else "false"
            self.port.tagged(ty)
            return f"is::<{self.port.packed(ty)}>({val.code})"
        return "true" if ty == val.ty else "false"

    def conditional(self, cond, yes, no, hint):
        state = self.save()
        if cond[0] == "let":
            _, key, annotation, src, _ = cond
            ty = self.ty(annotation)
            value = self.make(src)
            tmp = self.fresh("test")
            condition = self.test(Expr(value.ty, tmp), ty)
            self.env[key] = self.cast(Expr(value.ty, tmp), ty)
            init = f"let {tmp} = {value.code}; "
        else:
            condition = self.value(cond, "bool")
            self.narrow(cond, True)
            init = ""
        # Empty collections inherit their element types from the other branch.
        empty = (("list", []), ("map", []))
        if no and not hint and yes[-1] in empty:
            hint = self.make(no).ty
        positive = self.make(yes, hint if no else "void")
        self.restore(state)
        if no:
            state = self.save()
            self.narrow(cond, False)
            negative = self.make(no, positive.ty if no[-1] in empty else hint)
            self.restore(state)
            result = hint if hint else union(positive.ty, negative.ty)
        else:
            result = "void"
            negative = None
        if positive.ty == "never" and negative and negative.ty == "never":
            result = "never"
        code = "if " + condition + " " + braced(self.cast(positive, result).code)
        if negative:
            other = self.cast(negative, result).code
            code += " else " + (other if other.startswith("if ") else braced(other))
        if init:
            code = "{ " + init + code + " }"
        return Expr(result, code)

    def match(self, value, src, arms, hint, default=None):
        tmp = self.fresh("case")
        target = Expr(value.ty, tmp)
        branches = []
        exhaustive = False
        for labels, guard, body in arms:
            state = self.save()
            checks = []
            narrowed = []
            for label in labels:
                if label.startswith("let "):
                    self.env[label[4:]] = target
                    checks.append("true")
                elif label == "_":
                    checks.append("true")
                elif (
                    label == "null"
                    or label.startswith(('"', 'b"', "-"))
                    or label[0].isdigit()
                    or label in ("true", "false")
                ):
                    checks.append(self.equality(target, literal(label), True).code)
                elif "." in label and self.ty(label.rsplit(".", 1)[0]) in self.c.enums:
                    owner, variant = label.rsplit(".", 1)
                    ty = self.ty(owner)
                    checks.append(
                        self.equality(target, Expr(ty, path(ty) + "::" + rust(variant)), True).code
                    )
                elif self.symbol(label) in self.c.consts:
                    checks.append(self.equality(target, self.const(self.symbol(label)), True).code)
                else:
                    ty = self.ty(label)
                    narrowed.append(ty)
                    checks.append(self.test(target, ty))
            if narrowed and len(narrowed) == len(labels) and (default is None or len(narrowed) == 1):
                self.flow[repr(src)] = union(*narrowed)
            check = " || ".join(checks)
            if guard:
                check = "(" + check + ") && " + self.value(guard, "bool")
                self.narrow(guard, True)
            if check == "true" and not guard:
                exhaustive = True
            want = branches[0][1].ty if not hint and branches and body == ("list", []) else hint
            branches.append((check, self.make(body, want)))
            self.restore(state)
        ty = hint or union(*(v.ty for _, v in branches))
        if all(v.ty == "never" for _, v in branches):
            ty = "never"
        lines = [f"match {value.code} {{"]
        for check, v in branches:
            pat = tmp if check == "true" else tmp + " if " + check
            lines.append(f"{pat} => {self.cast(v,ty).code},")
        if not exhaustive:
            lines.append(default or '_ => unreachable!("non-exhaustive match"),')
        return Expr(ty, "\n".join(lines) + "\n}")

    def store(self, left, right, op):
        if left[0] == "id":
            key = left[1]
            target = self.declared[key]

            def write(val):
                return f"{target.code} = {val};"

        elif left[0] == "field":
            key = left[2]
            obj = self.present(self.make(left[1]))
            ty = self.c.classes[obj.ty][key]
            target = Expr(ty, "")

            def write(val):
                if (obj.ty, key) == ("checker.TypeMapper", "serial"):
                    return f"crate::set_serial({obj.code}, {val});"
                if (obj.ty, key) in ASIDE:
                    return f"set_aside!({obj.code}, {rust(key)}, {val});"
                val = self.port.storing(obj.ty, key, val)
                if key in RARE.get(obj.ty, ()):
                    return f"put_rare!({obj.code}, {rust(key)}, {val}, {path(obj.ty)}Rare);"
                return f"put!({obj.code}, {rust(key)}, {val});"

        elif left[0] == "index":
            obj = self.present(self.make(left[1]))
            if obj.ty.startswith(("map<", "lines<")):
                kt, ty = parts(obj.ty)
                method = "insert"
            elif obj.ty == "uint8array":
                kt, ty, method = "int", "int", "put_byte"
            else:
                kt, ty, method = "int", element(obj.ty), "replace"
            index = self.value(left[2], kt)
            target = Expr(ty, "")

            def write(val):
                return f"{obj.code}.{method}({index}, {val});"

        else:
            raise ValueError("invalid write")
        val = self.fresh_bytes(self.make(right, target.ty), left[2] if left[0] == "field" else left[1])
        if op != "=":
            val = self.arithmetic(self.make(left), val, op[:-1])
        self.flow.pop(repr(left), None)
        return write(self.cast(val, target.ty).code)

    def returning(self, value):
        if self.leaves and not self.control:
            return "break 'early " + value
        return "return " + ("Jump::Return(" + value + ")" if self.control else value)

    def jump(self, kind):
        if self.step is None:
            return "return Jump::" + kind.title()
        if kind == "continue" and self.step:
            return "{ " + self.step + " continue; }"
        return kind

    def forget_assignments(self, node):
        # A nested block restores lexical bindings, but assignments to an
        # enclosing local persist. Its earlier null check no longer applies.
        if self.flow:
            for name in assigned(node):
                self.flow.pop(repr(("id", name)), None)

    def statements(self, stmts, tail, hint):
        lines = []
        for i, s in enumerate(stmts):
            if s[0] == "defer":
                state = self.save()
                self.control.append(True)
                self.step = None
                rest = self.statements(stmts[i + 1 :], tail, hint)
                self.control.pop()
                self.restore(state)
                self.forget_assignments((stmts[i + 1 :], tail))
                # The block is a function of its own. It can't leave this one.
                outer = self.result, self.control, self.step
                self.result, self.control, self.step = "void", [], False
                finish = self.block(s[1], "void")
                self.result, self.control, self.step = outer
                value = self.protected(rest, self.cast(finish, "void").code, None)
                return lines, value
            line = self.statement(s)
            if s[0] in ("eval", "let", "assign"):
                self.forget_assignments(s)
            if line:
                lines.append(line)
        if not tail and stmts and terminates(stmts[-1]):
            value = Expr("never", "")
        elif tail:
            value = self.make(tail, hint)
            if hint and hint != "never":
                value = self.cast(value, hint)
        elif hint and hint != "void":
            value = Expr("never", "unreachable!()")
        else:
            value = UNIT
        return lines, value

    def protected(self, body, finish, handler):
        lines, value = body
        result = value.ty
        if handler:
            e, caught = handler
            result = union(result, caught.ty)
        rt = self.rt(result)
        inner = value.code if value.ty == "never" else "Jump::Next(" + self.cast(value, result).code + ")"
        task = self.fresh("scope")
        body = f"|| -> Jump<{self.rt(self.result)}, {rt}> {{\n" + "\n".join([*lines, inner]) + "\n}"
        if finish:
            # An error in the body runs the deferred block on its way out.
            out = [
                f"let mut {task}_finish = || -> () {{ {finish}; }};",
                f"let mut {task}_node = Scope::deferred(&mut {task}_finish);",
                f"{task}_node.enter();",
                f"let {task} = ({body})();",
                f"{task}_node.finish();",
            ]
            wrap = "{}"
        else:
            out = [f"let {task} = protect({body});"]
            wrap = "Ok({})"
        out.append(f"match {task} {{")
        out.append(
            wrap.format("Jump::Next(_)") + " => unreachable!(),"
            if result == "never"
            else wrap.format("Jump::Next(v)") + " => v,"
        )
        out.append(wrap.format("Jump::Return(v)") + " => " + self.returning("v") + ",")
        for k in ("break", "continue"):
            jump = self.jump(k) if self.step is not False else "unreachable!()"
            out.append(wrap.format(f"Jump::{k.title()}") + f" => {jump},")
        if handler:
            out.append(f"Err({e}) => {self.cast(caught,result).code},")
        out.append("}")
        return Expr(result, "{\n" + "\n".join(out) + "\n}")

    def block(self, x, hint):
        state = self.save()
        lines, value = self.statements(x[1], x[2], hint)
        self.restore(state)
        if value.ty != "void" or value.code != "()":
            lines.append(value.code)
        return Expr(value.ty, "{\n" + "\n".join(lines) + "\n}")

    def statement(self, s):
        mode, *args = s
        if mode == "comments":
            return "\n".join(
                "//" + line.lstrip("/").replace("BAML runtime", "source runtime") for line in args[0]
            )
        if mode == "let":
            name, annotation, x, other = args
            key = rust(name)
            ty = self.ty(annotation) if annotation else None
            val = self.fresh_bytes(self.make(x, ty), name)
            if x == ("list", []) and name in self.pushed:
                val = Expr(val.ty, val.code.replace("new_list::", "list_to_push::"))
            if name in self.pushed and val.ty.endswith("[]") and val.code.count(".slice(") == 1:
                if x[0] == "call" and x[1][0] == "field" and x[1][2] == "slice":
                    val = Expr(val.ty, val.code.replace(".slice(", ".slice_to_push("))
            init = ""
            if other:
                branch = self.value(other, "void")
                slot = self.fresh("subject")
                init = f"let {slot} = {val.code};\n"
                val = Expr(val.ty, slot)
                init += "if !(" + self.test(val, ty) + ") " + braced(branch) + "\n"
            value = self.cast(val, ty)
            self.env[name] = self.declared[name] = Expr(value.ty, key)
            self.flow.pop(repr(("id", name)), None)
            if value.ty == "never":
                return value.code + ";"
            annotation = (
                ": " + self.rt(value.ty)
                if ("->" not in value.ty and (ty or value.code == "None"))
                else ""
            )
            return f"{init}let {self.binding(name)}{annotation} = {value.code};"
        if mode == "eval":
            x = args[0]
            code = self.make(x, "void")
            if x[0] == "if" and not x[3] and terminates(x[2]):
                self.narrow(x[1], False)
            return code.code + ";"
        if mode == "assign":
            code = self.store(args[1], args[2], args[0])
            # The items that come next take the place of those that the copy leaves out.
            if args[1][0] == "id" and args[1][1] in self.pushed and code.count(".slice(0i64, ") == 1:
                code = code.replace(".slice(0i64, ", ".prefix(")
            return code
        if mode == "return":
            val = self.make(args[0], self.result)
            if val.ty == "never":
                return val.code + ";"
            return self.returning(self.cast(val, self.result).code) + ";"
        if mode == "throw":
            return "raise(" + self.value(args[0]) + ");"
        if mode in ("break", "continue"):
            return self.jump(mode) + ";"
        if mode in ("for", "loop"):
            # Even the condition can observe a value written by the last iteration.
            self.forget_assignments(s)
            state = self.save()
            room = ""
            if mode == "for":
                name, items, body = args
                arr = self.present(self.make(items))
                if arr.ty.endswith("[]"):
                    ty = element(arr.ty)
                    # A list that is only walked needs no place in the heap.
                    fixed = re.fullmatch(r"crate::list\((\[.*\])\)", arr.code, re.S)
                    iterator = fixed[1] if fixed else f"{arr.code}.walk()"
                elif arr.ty == "uint8array":
                    ty = "int"
                    iterator = f"{arr.code}.octets()"
                elif arr.ty.startswith("map<"):
                    ty = parts(arr.ty)[0]
                    iterator = f"{arr.code}.keys().walk()"
                else:
                    raise ValueError("iteration over " + pretty(arr.ty))
                self.env[name] = self.declared[name] = Expr(ty, rust(name))
                self.flow.pop(repr(("id", name)), None)
                self.step = ""
                if re.fullmatch(r"\(?\w+(\.get\(\)\.\w+)*(\)\.unwrap\(\))?", arr.code) and arr.ty.endswith("[]"):
                    room = self.make_room(body, arr.code)
                result = room + f"for {self.binding(name)} in {iterator} " + braced(
                    self.value(body, "void")
                )
            else:
                init, test, step, body = args
                start = self.statement(init) if init else ""
                condition = self.value(test, "bool") if test else "true"
                self.narrow(test, True)
                self.step = self.statement(step) if step else ""
                if test and test[:2] == ("binary", "<") and self.counts(test[3]):
                    room = self.make_room(body, self.make(test[3][1][1]).code)
                block = self.value(body, "void")
                result = room + f"while {condition} {{\n{block};\n{self.step}\n}}"
                if start:
                    result = "{\n" + start + "\n" + result + "\n}"
            self.restore(state)
            return result
        raise ValueError("unknown statement " + mode)

    def counts(self, x):
        """Whether an expression is the length of a list in a local variable."""
        if x[0] != "call" or x[1][0] != "field" or x[1][2] != "length" or x[1][1][0] != "id":
            return False
        return self.env.get(x[1][1][1], UNIT).ty.endswith("[]")

    def make_room(self, body, items):
        """Room for one more item for each of `items` in the lists that the loop's body fills."""
        return "".join(
            f"{self.env[name].code}.expect({items}.length());\n"
            for name in dict.fromkeys(always_pushed(body))
            if name in self.env and self.env[name].ty.endswith("[]")
        )

    def catch(self, x, name, arms, context, op, hint):
        state = self.save()
        self.control.append(True)
        self.step = None
        body = self.make(x, hint)
        if hint == "void":
            body = self.cast(body, "void")
        self.control.pop()
        self.restore(state)
        state = self.save()
        err = rust(name)
        self.env[name] = Expr("baml.errors.InvalidArgument", err)
        if context:
            self.env[context] = Expr("baml.errors.Context", err)
        handled = self.match(self.env[name], ("id", name), arms, hint, f"_ => raise({err}),")
        self.restore(state)
        return self.protected(([], body), "", (err, handled))

    def closure(self, params, result, block, hint):
        state = self.save()
        argtypes = []
        want = self.ty(result) if result else None
        if hint and "->" in hint:
            names, want = hint.split("->")
            argtypes = list(split(names[1:-1], ","))
        old = self.result, self.control
        self.result, self.control, self.step = want or "void", [], False
        args, types = [], []
        for i, (name, ty) in enumerate(params):
            arg = self.ty(ty) if ty else argtypes[i]
            types.append(arg)
            args.append(rust(name) + ": " + self.rt(arg))
            self.env[name] = self.declared[name] = Expr(arg, rust(name))
        body = self.make(block, want)
        self.result, self.control = old
        self.restore(state)
        ty = "(" + ",".join(types) + ")->" + body.ty
        return Expr(
            ty, "&|" + ", ".join(args) + "| -> " + self.rt(body.ty) + " { " + body.code + " }"
        )

    def spawn(self, limit, block, hint):
        want = parts(bare(hint))[0] if hint and hint.startswith("baml.future.Future<") else None
        old = self.result, self.control, self.step
        self.result, self.control, self.step = want or "void", [], False
        body = self.make(block, want)
        if not want and body.ty != "void" and "Jump<" in body.code:
            self.result = body.ty
            body = self.make(block, body.ty)
        self.result, self.control, self.step = old
        ty = future(body.ty)
        permit = "Some(" + self.env[limit].code + ")" if limit else "None"
        return Expr(ty, f"spawn({permit}, move || -> {self.rt(body.ty)} {{ {body.code} }})")

    def external_field(self, r, key):
        if r.ty == "baml.fs.DirEntry":
            return Expr("string" if key == "name" else "bool", r.code + "." + key)
        if r.ty == "baml.sys.Subprocess":
            return Expr(
                "baml.sys.WritePipe?" if key == "stdin" else "baml.sys.ReadPipe?", r.code + "." + key
            )
        if r.ty == "baml.sys.Status":
            return Expr("int", r.code + "." + key)
        raise ValueError(f"unknown OS field {r.ty}.{key}")

    def builtin(self, name, r, args, targs, hint):
        t = r.ty if r else ""
        named = {k: x for k, x in args if k}
        args = [x for _, x in args]
        base = (
            t
            if t in PRIMITIVES or t.startswith("baml.")
            else "list" if t.endswith("[]") else "map" if t.startswith("map<") else t
        )
        self.port.intrinsics[(base, name)] += 1

        def values(*wants):
            return ", ".join(
                self.value(a, wants[i] if i < len(wants) else None) for i, a in enumerate(args)
            )

        def native(result, method, *wants, fail=False):
            supplied = values(*wants)
            receiver = r.code + "." if r else ""
            code = receiver + method + "(" + supplied + ")"
            return Expr(result, f"ok({code})" if fail else code)

        if not r:
            if name == "baml.sys.panic":
                return Expr(
                    "never", f"panic_at({LITERALS.text(json.dumps(self.sig.key))}, {values('string')})"
                )
            if name in ("float.nan", "float.inf"):
                return Expr("float", "f64::NAN" if name == "float.nan" else "f64::INFINITY")
            if name in ("float.parse", "int.parse", "bigint.parse"):
                ty = name.split(".")[0]
                text = args[0]
                if ty == "float" and text[0] == "call" and text[1][0] == "field" and text[1][2] == "to_string":
                    whole = self.make(text[1][1])
                    if whole.ty == "int":
                        return Expr("float", f"({whole.code} as f64)")
                return native(ty, "parse_" + ty, "string", fail=True)
            if name in (
                "uint8array.from_hex",
                "uint8array.from_array",
                "uint8array.zeroes",
                "string.from_utf8",
                "string.from_code_points",
            ):
                ty, method = name.split(".")
                return native(ty, method, fail=True)
            if name == "baml.json.decode":
                ty = self.ty(targs[0])
                self.port.json_in.add(ty)
                return native(ty, f"decode::<{self.rt(ty)}>", "string", fail=True)
            if name == "baml.json.stringify":
                x = self.make(args[0])
                self.port.json_out.add(x.ty)
                return Expr("string", f"ok(encode({x.code}))")
            if name == "baml.sync.Semaphore.new":
                return native("baml.sync.Semaphore", "semaphore", "int", fail=True)
            if name == "baml.time.Instant.now":
                return Expr("baml.time.Instant", "Tick::now()")
            if name == "baml.time.Duration.from_milliseconds":
                return Expr("baml.time.Duration", f"Big(({values('int')} as i128) * 1000000)")
            if name == "baml.time.Duration.from_nanoseconds":
                return Expr("baml.time.Duration", values("bigint"))
            if name == "baml.sys.sleep":
                return native("void", "sleep", fail=True)
            if name == "baml.sys.current_dir":
                return native("string", "current_dir", fail=True)
            if name in ("baml.env.get", "baml.env.get_or_panic"):
                return native(
                    "string?" if name.endswith(".get") else "string",
                    "env_" + name.rsplit(".", 1)[1],
                    "string",
                    fail=True,
                )
            if name in ("baml.sys.run", "baml.sys.exec"):
                args = args[:2]
                return native("baml.sys.Output", "command_output", "string", "string[]", fail=True)
            if name == "baml.sys.subprocess":
                if named:
                    args = [
                        args[0],
                        named.get("args", args[1]),
                        named.get("stdin", ("literal", '""')),
                        named.get("stdout", ("literal", '""')),
                    ]
                return native(
                    "baml.sys.Subprocess",
                    "subprocess",
                    "string",
                    "string[]",
                    "string",
                    "string",
                    fail=True,
                )
            if name == "baml.future.all_settled":
                return native(future("void"), "settle_all")
            if name == "baml.future.__await_any":
                return native("void", "await_one")
            if name.startswith("baml.fs."):
                method = name.split(".")[-1]
                if method == "mkdir":
                    if (
                        len(args) != 2
                        or args[1][0] != "new"
                        or dict(args[1][2]).get("recursive") != ("literal", "true")
                    ):
                        raise ValueError("expected recursive directory creation")
                    args = args[:1]
                result = {
                    "mkdir": "void",
                    "write": "void",
                    "symlink": "void",
                    "remove_dir_all": "void",
                    "open": "baml.fs.File",
                    "read": "string",
                    "read_dir": "baml.fs.DirEntry[]",
                    "exists": "bool",
                }[method]
                return native(result, "fs_" + method, "string", "string", fail=True)
            if name == "baml.regex.new":
                return native("baml.regex.Regex", "regex_new", "string", "bool", fail=True)
            raise ValueError("static function " + name)
        if name in ("collect", "upcast"):
            return r
        if name == "to_string":
            if t == "baml.errors.StackTrace":
                return Expr("string", r.code + ".join(" + LITERALS.text('"\\n"') + ")")
            if t == "string":
                return r
            return Expr("string", f"crate::display({r.code})")
        if name in ("length", "byte_length"):
            return native("int", name)
        if name == "concat":
            return native(t, "concat", t)
        if name == "slice":
            return native(t, "slice" if len(args) == 2 else "suffix", "int", "int")
        if t.endswith("[]"):
            item = element(t)
            if name == "remove_at":
                return native(item, "remove_at", "int")
            if name == "sort":
                return native("void", "sort")
            if name == "push":
                return native("void", "push", item)
            if name in ("pop", "at"):
                result = native(optional(item), name, "int")
                return Expr(result.ty, result.code + ".flatten()") if item.endswith("?") else result
            if name == "includes" and item == "uint8array":
                return native("bool", "includes_bytes", item)
            if name == "includes" and (item == "bigint" or self.port.structural(item)):
                return native("bool", "includes_value", item)
            if name in ("includes", "index_of"):
                return native("bool" if name == "includes" else "int?", name, item)
            if name == "sort_by":
                return native("void", "sort_by", "(int,int)->baml.ops.Ordering")
            if name == "map":
                ty = element(bare(hint)) if hint and bare(hint).endswith("[]") else item
                return native(seq(ty), "map_items", f"({item})->{ty}")
            if name in ("reverse", "clone"):
                return native(t, rust(name))
            if name in ("remove", "truncate", "clear"):
                return native("void", name, "int")
            if name == "join":
                return native("string", "join", "string")
        if t.startswith("lines<") and name == "get":
            return native(optional(parts(t)[1]), "lookup", "int")
        if t.startswith("map<"):
            key, val = parts(t)
            if name == "get":
                result = native(optional(val), "lookup", key)
                return Expr(result.ty, result.code + ".flatten()") if val.endswith("?") else result
            if name in ("keys", "values"):
                result = seq(key if name == "keys" else val)
                return native(result, name)
            if name in ("has", "delete"):
                return native("bool", name, key)
            if name == "set":
                return native("void", "insert", key, val)
            if name == "clear":
                return native("void", "clear")
        if t == "uint8array":
            if name == "push":
                return native("void", "push_byte", "int", fail=True)
            if name in ("to_hex", "to_array"):
                return native("string" if name == "to_hex" else "int[]", name)
            if name in ("includes", "index_of", "at"):
                return native("bool" if name == "includes" else "int?", name, "int")
            if name in ("starts_with", "ends_with", "contains"):
                return native("bool", name, "uint8array")
        if t == "string":
            if name in ("to_lower_case", "to_upper_case"):
                return native(t, name)
            if name == "code_point_at":
                return native("int?", name, "int")
            if name == "to_code_points":
                return native("int[]", name)
            if name == "repeat":
                return native("string", name, "int", fail=True)
            if name == "to_utf8":
                return native("uint8array", name)
            if name in ("trim", "to_lowercase", "to_uppercase", "replace", "replace_all"):
                return native(t, name, "string", "string")
            if name in ("starts_with", "ends_with", "includes", "contains", "index_of", "split"):
                result = "int?" if name == "index_of" else "string[]" if name == "split" else "bool"
                return native(result, name, "string")
            if name == "code_points":
                return native("int[]", name)
        if t == "bigint" and name in ("max", "min", "abs"):
            return native(t, "big_" + name, t)
        if t in ("bigint", "int", "float"):
            if t == "float" and name == "sqrt":
                return Expr(t, f"float_sqrt({r.code})")
            if t == "int" and name == "abs":
                return Expr(t, f"({r.code}).checked_abs().unwrap()")
            if name in (
                "min",
                "max",
                "abs",
                "signum",
                "trunc",
                "is_nan",
                "is_infinite",
                "floor",
                "ceil",
                "round",
                "sqrt",
                "powf",
            ):
                result = "bool" if name.startswith("is_") else t
                return Expr(result, f"({r.code}).{name}({values(t)})")
            if name in ("to_int", "itrunc"):
                return Expr(
                    "int", f"ok(to_int({r.code}))" if name == "to_int" else f"float_to_int({r.code})"
                )
            if name in ("ilog", "pow"):
                return native(t, "big_" + name, t, fail=True)
            if name == "cmp":
                return Expr("baml.ops.Ordering", f"({r.code}).cmp(&({values('int')}))")
        if t.startswith("baml.future.Future<"):
            if name in ("cancel", "is_settled"):
                return native("bool" if name == "is_settled" else "void", name)
        if t.startswith("baml."):
            if name in ("write", "flush", "close", "kill", "read", "bytes", "lines", "next", "wait"):
                types = {
                    "write": "void",
                    "flush": "void",
                    "close": "void",
                    "kill": "void",
                    "read": "uint8array?",
                    "bytes": "uint8array",
                    "lines": "baml.sys.ReadPipeLines",
                    "next": "string|baml.iter.Done",
                    "wait": "baml.sys.Status",
                }
                return native(types[name], name, fail=name not in ("lines",))
            if name in ("elapsed", "to_nanoseconds"):
                return Expr(
                    "baml.time.Duration" if name == "elapsed" else "bigint",
                    r.code + (".elapsed()" if name == "elapsed" else ""),
                )
            if name == "ok":
                return Expr("bool", "(" + r.code + ".exit_code == 0)")
            if name == "has_match":
                return native("bool", name, "string")
        raise ValueError(f"unresolved call {pretty(base)}.{name}/{len(args)}")

    @staticmethod
    def check_order(match, cases):
        """Stop unless a match over an enum gives each case its place in the declaration."""
        numbers = [(arm[0], arm[-1]) for arm in match[2]]
        if numbers != [([f"Kind.{case}"], ("literal", str(i))) for i, case in enumerate(cases)]:
            raise ValueError(f"not the order of the cases: {pretty(str(match[2][:3]))}")

    def table(self):
        """The body of a function that only has a number or an answer for each member of an enum."""
        sig = self.sig
        if len(sig.args) != 1 or sig.result not in ("int", "bool") or sig.fn.body[1] or not sig.fn.body[2]:
            return None
        (key, ty, _), (kind, *rest) = sig.args[0], sig.fn.body[2]
        if ty not in self.c.enums or kind != "match" or rest[0] != ("id", key):
            return None
        values = {}
        for labels, guard, body in rest[1]:
            if guard or body[0] != "literal" or not isinstance(body[1], str):
                return None
            for label in labels:
                values.setdefault(label.rsplit(".", 1)[-1], body[1])
        cases = list(self.c.enums[ty])
        if not set(values) <= {*cases, "_"} or any(it not in values and "_" not in values for it in cases):
            return None
        numbers = [values.get(it, values.get("_")) for it in cases]
        item = "i64" if sig.result == "int" else "bool"
        return (
            f"static TABLE: [{item}; {len(cases)}] = [{', '.join(numbers)}];\n"
            f"TABLE[{rust(key)} as usize]"
        )

    def function(self, early=False):
        sig = self.sig
        names = []
        for key, ty, _ in sig.args:
            names.append(f"{self.binding(key)}: {self.rt(self.special(ty))}")
        stem = fn_name(sig) if not self.spec else self.port.generics[sig.key, self.spec][1]
        decl = "pub fn " + stem + "(" + ", ".join(names) + ") -> " + self.rt(self.result)
        native = NATIVE.get(sig.key)
        if native:
            args = ", ".join(rust(key) for key, _, _ in sig.args)
            if native == "kind_number":
                self.check_order(sig.fn.body[2], self.port.c.enums[sig.args[0][1]])
            return f"#[inline(always)]\n{decl} {{ crate::{native}({args}) }}\n"
        table = self.table()
        if table:
            return f"#[inline(always)]\n{decl} {{\n{table}\n}}\n"
        self.unchanged = unchanged(sig.fn.body)
        if sig.key in LENDERS:
            self.unchanged.update(lent(sig.fn.body))
        self.pushed = set(pushed(sig.fn.body))
        if sig.key in EARLY and not early:
            Lower(self.port, sig, self.spec).function(early=True)
            args = ", ".join(rust(key) for key, _, _ in sig.args)
            first = f"#[inline(always)]\n{decl} {{ early_{stem}!({args}) }}\n"
            decl = decl.replace("pub fn " + stem, "pub fn " + stem + "_rest")
            lines, val = self.statements(sig.fn.body[1], sig.fn.body[2], self.result)
            body = "\n".join(lines)
            # It has one caller, so the compiler would move it back.
            return f"{first}#[inline(never)]\n{decl} {{\n{body}\n{val.code}\n}}\n"
        if early:
            self.leaves = True
            code = [it for it in sig.fn.body[1] if it[0] != "comments"]
            lines, _ = self.statements(code[: EARLY[sig.key]], None, "void")
            args = ", ".join(rust(key) for key, _, _ in sig.args)
            given = "\n".join(f"let {name} = ${rust(key)};" for name, (key, _, _) in zip(names, sig.args))
            slots = ", ".join(f"${rust(key)}:expr" for key, _, _ in sig.args)
            body = "\n".join(lines)
            self.port.early[stem] = (
                f"macro_rules! early_{stem} {{ ({slots}) => {{ 'early: {{\n"
                f"{given}\n{body}\n{rust(sig.ns)}::{stem}_rest({args})\n}} }}; }}"
            )
            return None
        lines, val = self.statements(sig.fn.body[1], sig.fn.body[2], self.result)
        before = "#[inline(always)]\n" if sig.key in INLINE else ""
        if sig.key == "api.CallbackTransport.register":
            # The write admission covers both spawning the task and storing its handle.
            # A native worker can start before its parent stores that handle.
            lines.insert(0, """
                // A client write receipt must belong to the published writer.
                // Otherwise the reader can await the previous writer and block
                // on the pipe with a request still in the deferred queue.
                if kind == 2 && shared() {
                    self_.get().write_admission.hold(|| ());
                }
            """)
        if sig.key == "watch_host.Mutex.lock":
            lines.insert(0, "before_mutex_lock();")
        if sig.key == "watch_host.Mutex.unlock":
            lines.append("after_mutex_unlock();")
        if sig.key in ("parser.resolve_jsdoc", "ast.eager_jsdoc"):
            # BAML can finish this code without yielding. Native threads can
            # race between the lookup and publication of a lazy comment.
            args = ", ".join(rust(key) for key, _, _ in sig.args)
            before = f"""
                // Serialize lazy lookups with publication on the same file.
                // resolve_jsdoc calls eager_jsdoc only for non-lazy files.
                {decl} {{
                    if shared() && file.get().has_lazy_jsdoc {{
                        return file.get().jsdoc_admission.hold(|| {stem}_worker({args}));
                    }}
                    {stem}_worker({args})
                }}
            """
            decl = decl.replace("pub fn " + stem, "fn " + stem + "_worker")
        if sig.key in ONCE:
            args = ", ".join(rust(key) for key, _, _ in sig.args)
            before = f"{decl} {{ once({ONCE.index(sig.key)}, || {stem}_worker({args})) }}\n"
            decl = decl.replace("pub fn " + stem, "fn " + stem + "_worker")
        if sig.key == "checker.CheckerHost.matches_pattern":
            # A union can test millions of pairs. Run the exact necessary
            # condition from template_matching.baml before allocating frames.
            lines.insert(1, """
                // Test the fixed text first, before building a relation for every pair.
                let source = type_.get();
                let target = pattern.get();
                if source.flags as i64 & checker::type_bit(checker::TypeFlag::StringLiteral) != 0
                    && target.flags as i64 & checker::type_bit(checker::TypeFlag::TemplateLiteral) != 0
                    && is::<Id<checker::LiteralType>>(source.data)
                    && is::<Id<checker::TemplateLiteralType>>(target.data)
                {
                    let value = unpack::<Id<checker::LiteralType>>(source.data).get().value;
                    let parts = unpack::<Id<checker::TemplateLiteralType>>(target.data).get().texts;
                    if let (Some(text), Some(parts)) = (value, parts) {
                        let n = parts.length();
                        if is::<Bytes>(text) && n > 0
                            && !unpack::<Bytes>(text).fits_template(parts.item(0), parts.item(n - 1))
                        {
                            // Keep the original initialization check even on early rejection.
                            checker::checker_type_services(checker);
                            return false;
                        }
                    }
                }
            """)
        body = "\n".join(lines)
        if sig.result in ("checker.ConstrainedType", *FIRST) and val.code.startswith("alloc("):
            args = ", ".join(rust(key) for key, _, _ in sig.args)
            record = decl.replace(stem, stem.replace("_data", "_record")).replace(self.rt(self.result), path(self.result))
            before = f"#[inline(always)]\n{record} {{\n{val.code.removeprefix('alloc(')[:-1]}\n}}\n"
            return f"{before}{decl} {{ alloc({stem.replace('_data', '_record')}({args})) }}\n"
        return f"{before}{decl} {{\n{body}\n{val.code}\n}}\n"


def braced(code):
    return code if code.startswith("{") and code.endswith("}") else "{ " + code + " }"


def translate():
    p = Port(Catalog())
    Lower.namespaces = {ns for ns, _ in p.c.files.values()}
    work = [(sig, "") for sig in p.c.index if not sig.fn.generic and sig.ns != "identity"]
    generated = 0
    for sig, spec in work:
        try:
            out = Lower(p, sig, spec).function()
            p.functions[id(sig.fn), spec] = out
        except (ValueError, KeyError, AssertionError, IndexError) as error:
            p.note(type(error).__name__ + ": " + str(error)[:260], sig.location + " " + sig.key)
        if len(p.generics) > generated:
            work.extend((v[0], k[1]) for k, v in list(p.generics.items())[generated:])
            generated = len(p.generics)
    print(f"{len(p.functions)} / {len(work)} definitions, {len(p.stores)} collection types")
    print(f"{sum(p.unhandled.values())} problems in {len(p.unhandled)} groups")
    out = ROOT / "target"
    out.mkdir(exist_ok=True)
    (out / "arithmetic.txt").write_text(
        "\n".join(f"{ns} {op} {v}" for (ns, op), v in sorted(p.casts.items()))
    )
    (out / "issues.txt").write_text(
        "".join(f"{n:6} {k} :: {p.examples[k]}\n" for k, n in p.unhandled.most_common())
    )
    (out / "builtins.txt").write_text(
        "".join(f"{n:6} {pretty(t)}.{k}\n" for (t, k), n in p.intrinsics.most_common())
    )
    (out / "generic.txt").write_text("\n".join(map(str, p.generics)))
    return p


if __name__ == "__main__":
    p = translate()
    print((ROOT / "target/issues.txt").read_text()[:2600])
    print("JSON", sorted(p.json_in), sorted(p.json_out))
    print("interfaces", len(p.used_ifaces), "pools", len(p.stores))
    sys.exit(bool(p.unhandled))
