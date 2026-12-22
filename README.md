# ts-rattle

An independent port of [Nick's refactored BAML compiler](https://github.com/none23/ts-baml/tree/ee21f18d6ba65140c28d6db0c9d1dec782c93a68) to [Rattle](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56). It targets TypeScript **7.1.0-dev.20261008.1**. The [experiment results](bench/RESULTS.md) compare this starting point with the BAML source before the refactor and with [Theo's Rust-derived port](https://github.com/pingdotgg/ts-rattle).

## Build and run

Use x86-64 Linux with AVX2, Python 3.12+, and a C compiler with static libc. An existing Rattle compiler should be at `rattle/build/rattle` in a checkout of the [pinned revision](UPSTREAM.json). Set `RATTLE` to its absolute path or run `scripts/bootstrap` to build it here. Bootstrapping takes hours and also needs rustup, Git 2.49+, Bash, GNU utilities, network access and about 32 GiB of RAM.

```sh
scripts/bootstrap          # once, if RATTLE is unset
scripts/build --release
./ts-rattle --version
./ts-rattle -p ./tsconfig.json --noEmit
./ts-rattle -b ./tsconfig.json
./ts-rattle --watch -p ./tsconfig.json
./ts-rattle --lsp --stdio
./ts-rattle --api
```

`scripts/build --check` stops after checking the source. `scripts/build` makes a development build. `THREADS` controls compile jobs. The release build uses `-O3 --whole-program --no-fallback`. If Rattle's first optimization attempt fails, the build stops. Individual functions can still use its baseline generator. The build raises the trait search limit to 512 because checking that worker threads can share the test program's heap traverses thousands of typed pools.

The executable includes the scanner, parser, binder, type checker, emitters, build planner, incremental and watch code, native API, language services and Effect extensions. The [launcher](ts-rattle) and [Python host](host) provide OS services and transport. Keep them and [lib](lib) beside the compiler. No BAML runtime, Go or Rust compiler, or external TypeScript implementation runs when compiling a project.

For everyday use, prefer short-lived commands. The runtime retains temporary objects until exit. In a [one-file watch test](bench/RESULTS.md#what-happens-in-watch-mode), 500 edits added 261 MiB of anonymous memory.

To move the build to another x86-64 Linux machine, run `scripts/package` with the same Rattle checkout. Extract `target/ts-rattle-linux-x86_64.tar.gz` and run `sha256sum -c SHA256SUMS` inside the extracted directory. The package includes the launcher, native executable, Python host, declarations and notices. It needs Python 3.12+ and AVX2 at runtime. Packaging normalizes timestamps, ownership and permissions so identical inputs on the same toolchain produce the same archive.

## How the port works

- [port/sources.json](port/sources.json) pins the 1,740 BAML files selected by the original nine production entry points. Each of the 1,739 generated [source modules](src) names its origin. The remaining file defines four identity helpers. [Their callers](port/emit.py#L674) compare handles directly. The checked-in files build without the original repository.
- [port](port) parses the BAML source, resolves calls and types, specializes generics, and generates **plain Rattle**. The original function boundaries, iterative work stacks and caches stay visible in the [checker](src/checker), [parser](src/parser) and [transformers](src/transformers). The [entry point](src/main.rt) and runtime also use plain Rattle. The first version of the port used [Rattle's Rust dialect](https://github.com/none23/ts-rattle/tree/f0178c65a63bf75e57137dc0c3b3eb3c2ddb24eb).
- Plain Rattle leaves arithmetic and indexing obligations to the programmer. Generated integer operations check overflow explicitly, shifts mask the count, and [floating-point operations](src/runtime/floats.rt) use `MaybeNan` for JavaScript semantics. Reads and writes to [BAML lists](src/runtime/collections.rt) check positions, including negative indices. The runtime uses Rattle's Rust-compatible standard library modules for hash maps and timed condition-variable waits.
- [src/runtime.rt](src/runtime.rt) implements the operations the BAML VM supplied. Mutable records use typed handles. Identity comparisons use the handles, while ordinary equality follows the contents. Plain batch invocations have local storage. Concurrent sessions share synchronized pools. The regexp matcher uses the BAML compiler's own state machine.
- [JavaScript case conversion](src/text/unit_js_case.rt) uses the source compiler's Unicode tables. Each checker gets its own record. The arrays and bytes inside it are read-only and decoded once per heap, including across watch edits.
- [src/host.c](src/host.c) handles polling and child processes. The C helper and `--unproved` link mean there is no formal safety claim. Use the experimental compiler on trusted inputs. Memory is reclaimed at process exit, and long-lived services can grow. BAML VM allocation and GC counters are unavailable.
- The compatibility scope follows the source project. This covers the TypeScript 7 native API. The TypeScript 6 JavaScript API, WebAssembly and non-Linux distribution are outside that scope. The [inherited source notes](third_party/README.md) give upstream attribution.

## Verification

The [full corpus comparison](tests/results/corpus.json) selected 12,826 cases from the pinned Microsoft test suite. Its Go harness rejected 29 cases containing obsolete settings. The remaining 12,797 cases expanded to 15,205 variants. Each row below uses that same set.

| Plain Rattle against Microsoft Go | Exact matches | Differences | Explicit skips |
| --- | ---: | ---: | ---: |
| Diagnostics and emit | 15,205 | 0 | 0 |
| Emit with `--noCheck` | 15,203 | 2 | 0 |
| Inferred types and symbols | 14,215 | 0 | 990 |

All three rows agreed variant by variant with the earlier Rust-dialect builds and with [the plain Rattle port of the older BAML snapshot](bench/README.md#check-the-earlier-compiler-against-microsoft). A separate rustc build of the first recorded dialect revision also matched every normal emit variant. We checked the [packed BAML compiler](bench/README.md#reproduce) on the first 300 cases, covering 364 normal emit variants, plus the two `--noCheck` differences below.

### Run the checks

```sh
python3 -B tests/services.py
python3 -B tests/prepare.py
python3 -B tests/cli.py
python3 -B tests/api.py
python3 -B tests/editor.py
ulimit -s 131072
python3 -B tests/corpus.py target/ts-rattle --limit 100
```

`tests/services.py` exercises both native API transports, an editor session and a watch edit. The API checks follow an exported symbol through a type change, query both snapshots and retrieve the original declaration after releasing both snapshots. Compare the two transports to Go with `python3 -B tests/services.py target/ts-go api` and `python3 -B tests/services.py target/ts-go sync`. The other tests use the pinned Go compiler as an independent oracle. `tests/prepare.py` uses the sibling `../ts-baml` Git checkout and its cached Go 1.27.1 and Microsoft TypeScript Git tree. Override these paths with `--baml`, `--go` and `--reference`. Supply the same `--reference` to the corpus runner if needed. Only committed source at the recorded revisions is read. The harness is built separately from the unmodified CLI.

The CLI test compares output paths and bytes, diagnostics, source maps, incremental builds, edits and clean. It separately checks the Effect extension by changing warning severity, suppressing one diagnostic and introducing a new one with the same build-info file. The pinned Go compiler has no Effect extension. The corpus runner compares native test fixtures in SHA-256 order by case name. `--limit 0` selects the full corpus. It records per-variant results and diff artifacts under `target/corpus`. An oracle error means the native harness could not supply a comparison. The CLI test separately compares all eight rejected settings in a real project file. Those diagnostics do not count as passes for rejected corpus cases. Exit status is 1 for mismatches and 2 for oracle errors alone. The types lane records explicit upstream skips separately. A match on a skipped variant only confirms that the skip agrees.

For long runs, repeat an interrupted command with `--resume` and the same output directory. The runner checks hashes of the compiler, native harness, mapper and case selection, then replays only the unfinished case. Logs from older versions lack an end marker, so their last case runs once more. `run.json` holds the run identity and `results.jsonl` records every variant and harness rejection. A completed run also writes `summary.json` with the results hash and separate counts for exact matches, skips, differences and rejected cases.

For the full comparison, build [the separate test compiler](#internal-tests-and-inferred-types) first. Use a fresh output directory for each run. The commands below return 2, 1 and 2 respectively for the recorded runs.

```sh
ulimit -s 131072
export GOMAXPROCS=1
python3 -B tests/corpus.py target/ts-rattle --lane emit \
  --limit 0 --timeout 600 --output target/full-emit
python3 -B tests/corpus.py target/ts-rattle --lane emit-no-check \
  --limit 0 --timeout 600 --output target/full-no-check
python3 -B tests/corpus.py target/controls/target/ts-rattle --lane types \
  --limit 0 --timeout 600 --output target/full-types
```

The [recorded hashes](tests/results/corpus.json) identify the executables and raw result logs. The order in which Go rejects settings can vary when one case supplies two obsolete options. Elapsed times in harness errors can vary too. To compare runs, use the case, variant and outcome, and compare rejections against the listed settings.

### The two differences with checking disabled

Two cases discover missing globals during emission with checking disabled. `importSource18.ts` reports TS2318 for `AbstractModuleSource`. `importCallExpressionNoModuleKindSpecified.ts` reports TS2468 for `Promise`. The Go [test harness](https://github.com/microsoft/TypeScript/blob/fed0bf24149fb1ed36039212648bafdafc1ea10e/tsc/internal/testutil/harnessutil/harnessutil.go#L666-L693) runs two programs and wraps each diagnostic in a message about their different error counts. The BAML harness runs one program and reports each diagnostic directly.

The packed BAML build, Rattle and rustc produced identical records for each case. Both count as corpus differences. [The public CLI checks](tests/cli.py) separately compare JavaScript under `--noCheck`, then diagnostics and exit status with `--noEmit`. Both paths agree with Go.

### Effect projects

[The Effect comparison](tests/effect.py) runs the Rust compiler pinned by the BAML project and this port on independent copies of each fixture. It compares exit status, stdout and stderr after path and color normalization, and file changes by digest. It also checks the historical Go-generated expectations separately.

Use the [Rust 7.1 checkout and release build](bench/README.md#reproduce) and run `tests/prepare.py` first. Two of the focused cases need Effect 4.0.0 in addition to the two module packs in the Rust checkout.

```sh
mkdir target/effect-exact
(cd target/effect-exact && npm install --ignore-scripts --no-audit --no-fund --save-exact effect@4.0.0)
python3 -B .tools/source/tests/compiler-suite/effect_cases.py prepare \
  --reference-root .tools/ts-rust71 --output target/effect-prepared \
  --focused-modules target/effect-exact/node_modules
ulimit -s 131072
python3 -B tests/effect.py --single-threaded --output target/effect-single
python3 -B tests/effect.py --output target/effect-default
```

[Recorded results](tests/results/effect.json) cover 517 generated projects, 199 Effect 3 projects, 343 Effect 4 projects and 19 focused cases. All 1,078 matched with `--singleThreaded`. The default run exits 1 for one difference. In `go_unit/typeparser_api_stability_1247`, a 17,000-element tuple exposes an experimental type. Both compilers warn in the original declaration. The BAML port also warns on the re-export. Rust reports that third warning with one checker and omits it with its default settings. Both packed BAML snapshots produce the extra warning. The historical expectation omits it in both runs.

### Editor behavior

[The editor test](tests/editor.py) runs Microsoft Go and this port over stdio in the same project directory. It compares 105 responses from the BAML fixtures, including hover, completion and resolution, document and workspace symbols, semantic tokens, inlay hints, automatic tag closing and unknown file types. The display tests use the upstream mapper processes with Vue files and both UTF-8 and UTF-16 positions. The test checks stderr after shutdown so a worker exception cannot pass silently.

The completion check reports differences in raw item order separately. Four consecutive runs of Go produced different orders. It compares every item, including duplicates, edits and `sortText`. One source fixture expects JSDoc tags in a comment after a statement on the same line. Go returns null there. We keep that request and add the leading-comment form, where both servers offer `param`.

Both servers get EOF after replying to shutdown. The Go reference can report `context canceled` on an explicit exit. Eight [lifecycle checks](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/tests/cli-smoke/lsp_lifecycle.py) separately verify the port's exit codes, including exits before initialization, during a pending configuration request and without shutdown.

### Native API

[The public client test](tests/api.py) captures 47 compiler queries and three syntax-error requests from Go. It replays the same requests on the synchronous and asynchronous transports. All 50 responses matched on both, including binary source trees, optional properties, diagnostic chains and missing-file errors. The [original BAML test client](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/tests/compiler-api/native_api_replay.py) maps opaque identifiers between sessions.

Another 22 pipelined requests test simultaneous acquisition, independent leases, duplicate release and stale descriptors. The client compares syntax-tree bytes after removing the node and lease identifiers. Each process must exit successfully with empty stderr.

### Asynchronous API

`python3 -B tests/writer.py` builds a temporary copy of the port with two delays in `createSnapshot`. The first gives the worker time to send its response before its parent records the worker handle. The second keeps the receipt active as the client requests diagnostics. This reproduces a scheduling window that once left the client waiting indefinitely. The release build has neither delay. Both builds use the existing [write semaphore](src/api/unit_callback_transport.rt#L77) to ensure the writer is visible before it can register its receipt.

### Internal tests and inferred types

The original BAML fixtures live in a separate build under `target/controls`. This adds a dispatcher and a test-only walker for the native type and symbol baselines. [All 325 suites](tests/results/controls.jsonl) passed on both the Rust-dialect and plain Rattle builds, covering 1,143 calls and 5,634 expected labels in order. Run the reference setup above first.

```sh
python3 -B tests/controls.py prepare
python3 -B tests/controls.py generate
export RATTLE="$PWD/.tools/rattle-src/rattle/build/rattle"  # or your existing compiler
target/controls/scripts/build --release
ulimit -s 131072
python3 -B tests/controls.py test
cmp tests/results/controls.jsonl target/controls/results.jsonl
python3 -B tests/corpus.py target/controls/target/ts-rattle --lane types \
  --output target/types --limit 100
```

The runner checks each ordered list of expected labels, including every required invocation. Use `--suite NAME` to select suites. For rustc, build with `target/controls/scripts/build-rust --release` and pass `--compiler target/controls/target/ts-rust` to `test`. The test setup restores a missing hover fixture and an omitted field in a printer fixture from the original working checkout. Both fixes are confined to test inputs.

The acquisition fixture releases an old snapshot while a new Program owns its file. On native threads the releasing callback can win the race against the loader. A [test-only wait](tests/cases/acquisition_order.baml) lets the loader acquire the file first. For the two-Program cases it waits for the first factory to close. All original assertions and expected labels still run. Production workers have no such wait.

To reproduce the scheduling difference, use `prepare --original-order`, regenerate, rebuild and run `test --suite native_api_acquisition`. That version can fail on the order of callbacks. Run the usual `prepare` and rebuild to restore the synchronized fixture.

The unchanged `jsdoc_type_resolution` suite launches 16 concurrent lookups of a lazy comment. Both BAML snapshots contain a double check but leave parsing and publication outside the file's semaphore. In the port, a scoped permit covers the lookup and any parse on shared heaps. Independent files use different permits. The test checks that all readers get the same two node identities.

### CLI, build and watch scenarios

Microsoft's `tsctests` supplies a virtual filesystem, queued edits, comparisons to fresh builds and expected baselines. [The observer](tests/observer.py) connects that filesystem to a test build of the port. Rattle runs the commands and reports which files it checked, cached and wrote. The Go bridge refuses a missing external compiler. Each run checks the exact list of scenarios and a separate receipt for every compiler invocation.

[All 555 scenarios passed](tests/results/scenarios.json) on plain Rattle. The bridge recorded 2,408 ordinary CLI and build commands, 399 watch commands and 27 commands in direct watch tests.

Run the reference setup above first. Use the pinned Go checkout and the same `RATTLE` setting as for the internal tests.

```sh
python3 -B port/source.py ../ts-baml
python3 -B tests/scenarios.py bridge
python3 -B tests/scenarios.py generate
target/scenarios/scripts/build --release
ulimit -s 131072
python3 -B tests/scenarios.py run --suite finite-cli-build
python3 -B tests/scenarios.py run --suite watch
python3 -B tests/scenarios.py run --suite watch-direct
```

The first selection covers ordinary CLI and build commands. The second checks edits with watch sessions held open. The third tests specific assertions about concurrent changes, project roots, content mappers and cancellation. The runner keeps the fixture data, logs and receipts under `target/scenarios`. Use a fresh output location for follow-ups, for example `run --suite finite-cli-build --family TestBuildClean --output target/check-clean`.

## Regenerate

Keep changes to the translation in [port](port) and the handwritten runtime. Regeneration uses a clean archive at the BAML pin, independent of the sibling working tree. Use `rustfmt` from `nightly-2026-08-15` to reproduce the formatting.

```sh
python3 -B port/source.py ../ts-baml
python3 -B port/generate.py
python3 -B tests/translation.py
git diff --exit-code -- src port/sources.json
```

For the backend control, [scripts/build-rust](scripts/build-rust) symlinks the translated compiler modules into a separate source tree. It adapts the entry point, heap and runtime for rustc by removing Rattle-specific type and I/O annotations, selecting Rust's standard library paths and using Rust's built-in floating-point operations. Run `scripts/build-rust --release` and select it explicitly with `TS_RATTLE_BIN="$PWD/target/ts-rust" ./ts-rattle --version`. The launcher never falls back to it.
