# Third-party code

[UPSTREAM.json](../UPSTREAM.json) has the exact revisions. Folders and files below are in [src](../src) unless a link says otherwise. The generated tables also name their source files and hashes in their first lines.

## In the compiler

**Microsoft TypeScript**, Copyright Microsoft Corporation, [Apache 2.0](TypeScript-LICENSE.txt) with [notices](TypeScript-NOTICE.txt). The compiler, language service, server and API are ported from its Go implementation. That covers every folder in `src` except `runtime` and the ones below. The declaration files in [lib](../lib), the diagnostic messages and their translations are from the same revision. So are the Unicode 15.1 tables for identifiers and JavaScript casing, whose license is among the notices.

**Effect-TS/tsgo** 0.51.1, Copyright Effect, [MIT](Effect-tsgo-LICENSE.txt). The `effect_*` folders port its diagnostics, configuration and editor features, by way of the ts-rust implementation.

**ts-rust**, Copyright T3 Tools Inc., [MIT](ts-rust-LICENSE.txt). The `effect_*` folders follow its Effect implementation. `text/unit_positions.rt` adapts its line and column algorithms along with Microsoft's.

**Go** 1.27.1, Copyright The Go Authors, [BSD 3-Clause](go.LICENSE).

- `go_regex` ports `regexp` and `regexp/syntax`.
- `sort` ports `sort.Sort`, and `glob` TypeScript's copy of Go's `internal/glob`.
- `jsnum/unit_go_math.rt` ports the amd64 versions of `math.Pow` and the functions it needs.
- `document_uri` follows `net/url`.
- `text` has its simple case mappings and `strconv`'s table of printable characters.

**golang.org/x/text** 0.42.0, Copyright The Go Authors, [BSD 3-Clause](golang-text.LICENSE). `locale` ports its language tag parser and registries.

**zeebo/xxh3** 1.1.0, Copyright Yann Collet and Jeff Wendling, [BSD 2-Clause](xxh3-LICENSE). `hash/unit_xxh3.rt` ports its XXH3-128 implementation.

A built program also contains Rattle's own library. `scripts/package` adds its licenses to the archive.

**GNU C Library**, Copyright Free Software Foundation, Inc., [LGPL 2.1 or later](glibc-LICENSE.txt). A built program is statically linked with the build machine's copy. Its source is at [sourceware.org](https://sourceware.org/git/glibc.git). To use another version, build this repository with it.

## Build tools

None of this goes into the compiler.

- [layout](layout) puts the machine code of a release build into the order in which it runs. It is unchanged. Copyright T3 Tools Inc., [MIT](layout/LICENSE).
- [profile](profile) counts how often code runs, for [scripts/profile](../scripts/profile). It is unchanged. Copyright T3 Tools Inc., [MIT](profile/LICENSE). `counting.patch` is a changed version of a patch from Rattle, Copyright Anthropic PBC, [Apache 2.0](../LICENSE).
