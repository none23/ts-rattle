# Source attribution

This repository translates the production compiler from
[ts-baml at ee21f18d](https://github.com/none23/ts-baml/tree/ee21f18d6ba65140c28d6db0c9d1dec782c93a68).
The Python OS transport is adapted from its launchers. Each translated source
module names its original BAML file. The declaration libraries in `lib/` are
from the Microsoft revision below. This repository preserves the original
upstream notices and licenses.

## Attribution from ts-baml

The paths and implementation notes below refer to that BAML checkout.

`baml_src/ns_effect_*` ports the Effect-TS diagnostics, configuration and editor
extensions from the pinned ts-rust Effect implementation and Effect-TS/tsgo
`47cb1ed7704aff44cacaa0f4d2ef24de990cba0e` (0.51.1). The TypeScript compiler
continues to use the separate Microsoft pin in `UPSTREAM.json`. These additions
are covered by [ts-rust-LICENSE.txt](ts-rust-LICENSE.txt) and
[Effect-tsgo-LICENSE.txt](Effect-tsgo-LICENSE.txt).

`baml_src/ns_text/positions.baml` adapts the line-start and position algorithms
from Microsoft TypeScript and ts-rust at the commits in
[UPSTREAM.json](../UPSTREAM.json). The BAML translation uses byte arrays and
a BAML UTF-8 width decoder instead of Rust strings, Go iterators, or `memchr`.
`tests/oracle/src/upstream.rs` retains two Rust reference functions verbatim.
The reference executable is development tooling and is never linked into the
BAML implementation.

`baml_src/ns_scanner/` ports lexical scanning and regex validation from the
pinned Microsoft TypeScript scanner. Its generated token kinds, keyword map,
flags, Unicode identifier ranges, and regex property names come from that
revision's `tsc/internal/ast`, `scanner`, and `stringutil` sources. The generator
records the input hashes in `tests/scanner-oracle/source-hashes.json`.
`tests/scanner-oracle/main.go` adapts the unmodified upstream scanner to a
development-only JSON protocol; its downloaded checkout stays in `.tools/`.

`baml_src/ns_text/spelling.baml` ports TypeScript's bounded spelling-suggestion
algorithm. `case.baml` and `case_generated.baml` preserve the Go oracle's Unicode
simple case behavior. `scripts/generate-go-case-tables.py` derives those tables
from the pinned Go toolchain and records the source hash in the generated file.
`js_case.baml`, `js_case_generated.baml`, and `js_string_encoding.baml` follow
the native compiler's JavaScript casing and surrogate helpers. The JavaScript
case generator reads the pinned `stringutil/js_case_generated.go` Unicode 15.1
tables and records its hash. These tables retain the upstream Unicode license
in [TypeScript-NOTICE.txt](TypeScript-NOTICE.txt).

`baml_src/ns_ast/` and `baml_src/ns_parser/` derive syntax kinds, node flags,
node payloads, and parsing behavior from the same Microsoft revision. BAML
reference objects hold the AST and its parent links; Go's arenas and pools
are implementation details of the reference, not native dependencies.

`baml_src/ns_locale/` adapts locale validation from `golang.org/x/text` v0.42.0,
the dependency pinned by the Microsoft reference. It preserves the parser's
language/region/script registries, canonical aliases, legacy tags, and extension validation.
`scripts/generate-locale-tables.py` records the source hashes in the generated
registry. The implementation exposes canonical tags and partial parse results.

`baml_src/ns_diagnostics/` derives message metadata and English text from the
pinned Microsoft diagnostic catalog. Its formatter follows TypeScript's numeric
placeholder replacement and Go's `strings.ToValidUTF8` argument handling.
`scripts/generate-diagnostic-messages.py` records the catalog's source hash.
Structured diagnostics adapt `ast/diagnostic.go` and the compiler's sorting and
related-information merge. Explicit stacks replace recursive chain comparisons.
Source-file metadata preserves the native content-mapper lookup and clone rules.

`baml_src/ns_spanmap/` and `baml_src/ns_text/range.baml` port TypeScript's span
mapping and text-range behavior. Reverse lookup uses a sorted segment array
instead of the native interval tree, retaining projection order and boundaries.

`baml_src/ns_sourcemap/` ports `tsc/internal/sourcemap/decoder.go` and
`generator.go` at the Microsoft pin in `UPSTREAM.json`. The BAML decoder uses
explicit signed 64-bit wrapping; the generator keeps pending and committed
mappings and reuses the existing path helpers. The dedicated oracle adds an
untracked inspection bridge to byte-identical copies of those two files in its
own reference checkout with tracked sources unchanged. Native code is development
tooling and is not called by the BAML implementation.

`baml_src/ns_compiler/` ports project-reference loading, declaration redirects,
file metadata, import-resolution mode selection, root/reference lookup, and
library replacement and ordering from Microsoft's compiler. File scheduling and
graph collection adapt `filesparser.go`, with explicit stacks for dependency
traversal. Include records and casing diagnostics follow `fileInclude.go` and
`includeprocessor.go`; duplicate-file metadata follows `fileloader.go`.
The program file loader and mapper failure policy also adapt `fileloader.go`;
compiler host contracts derive from `host.go`. `ns_contentmapper/transform.baml`
ports canonical and supplemental parsing from `contentmapper/transform.go`.
Implicit imports and script-kind selection follow the native AST and core helpers.

`baml_src/ns_hash/xxh3.baml` adapts the default-secret, zero-seed XXH3-128
implementation from `github.com/zeebo/xxh3` v1.1.0, the version pinned by the
native compiler. BAML big integers supply unsigned 64-bit arithmetic with
explicit masking. The scalar stripe loops replace the native SIMD paths.
Mapper fingerprints and declared-option serialization follow
`contentmapper/contentmapper.go` and the native compiler-option JSON tags.

`baml_src/ns_options/` derives option storage, declarations, defaults, and
command-line parsing from the pinned Microsoft `core` and `tsoptions` packages.
The BAML file-reader interface supplies response-file contents without linking
the Go reference into the implementation.

`baml_src/ns_jsnum/` ports the native compiler's `jsnum` package.
Its floating-point power helpers also adapt Go 1.27.1's `math/pow.go`,
`math/log_amd64.s`, `math/exp_amd64.s`, `math/log10.go`, and binary scaling
semantics. The BAML implementation reproduces the amd64 path with FMA enabled.
Integer significands provide single-rounding fused arithmetic without custom
native code. These Go-derived algorithms remain covered by the Go license below.

`baml_src/ns_evaluator/` ports the native compiler's constant evaluator and
value conversion helpers. Explicit frames replace recursive expression evaluation.
Outer-expression classification follows the corresponding native AST helpers.

`baml_src/ns_checker/` derives its flags, type payloads, signatures, allocation,
literal caches, type queries, ordering, union construction, and type mappers from the pinned Microsoft checker's `types.go`,
`checker.go`, `utilities.go`, and `mapper.go`. Candidate storage, cloning, cache
clearing, and merge rules follow `inference.go`. Mutable BAML objects preserve type
identity and shared caches; explicit tasks replace recursive mapper, pattern-type,
comparison traversal, named-union collection, and union mapping. Literal
regularization follows the native union cache behavior.
Cached and deferred type references, reference cloning, and list/alias instantiation
follow `checker.go`, preserving cache ownership and shared argument arrays.
Tuple target construction, normalization, array creation, and tuple syntax helpers
also follow `checker.go`. Explicit frames replace recursive union expansion while
preserving native size guards, member allocation, and caches. Transient symbol
creation follows the checker; check flags are generated from `ast/checkflags.go`.
Type-variable detection and non-generic alias classification also follow
`checker.go`, with explicit traversal frames and nullable symbol declaration lists.
Substitution caches, `NoInfer` retention, and substitution intersections also follow
`checker.go`, with explicit traversal for nested retention queries. Resolution
tracking preserves the native stack boundaries, cached-property checks, and cycle
invalidation rules. Type reduction follows the same checker's discriminant,
private-property, mapped-object, and reduced-union rules, using explicit frames
for nested union reduction.
Intersection collection, redundant-supertype removal, and primitive-union
intersection follow `checker.go`, with an explicit stack for nested intersections.
Intersection construction, constraint reduction, nullable factoring, union
products, and origin/cache handling also follow `checker.go`. Explicit frames
replace recursive construction while retaining allocation and reduction order.
Index-type construction, property key collection, mapped key renaming, key lower
bounds, and known tuple keys follow `checker.go` and `relater.go`. Explicit frames
replace recursive key traversal while retaining caches, aliases, and origins.
Indexed-access deferral, construction, caching, string-only signature checks,
actual type-variable normalization, and applicable index selection follow
`checker.go`. Explicit stacks replace recursive normalization and signature checks.
Apparent types, homomorphic mapped-type bounds, and `this` argument substitution
follow `checker.go`. Explicit frames replace their mutual recursion while retaining
mapped/intersection caches and reference creation order.
Base-constraint traversal, circularity and recursion limits, generic tuple bounds,
and mapped-type modifier queries follow `checker.go`. Explicit frames retain
constraint cache writes and native constructor order.
Immediate, indexed, simplified, conditional, and distributive constraints and
tuple slice/rest element aggregation also follow `checker.go`, with explicit
frames and the native branch and constraint cache order.
Generic object/index flags and mapped-type classification also follow `checker.go`.
The traversal stack retains native cache writes and constraint/name query order.
Template construction, span normalization, interning, and size guards follow
`checker.go`; explicit stacks replace recursive union expansion and span folding.
Whole-type string mapping and template-span casing also follow `checker.go`, with
explicit frames for nested unions and templates and identity-based cache entries.
Template matching follows `relater.go`; numeric-string validation follows
`utilities.go` and the native scanner. Template inference, placeholder validation,
and string-mapping membership also follow `relater.go`, with explicit frames for
intersection placeholders and nested matches. Recursion identities, nesting checks, and
excess-property target queries follow `relater.go`, with explicit traversal stacks.
Primitive relation checks and enum comparison also follow `relater.go`, including
unknown-like union flags, directional enum caches, and diagnostic retry behavior.
Type facts and type-kind queries follow `checker.go`. The fact constants are
generated from that file alongside the groups in `types.go`.
Contextual-literal queries, falsy parts, and constraint declarations also follow
`checker.go`, with an explicit stack for nested contextual types.
The flag generator also emits fixtures that reference the native constants directly.
Cache keys retain the native length prefixes, identity encodings, markers,
and XXH3-128 hashing. A byte array replaces the native builder's inline buffer.
Checker construction, global merging, missing-global reporting, and spelling
suggestions follow `checker.go`; `scripts/generate-feature-libs.py` derives the lib
feature map from `utilities.go`. Program semantic diagnostics follow `program.go`.

`baml_src/ns_printer/strings.baml` ports native literal escaping from
`printer/utilities.go`. JavaScript string decoding in `ns_text/js_string.baml`
follows `stringutil/util.go`, including its lone-surrogate byte representation.
`baml_src/ns_printer/text_writer.baml` ports the emit text writer, the
trailing-semicolon deferring writer, and the single-line string writer from
`printer/textwriter.go`, `semicolon_writer.go`, and `singlelinestringwriter.go`.
`baml_src/ns_printer/comments*.baml` ports comment text, filtering, spacing,
and detached-header handling from `printer/printer.go` and `utilities.go`.
The dedicated comment oracle calls these unmodified routines through an
untracked bridge in its private checkout. It records source hashes separately
from the production BAML closure.

- Microsoft TypeScript: Copyright Microsoft Corporation. Apache License 2.0,
  reproduced in [TypeScript-LICENSE.txt](TypeScript-LICENSE.txt). The upstream
  notices are in [TypeScript-NOTICE.txt](TypeScript-NOTICE.txt).
- ts-rust: Copyright 2026 T3 Tools Inc. MIT license, reproduced in
  [ts-rust-LICENSE.txt](ts-rust-LICENSE.txt).
- Go: Copyright The Go Authors. BSD 3-Clause license, reproduced in
  [go.LICENSE](go.LICENSE).
- golang.org/x/text: Copyright The Go Authors. BSD 3-Clause license, reproduced
  in [golang-text.LICENSE](golang-text.LICENSE).
- github.com/zeebo/xxh3: Copyright Yann Collet and Jeff Wendling. BSD 2-Clause
  license, reproduced in [xxh3-LICENSE](xxh3-LICENSE).

The published BAML executable is downloaded into ignored `.tools/`. It is not
vendored as project source. Its source is available under Apache License 2.0
at the release commit recorded in [toolchain.json](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/toolchain.json).

## Build tool

[layout](layout) puts the machine code of a release build into the order in which it runs. It is
`tools/layout` and `crates/support/checked` of
[Theo's port at 7816fdbc](https://github.com/pingdotgg/ts-rattle/tree/7816fdbcce30d89ebb68157f62fccedd50874434)
without changes, under [its MIT license](layout/LICENSE). [scripts/build](../scripts/build) runs it on our object
file. None of its code goes into the compiler. [scripts/profile](../scripts/profile) also uses `tools/profile` from
that checkout.
