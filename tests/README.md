# Tests

Most of these compare the port to Microsoft's Go compiler at the [pinned commit](../UPSTREAM.json). Run them from the repository root after `scripts/build --release`.

## What you can run

These need only this repository, Go 1.27 and a clone of Microsoft's TypeScript.

```sh
git clone --revision=fed0bf24149fb1ed36039212648bafdafc1ea10e --depth 1 \
  https://github.com/microsoft/TypeScript .tools/typescript
python3 -B tests/prepare.py    # builds target/ts-go
python3 -B tests/services.py
python3 -B tests/cli.py
python3 -B tests/writer.py
python3 -B bench/prepare.py    # once, downloads the benchmark project
python3 -B tests/parallel.py
```

`--go` and `--reference` of `tests/prepare.py` name a Go toolchain and a TypeScript clone in other places.

The rest take fixtures and adapters from the BAML source that [src](../src) is translated from. It isn't published, so only their code and results are here. With a checkout of that source, run `python3 -B tests/prepare.py --source PATH` first.

## Services

[services.py](services.py) uses both transports of the native API, an editor session and a watch edit. It follows an exported symbol through a type change, queries both snapshots and retrieves the original declaration after releasing them. `python3 -B tests/services.py target/ts-go api` and `python3 -B tests/services.py target/ts-go sync` run the two transports on Go.

## Command line

[cli.py](cli.py) compares output paths and bytes, diagnostics, source maps, incremental builds, edits and clean with Go. It also compares the eight obsolete settings that the corpus harness rejects. Go has no Effect extension, so the Effect check stands alone. It changes a warning's severity, suppresses one diagnostic and introduces another with the same build-info file.

## Overlapping API responses

[writer.py](writer.py) builds a temporary copy of the port with two delays in `createSnapshot`. The first lets a worker send its response before its parent records the worker. The second keeps the receipt active while the client requests diagnostics. This reproduces an overlap that once left the client waiting forever. The release build has neither delay.

## Several checkers

[parallel.py](parallel.py) compares output, exit status and written files of [the benchmark project](../bench/README.md#workload) with Go's and with a run in one process, for nine sets of options. Then it kills a random process in 40 more runs, and nothing may change.

`--extendedDiagnostics` adds up what each checker made. Those counts can vary from run to run, and they differ from Go's.

## Corpus

[corpus.py](corpus.py) runs Microsoft's compiler tests through the port and the Go harness, in SHA-256 order by case name. [The recorded results](results/corpus.json) cover every case and identify the executables and raw logs.

```sh
ulimit -s 131072
python3 -B tests/corpus.py target/ts-rattle --limit 100
```

`--limit 0` selects the full corpus. Exit status is 1 for differences, and 2 if the Go harness rejected a case and nothing differed. Those rejections never count as passes. `target/corpus` gets the results and a file for each difference. `--resume` with the same output directory continues an interrupted run, after checking that the compiler, harness and selection are the same.

For the full comparison, build [the separate test compiler](#internal-tests-and-inferred-types) first and use a fresh output directory for each run. The recorded runs of these commands return 2, 1 and 2.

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

To compare two runs, use the case, variant and outcome. Go's harness errors vary in elapsed times, and in which of two obsolete settings they name. The types lane records variants that upstream skips. A match on one of those only confirms that the skip agrees.

### The two differences with checking disabled

`importSource18.ts` reports TS2318 for `AbstractModuleSource`, and `importCallExpressionNoModuleKindSpecified.ts` reports TS2468 for `Promise`. Both cases discover missing globals during emit, with checking disabled. The Go [test harness](https://github.com/microsoft/TypeScript/blob/fed0bf24149fb1ed36039212648bafdafc1ea10e/tsc/internal/testutil/harnessutil/harnessutil.go#L666-L693) runs two programs and wraps each diagnostic in a message about their different error counts. Our harness runs one program and reports each diagnostic directly. We count both as differences. [cli.py](cli.py) compares the same situation through the command line, and there both compilers agree.

## Effect projects

[effect.py](effect.py) runs [ts-rust](https://github.com/pingdotgg/ts-rust), whose Effect implementation this port follows, and this port on copies of each fixture. It compares exit status, both output streams after normalizing paths and colors, and changed files. It also checks expectations that Effect's Go implementation generated.

```sh
git clone --revision=780dc512d64f40afebffa6a7028207649fb7ed1c https://github.com/pingdotgg/ts-rust .tools/ts-rust71
cargo build --release --locked --manifest-path .tools/ts-rust71/Cargo.toml \
  --target-dir "$PWD/target/ts-rust71" -p ts_goport --bin tsgo
mkdir target/effect-exact
(cd target/effect-exact && npm install --ignore-scripts --no-audit --no-fund --save-exact effect@4.0.0)
python3 -B .tools/source/tests/compiler-suite/effect_cases.py prepare \
  --reference-root .tools/ts-rust71 --output target/effect-prepared \
  --focused-modules target/effect-exact/node_modules
ulimit -s 131072
python3 -B tests/effect.py --single-threaded --output target/effect-single
python3 -B tests/effect.py --output target/effect-default
```

[The results](results/effect.json) cover 517 generated projects, 199 Effect 3 projects, 343 Effect 4 projects and 19 focused cases. All 1,078 match with `--singleThreaded`. The default run has one difference and exits 1. In `go_unit/typeparser_api_stability_1247`, a 17,000-element tuple exposes an experimental type. Both compilers warn in the original declaration, and ours also warns on the re-export. ts-rust reports that third warning only with one checker. The generated expectation doesn't have it.

## Editor

[editor.py](editor.py) runs Go and this port over stdio in the same project directory. It compares 105 responses, including hover, completion and resolution, document and workspace symbols, semantic tokens, inlay hints, automatic tag closing and unknown file types. The display tests use mapper processes with Vue files, and both UTF-8 and UTF-16 positions. The test checks stderr after shutdown, so a worker's exception can't pass silently.

The completion check compares every item, including duplicates, edits and `sortText`. It reports a different raw item order separately, because four consecutive runs of Go had different orders. One fixture expects JSDoc tags in a comment after a statement on the same line. Go returns null there. We keep that request and add the leading-comment form, where both servers offer `param`.

Eight lifecycle checks verify the port's exit codes, including exits before initialization, during a pending configuration request and without shutdown. Both servers get EOF after replying to shutdown, since Go can report `context canceled` on an explicit exit.

## Native API

[api.py](api.py) captures 47 compiler queries and three syntax-error requests from Go, and replays them on the synchronous and asynchronous transports. All 50 responses match on both, including binary source trees, optional properties, diagnostic chains and missing-file errors.

Another 22 pipelined requests test simultaneous acquisition, independent leases, duplicate release and stale descriptors. The client compares syntax-tree bytes without the node and lease identifiers. Each process must exit successfully with empty stderr.

## Internal tests and inferred types

The BAML source has its own test suites. [controls.py](controls.py) translates them into a separate build under `target/controls`, with a dispatcher and a walker for the type and symbol baselines. [All 317 suites](results/controls.jsonl) pass, with 1,135 calls and 5,566 expected labels in order.

[A patch](cases/controls.patch) adapts the fixtures to structures that the port changed, such as maps that numbers key instead of strings. It removes assertions about details that are gone, for example that numbers of nodes from different files collide. Eight more suites test only such details and are [left out by name](controls.py).

```sh
python3 -B tests/controls.py prepare --source PATH
python3 -B tests/controls.py generate
export RATTLE="$PWD/.tools/rattle-src/rattle/build/rattle"  # or your existing compiler
target/controls/scripts/build --release
ulimit -s 131072
python3 -B tests/controls.py test
cmp tests/results/controls.jsonl target/controls/results.jsonl
python3 -B tests/corpus.py target/controls/target/ts-rattle --lane types \
  --output target/types --limit 100
```

`--suite NAME` selects suites. The setup also restores a missing hover fixture and an omitted field in a printer fixture.

The acquisition fixture releases an old snapshot while a new program owns its file. On native threads the releasing callback can win the race against the loader. A [test-only wait](cases/acquisition_order.baml) lets the loader acquire the file first. All original assertions and labels still run, and production has no such wait. `prepare --original-order` leaves it out, and then `native_api_acquisition` can fail on the order of callbacks.

The `jsdoc_type_resolution` suite starts 16 concurrent lookups of a lazy comment and checks that all of them get the same two nodes. On shared heaps a permit for the file covers the lookup and any parse.

## Command line, build and watch scenarios

Microsoft's `tsctests` supplies a virtual filesystem, queued edits, comparisons to fresh builds and expected baselines. [observer.py](observer.py) connects that filesystem to a test build of the port. The port runs the commands and reports which files it checked, cached and wrote. Each run checks the exact list of scenarios and a receipt for every compiler invocation, so nothing can fall back to Go.

[All 555 scenarios pass](results/scenarios.json), with 2,408 command line and build commands, 399 watch commands and 27 commands in direct watch tests.

```sh
python3 -B port/source.py PATH
python3 -B tests/scenarios.py bridge
python3 -B tests/scenarios.py generate
target/scenarios/scripts/build --release
ulimit -s 131072
python3 -B tests/scenarios.py run --suite finite-cli-build
python3 -B tests/scenarios.py run --suite watch
python3 -B tests/scenarios.py run --suite watch-direct
```

The first suite covers command line and build commands. The second checks edits with watch sessions held open. The third checks concurrent changes, project roots, content mappers and cancellation. Fixture data, logs and receipts go to `target/scenarios`. Use a fresh output location for follow-ups, for example `run --suite finite-cli-build --family TestBuildClean --output target/check-clean`.

## Regenerating the source

This needs the BAML source too. [port/sources.json](../port/sources.json) pins its 1,740 files, and [port/changes.patch](../port/changes.patch) has the changes that only this port has. They replace work stacks with recursion, string keys with numbers, and maps by node or type with fields, and they add caches within a run. BAML's own type check of the changed source didn't finish in 20 minutes, so we don't know that it is valid BAML.

```sh
python3 -B port/source.py PATH
python3 -B port/generate.py
python3 -B tests/translation.py
git diff --exit-code -- src port/sources.json
```

`rustfmt` from `nightly-2026-08-15` reproduces the formatting. To change the source, lay it out, edit it and save the difference as the patch.

```sh
python3 -B port/source.py --edit   # writes target/source
python3 -B port/source.py --save   # writes port/changes.patch
python3 -B port/generate.py
```
