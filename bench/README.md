# Does the starting language matter?

Read the [findings and measurements](RESULTS.md) for the comparison. This page covers the inputs and how to reproduce the experiment.

The strongest comparison here is within the BAML family. The [older checkout](https://github.com/none23/ts-baml/tree/04d0f4229375b6191a22f3da93fa3d39163a7ea6) and [refactored checkout](https://github.com/none23/ts-baml/tree/ee21f18d6ba65140c28d6db0c9d1dec782c93a68) target the same Microsoft revision. Build them with the same translator, storage, host and backend. The intervening history also includes compiler changes, so this measures the **net change between snapshots**.

The second comparison puts [Theo's Rust snapshot](https://github.com/pingdotgg/ts-rust/tree/c816e7c52171bf8da40db6a4e0e3febcfe086288), [his Rust-dialect Rattle tree](https://github.com/pingdotgg/ts-rattle/tree/8b3c3541572c84c2cc52c5ad210a009c75c7e3d9) and [the later native tree](https://github.com/pingdotgg/ts-rattle/tree/7816fdbcce30d89ebb68157f62fccedd50874434) beside our builds. His TypeScript version, representations, CLI, optimization history and build options differ. Timings show how these implementations behave on the same project. They cannot isolate a causal effect of choosing Rust or BAML.

## What the refactor changed

The 4,267 new function names could make a typical function look smaller even if the existing ones stayed the same. To check that, [lineage.py](lineage.py) also compares only functions with the same namespace, declaration kind, owner, implementation target and name. A file move within a namespace keeps the match. A rename loses it. An unchanged body means the parsed expressions and statements are equal. It says nothing about changes to callees.

Among the **13,109 matched functions**, the 95th percentile fell from 24 to 12 branch points. Of those functions, 9,984 have identical parsed bodies. Branch counts fell in 2,100 and rose in 62. The number above 25 branch points fell from 561 to 96.

One example is [compiler option validation before the refactor](https://github.com/none23/ts-baml/blob/04d0f4229375b6191a22f3da93fa3d39163a7ea6/baml_src/ns_compiler/option_validation.baml#L18). Its 148 branch points became one guard and eleven ordered calls in [the refactored source](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/baml_src/ns_compiler/option_validation.baml#L1) and [the port](../src/compiler/unit_option_validation.rt#L4). That makes diagnostic ordering easy to inspect. The checks still run in the callees. Across **all** functions, branch points fell by 5.5%, from 86,596 to 81,856.

The refactor also expanded what a translator has to understand. Among functions with bodies, only the newer snapshot uses guarded match or catch arms (444), `let` with an `else` block (59), record spreads (7), and function-valued parameters (3 functions). It adds 238 top-level constants. Both snapshots use generics, in 4 functions before and 11 after.

For example, [one BAML method for decoding arrays](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/baml_src/ns_incremental/build_info_decode.baml#L70-L88) accepts a callback and a type parameter. Our translator [generates eleven versions of that method](../src/incremental/unit_build_info_decode.rt#L128-L320), one for each concrete element type it encountered. The shared BAML method is easier to change in one place. Its cost in the port depends on how we translate it. Rattle itself supports generics.

## Reproduce

Start with the [build and reference setup](../README.md). Run from the repository root. Export `RATTLE` as the absolute path of the pinned compiler, and put the pinned `rustfmt` on `PATH`. Use a recent Git with `clone --revision` or check out those commits manually. Theo's two releases need `musl-gcc` here. With this machine's glibc the prestarted compiler failed its startup check. Both passed with musl 1.2.6.

```sh
ulimit -s 131072
export RUST_MIN_STACK=67108864
python3 -B bench/prepare.py
python3 -B port/source.py ../ts-baml
python3 -B bench/before.py
python3 -B tests/translation.py | diff bench/results/translation-after.json -
python3 -B tests/translation.py target/before | diff bench/results/translation-before.json -
for name in references recursion both; do
  python3 -B bench/variant.py "$name"
done
target/before/scripts/build-rust --release
python3 -B bench/pack.py --before
python3 -B bench/pack.py

# The same BAML inputs through our earlier Rust-dialect translator.
baml=$(realpath ../ts-baml)
mkdir target/dialect
git archive f0178c65a63bf75e57137dc0c3b3eb3c2ddb24eb | tar -xf - -C target/dialect
(
  cd target/dialect
  scripts/build --release
  scripts/build-rust --release
  python3 -B bench/before.py "$baml"
  target/before/scripts/build-rust --release
)

git clone --revision=c816e7c52171bf8da40db6a4e0e3febcfe086288 https://github.com/pingdotgg/ts-rust .tools/base-ts-rust
git clone --revision=780dc512d64f40afebffa6a7028207649fb7ed1c https://github.com/pingdotgg/ts-rust .tools/ts-rust71
git clone --revision=8b3c3541572c84c2cc52c5ad210a009c75c7e3d9 https://github.com/pingdotgg/ts-rattle .tools/theo-dialect
git clone --revision=7816fdbcce30d89ebb68157f62fccedd50874434 https://github.com/pingdotgg/ts-rattle .tools/theo
python3 -B bench/lineage.py >target/lineage.json
diff bench/results/lineage.json target/lineage.json

cargo build --release --locked --manifest-path .tools/base-ts-rust/Cargo.toml \
  --target-dir "$PWD/target/ts-rust-release" -p ts_goport --bin tsgo
cargo build --release --locked --manifest-path .tools/ts-rust71/Cargo.toml \
  --target-dir "$PWD/target/ts-rust71" -p ts_goport --bin tsgo
cargo build --release --locked --manifest-path .tools/theo-dialect/Cargo.toml \
  --target-dir "$PWD/target/theo-dialect-rust" -p tsgo --bin tsgo
cp .tools/theo-dialect/lib/lib*.d.ts target/theo-dialect-rust/release/
cp -r .tools/theo-dialect/lib/loc target/theo-dialect-rust/release/
for tree in .tools/theo-dialect .tools/theo; do
  (
    cd "$tree"
    export CC=musl-gcc
    tools/release.sh
    export OUT="$PWD/.work/no-profile" PROFILE=no LAYOUT=no
    tools/build.sh o3 tsgo -- --no-fallback
    cp "$OUT/tsgo.o3" build/ts-rattle-nopgo
  )
done
scripts/build-rust --release
python3 -B bench/run.py \
  --native go=target/ts-go \
  --native rust71=target/ts-rust71/release/tsgo \
  --native theo-rust=target/ts-rust-release/release/tsgo \
  --native theo-dialect-rust=target/theo-dialect-rust/release/tsgo \
  --native theo-dialect=.tools/theo-dialect/build/ts-rattle \
  --native theo=.tools/theo/build/ts-rattle \
  --native theo-dialect-nopgo=.tools/theo-dialect/build/ts-rattle-nopgo \
  --native theo-nopgo=.tools/theo/build/ts-rattle-nopgo \
  --host before=target/before/target/ts-rattle \
  --host after=target/ts-rattle \
  --shared shared=target/ts-rattle \
  --host before-rust=target/before/target/ts-rust \
  --host rustc=target/ts-rust \
  --host before-dialect=target/dialect/target/before/target/ts-rattle \
  --host dialect=target/dialect/target/ts-rattle \
  --host before-dialect-rust=target/dialect/target/before/target/ts-rust \
  --host dialect-rust=target/dialect/target/ts-rust \
  --host before-baml=target/before/target/ts-baml \
  --host baml=target/ts-baml \
  --host old-parser=target/restore-references/target/ts-rattle \
  --host old-checker=target/restore-recursion/target/ts-rattle \
  --host old-both=target/restore-both/target/ts-rattle \
  --rounds 6 --warmup 1 --cpu 4 --output target/samples.jsonl
```

Each participant is optional. Select an available logical CPU with `--cpu`. `--native` invokes a standalone CLI. `--host` selects the program behind our [launcher](../ts-rattle), including its Python startup and OS transport in the measurement. Our hosted `dialect` builds use the earlier translator. The standalone `theo-dialect` builds use Theo's original port. The local rustc builds are backend controls. Theo's published benchmark uses its own build and projects.

`rust71` is [the Rust port at our exact TypeScript revision](https://github.com/pingdotgg/ts-rust/blob/780dc512d64f40afebffa6a7028207649fb7ed1c/UPSTREAM.md). `theo-rust` is the later Rust input to Theo's experiment. `theo-dialect-rust` builds his initial Rattle port with rustc. Run Cargo from this repo as shown, so all three use the same Linux host target. Theo's port looks for declarations beside its executable even for `--version`.

The two `-nopgo` builds turn off both the profile and the profile-based code layout. They keep the rest of the upstream release machinery, including prebound libraries and startup work done during the build. The comparison only measures the combined effect of those two flags.

[pack.py](pack.py) stages the same files the translator reads, verifying every file against that snapshot's manifest. It packs the nine entry points with the VM pinned in each snapshot's `baml.toml`. Both use `0.26.1-nightly.20261201.a`. The default CLI location comes from the sibling BAML checkout's `scripts/setup-baml.py`. Use `--cli` to specify another path. Invoking the packed binary directly keeps the optional generated Go checker out of the VM timings.

The `shared` comparison uses the **same binary** as `after`. [The driver](../src/driver.rt) has to select storage before parsing command options. If it sees a possible watch request, it uses synchronized storage so worker threads can access the same data. The runner passes `--watch false` to select that path without starting a watcher. Both commands run a single batch on the same CPU and must return the same ordered input fingerprint. The difference includes startup and processing the extra option. It estimates the cost of using synchronized storage throughout a batch. It does not measure parallel performance.

### Check the earlier compiler against Microsoft

Use the [native harness](../README.md#verification) and the ordinary `target/before` build above. The first two tests exercise the earlier production compiler. The third needs a separate build with an observer for inferred types and symbols. Start with an unused `target/before-types` directory name.

```sh
ulimit -s 131072
export GOMAXPROCS=1
python3 -B bench/before.py --types
python3 -B tests/corpus.py target/before/target/ts-rattle --lane emit \
  --limit 0 --timeout 600 --output target/prior-emit
python3 -B tests/corpus.py target/before/target/ts-rattle --lane emit-no-check \
  --limit 0 --timeout 600 --output target/prior-no-check
python3 -B tests/corpus.py target/before-types/target/ts-rattle --lane types \
  --limit 0 --timeout 600 --output target/prior-types
```

The old observer still [calls a removed printer helper](https://github.com/none23/ts-baml/blob/04d0f4229375b6191a22f3da93fa3d39163a7ea6/tests/compiler-suite/ns_compiler_baselines/render.baml#L25). [The test build](before.py) takes all 1,741 production files, the capture code and the AST walker from the earlier revision. It uses the [repaired test renderer](https://github.com/none23/ts-baml/commit/1605bc70f5d655c5c1ddac3a9887791b47a3a63f), retaining the original whitespace check because the earlier compiler lacks `text.trim_space`. The renderer lays out type and symbol baselines. The compiler under test supplies the semantic results. Both snapshots use the same native reference, case selection and adapter.

## Workload

[prepare.py](prepare.py) verifies two archive hashes and extracts the production TypeScript sources for [T3 Code contracts](https://github.com/pingdotgg/t3code/tree/18d1c4db96696dea89f83a209ff5675a773ad5ea/packages/contracts) and Effect 4.1.3. No install scripts run. This is a new fixture. The old BAML timing used a different 455-file project.

The fixture inherits T3's strict options, `noEmit` and `skipLibCheck`, omits tests and the editor plugin, and provides the same 99 [declaration libraries](libraries.txt) as explicit inputs with `noLib`. This prevents either version from substituting its bundled libraries. Every invocation must exit successfully, write no diagnostics and return the same ordered 395 paths and content hashes from `--listFiles`. The digest uses project-relative paths. [run.py](run.py) rejects even a one-file difference. The independent correctness tests exercise error cases and emit separately.

The runner pins processes to one logical CPU with `--singleThreaded` and `GOMAXPROCS=1`. Each measurement uses a fresh process, warm OS file caches and no persistent build info. The frontend run adds `--noCheck`. The check run includes the frontend. Each pair of measured rounds uses a reproducibly shuffled compiler order and then its reverse, including the order of the two modes. The JSON Lines records include the executable hash, input fingerprint and round. Negative rounds are warmups.

Use an unused output path. To continue an interrupted run, first make sure the previous process has stopped. Repeat the command with `--resume`. The runner checks the saved rows against the requested schedule, binary hashes, CPU, input and transport before appending any missing samples.

The timing and watch runners request ordinary 4 KiB pages for every compiler. [Theo's allocator](https://github.com/pingdotgg/ts-rattle/blob/7816fdbcce30d89ebb68157f62fccedd50874434/crates/goport_cell/src/thp.rt#L64-L103) can switch page size as available memory changes. In an initial watch run the same `theo-dialect-rust` executable started at 17.4 MiB in one session and 4.1 MiB in the next. Holding page size fixed removed that variation. The [Linux setting](https://man7.org/linux/man-pages/man2/PR_SET_THP_DISABLE.2const.html) applies to the measurement process and its children. Normal use of the compiler keeps system defaults.

### Count the compiler's worker

With 4 KiB pages, [the Rust 7.1 launcher](https://github.com/pingdotgg/ts-rust/blob/780dc512d64f40afebffa6a7028207649fb7ed1c/crates/ts_goport/src/bin/tsgo.rs#L226-L258) can return while the worker is still exiting. An initial measurement credited just 0.003 CPU seconds to a check that took over a second. We discarded that run. Each isolated timing process now acts as a [Linux child subreaper](https://man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html). It waits for any surviving descendants before reading their resource use.

- `wall_s` measures the time until the command returns and closes its output streams. `tree_wall_s` includes waiting for any remaining children. The difference matters for [builds that release memory in a child](https://github.com/pingdotgg/ts-rattle/blob/7816fdbcce30d89ebb68157f62fccedd50874434/crates/goport_cell/src/exit.rt#L14-L30). `adopted` counts the children collected in this last step.
- [Linux resource accounting](https://man7.org/linux/man-pages/man2/getrusage.2.html) reports user and system CPU time across the waited processes (`cpu_s`) and the largest individual resident memory peak in KiB (`max_rss_kib`). The latter omits memory simultaneously held by other processes in the tree.

To check the measurement, run the following with `GOPORT_LAUNCH=1` and again with `GOPORT_LAUNCH=0`. With the worker forced on and off, the Rust 7.1 check used 286.9 and 286.7 MiB respectively in this control.

```sh
for launch in 1 0; do
  GOPORT_LAUNCH="$launch" python3 -B bench/run.py \
    --native rust71=target/ts-rust71/release/tsgo --cpu 4 --rounds 1 --warmup 0 \
    --output "target/launch-$launch.jsonl"
done
```

### Count instructions in the compiler

[instructions.py](instructions.py) repeats the two project checks with [Linux perf stat](https://man7.org/linux/man-pages/man1/perf-stat.1.html). Use a CPU with accessible user-space instruction and cycle counters. The [raw measurements](results/instructions.jsonl) used perf 7.3.4 on the same CPU as the timing runs.

```sh
python3 -B bench/instructions.py after target/ts-rattle --transport host --cpu 4
python3 -B bench/instructions.py rust71 target/ts-rust71/release/tsgo --cpu 4
python3 -B bench/instructions.py theo .tools/theo/build/ts-rattle --cpu 4
```

Use the same names, executables and transports as in the timing command. Standalone executables default to `native`. For `host` and `shared`, the launcher starts perf around the compiler behind the Python transport. This counts the compiler's user-space work, including its runtime and workers. Kernel work and the separate Python process are outside the counters. The timed runs above include both.

The runner checks the ordered file fingerprint on every invocation and rejects multiplexed counters. It alternates which mode runs first. We took the median of three runs per mode for each configuration. These are separate from the elapsed time measurements. As a check on worker accounting, we repeated the Rust 7.1 and 7.2 checks with `GOPORT_LAUNCH` set to 1 and 0. For each binary the full check counts agreed within 0.06% across those settings.

### Match rustc settings

Our [rustc control](../scripts/build-rust) uses optimization level 2, 128 code generation units and aborts on panic. The separate Rust port uses Cargo's usual release settings in the main comparison. For [one additional control](results/rust71-aligned.json), build the same Rust 7.1 sources with our three settings. Both executables used rustc 1.100.0 (`0ef1bc386`) for `x86_64-unknown-linux-gnu`. The programs retain their own crate boundaries and libraries.

```sh
CARGO_PROFILE_RELEASE_OPT_LEVEL=2 CARGO_PROFILE_RELEASE_CODEGEN_UNITS=128 \
  CARGO_PROFILE_RELEASE_PANIC=abort cargo build --locked --release \
  --manifest-path .tools/ts-rust71/Cargo.toml -p ts_goport --bin tsgo \
  --target-dir "$PWD/target/ts-rust71-aligned"
exe=target/ts-rust71-aligned/release/tsgo
python3 -B bench/run.py --native rust71-aligned="$exe" --cpu 4 --probe
python3 -B bench/check_emit.py --native --compiler "$exe"
python3 -B bench/instructions.py rust71-aligned "$exe" --cpu 4
```

### Where the instructions went

For the [string profiles](results/strings.jsonl), we sampled the same two Rattle executables separately on CPU 8. We used [perf record](https://man7.org/linux/man-pages/man1/perf-record.1.html) at three periods to check how sensitive the result was to the sampling interval. Here is one full check.

```sh
cat >target/profile <<'SH'
#!/bin/sh
exec perf record -q -B -N -e instructions:u -c "$PERIOD" -o "$PROFILE" -- "$COMPILER" "$@"
SH
chmod +x target/profile
export COMPILER="$PWD/target/ts-rattle" PERIOD=2000003
export PROFILE="$PWD/target/after-$PERIOD.data"
python3 -B bench/run.py --host after=target/profile --mode check --warmup 0 \
  --rounds 1 --cpu 8 --output "$PROFILE.jsonl"
perf script -D -i "$PROFILE" | grep -E 'PERF_RECORD_(THROTTLE|LOST)'
perf report --stdio -i "$PROFILE" --no-children -n --sort symbol
```

Use periods 2,000,003, 4,000,037 and 5,000,011, then change the binary to `target/before/target/ts-rattle` and use fresh output paths. We excluded intervals at which the kernel throttled sampling. The first pipeline above should print nothing. The report gives direct sample counts. Under `ts_rattle::runtime::strings` we counted `impl-Heap::text` (interning), `impl-Bytes::to_hex` and `from_hex`. Divide hits by all samples in that profile. Sampling is approximate, and [Rattle attributes inlined work to the caller](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/docs/GUIDE.md#L283).

### Verify inference

Run `bench/run.py` with the same compiler arguments and `--probe` to check behavior without timing it. This copies the project to a temporary directory and adds one assignment to `src/projectClone.ts`.

```ts
export const probe: ProjectClonePhase = "queued";
```

The phase type is inferred from Effect's schema. The full check must return exit code 2 and the exact TS2322 diagnostic from the pinned Go compiler, including all four valid phases. With `--noCheck` the same assignment must produce no diagnostic and exit successfully. Both modes must list the same 395 paths and pass a separate content hash for the altered project. The runner prints a JSON record per passing compiler and leaves the timed project and results alone. [All 22 configurations passed](results/probes.jsonl), including both packed BAML programs.

### Verify project output

Run `python3 -B bench/check_emit.py` after preparing the project and the Go reference. This test works in a temporary copy. It compares both process streams, exit status, output paths and file hashes against Go. The [recorded results](results/contracts-emit.jsonl) cover two kinds of build.

- With `--rootDir src --sourceMap`, both compilers wrote 79 JavaScript files and their 79 maps with no errors.
- With declarations, both kinds of map and the project's original root settings, five inferred types are too large to serialize (TS7056) and the project needs an explicit root directory (TS5011). Both compilers exited with status 1 and still wrote the same 308 files. This checks which files survive a failed build.

All 21 configurations compared against Go matched in both cases. Use `--native` for standalone executables, for example `python3 -B bench/check_emit.py --native --compiler .tools/theo/build/ts-rattle`. For the hosted builds use just `--compiler` with the executable path. Add `--shared` for the synchronized storage control. Each successful comparison prints the same two records as the file above.

## Measurements outside the timer

- [The module check](../tests/translation.py) reads the pinned signatures and scans each generated file for its source name and top-level functions. It checks the full set in both directions. Generic bodies here exclude the two generic [identity helpers](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/baml_src/ns_identity/reference.baml), which are handled at call sites along with two non-generic helpers. Source syntax counts below include all four.
- For generated function lengths we count from a top-level `pub fn` through its closing brace in the formatted `unit_*.rt` files. We exclude blank lines and lines starting with `//` after trimming. Both snapshots use the same formatter and 120-column setting. This includes specialized bodies and dispatchers and excludes storage declarations and runtime code. Percentiles use nearest rank.
- [lineage.py](lineage.py) counts branch points in each concrete BAML function body. It counts conditions, loops, logical short circuits, null coalescing, alternatives after the first arm of a match or catch, guards on those arms, and `let` with an `else` block. Each field guarded by an optional chain counts once, so `a?.b.c` contributes two. This is a measure of source structure. It does not count executed branches. Percentiles use nearest rank. Frame counts cover class names ending in `Frame` in both checkouts.
- The [source comparison](results/lineage.json) counts overlapping runs of five trimmed lines within each file, omitting blank and line-comment-only lines. Moving a function between files keeps its internal matches. Repeated runs match at most as many times as they occur in both trees. Each denominator is the number of runs in the earlier tree.
- The `rust_unique` and `baml_unique` counts repeat this comparison for each checker and parser alone. A run must occur exactly once in the earlier component and at least once in the later component. Rust uses `checker` and `frontend/parser` under `ts_goport/src`, then `goport_core/src`. BAML uses the manifest entries under `ns_checker` and `ns_parser`, then `src/checker` and `src/parser` in both Rattle builds.
- For Rust we include `crates/ts_goport/src` and the `parts/*/src` trees. For both of Theo's Rattle builds we use the `src` trees in `crates/goport*`, `crates/ts_goport` and `crates/tsgo`. This omits separate test and support crates.
- For BAML we use the production manifest. For our Rattle builds we include all `.rt` files under `src`, including generated support code and the runtime. The count of unchanged modules considers only `unit_*.rt` files and compares their complete bytes. Use a checkout with both recorded commits available to `git archive`. A few matching lines can be boilerplate, and even an automatic syntax change can break a match.
- The `regeneration` comparison holds the translator fixed and varies the BAML revision. It matches modules by the BAML path in their first line and compares SHA-256 digests of both input and output. Use `--before` to select the earlier generated tree if it is outside `target/before`. The separate `translated` comparison holds BAML fixed and varies the translator.
- [pools.py](pools.py) instruments a **copy** of a build. A batch starts with empty typed pools, appends records and retains them until exit. The length of a pool counts entries created. The frame group uses names ending in `Frame`. These counts exclude the interner, spare capacity, nested buffers and the host. They differ from both malloc counts and peak memory. Run `python3 -B bench/pools.py after --rust` and `python3 -B bench/pools.py before --source target/before --rust` to write per-type counts in `frontend.json` and `check.json` under `target/pools-{after,before}`. Pick a fresh name on a repeat run.

Each instrumented run starts a fresh process. `slot_bytes` multiplies the number of entries in each pool by the size of its element type. For example, it includes each vector header and excludes the elements allocated behind that header. This lets us separate changes in the number of work items from changes in their layout.

### Isolate two changes to the BAML source

[variant.py](variant.py) copies the refactored Rattle program to a new directory. The `references` build restores the parser module from before [the module reference refactor](https://github.com/none23/ts-baml/commit/9158f28b0958227a57f4088da4c48e7e6a759367). The `recursion` build restores the checker module from before [the recursion identity refactor](https://github.com/none23/ts-baml/commit/827aacfe019d017350002f863e49f8fbe0cf313e). The `both` build restores both modules. Each source file changed in just one commit between the pins. Keeping the rest of the refactored compiler fixed lets us ask which costs those changes explain.

```sh
python3 -B bench/pools.py after-sites --sites
python3 -B bench/pools.py before-sites --source target/before --sites
for name in references recursion both; do
  python3 -B bench/pools.py "restored-$name" --source "target/restore-$name"
  python3 -B bench/check_emit.py --compiler "target/restore-$name/target/ts-rattle"
done
```

`--sites` traces two types of entries through the [collection constructors](pools.py) to the generated code. It writes `frontend-sites.json` and `check-sites.json` with counts by file, line and column. The runner checks that locations are present and counts add up to the observed pool lengths for both byte buffers and lists of checker types.

Rattle [only records caller locations for an unconfined crate](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/compiler/driver/src/passes/locations.rt#L4-L7). For tracing, we give the instrumented copy an [`.rs` root](https://github.com/anthropics/rattle/blob/3237c1496bb7566637d2bacf51c67d8c984d4e56/rattle/tests/dialect/README.md#rs-files) that still calls the plain Rattle modules. The complete per-type entry counts and sizes matched the plain-root builds for both snapshots and both modes. The release and timing binaries have no instrumentation.

### Keep the helpers and change when they allocate

[This patch](defer.patch) changes two files in a private copy of the BAML sources and their two expected hashes. It skips the empty buffer on a miss and creates the type list only for an intersection. Both implementations use the same traversal order. Start with the toolchain and sibling repository used above.

```sh
d=target/deferred
baml=$(realpath ../ts-baml)
mkdir "$d" "$d/target"
git archive HEAD -- src/runtime src/runtime.rt src/driver.rt src/host.c \
  port scripts UPSTREAM.json bench/pack.py bench/before.py | tar -xf - -C "$d"
python3 -B "$d/port/source.py" "$baml"
git apply --directory="$d" bench/defer.patch
python3 -B "$d/bench/pack.py" --repo "$baml"
python3 -B "$d/port/generate.py"
"$d/scripts/build" --release
bin="$d/target/ts-rattle"
python3 -B bench/pools.py deferred --source "$d"
python3 -B bench/run.py --host deferred="$bin" --probe
python3 -B bench/check_emit.py --compiler "$bin"
python3 -B bench/instructions.py deferred "$bin" --transport host --cpu 4
```

The pack step checks the edited sources with the BAML toolchain. The Rattle build reads the edited sources through the same translator as the release. Compare the two source trees with `diff -qr src "$d/src"`. Only the two modules named in [the results](results/deferred.json) should differ.

To reproduce the focused checks, run the [native harness setup](../README.md#verification) first. The selection includes paths matching the saved expression, in corpus file order. The VM subset uses ten named cases that exercise both edits.

```sh
ulimit -s 131072
GOMAXPROCS=1 python3 -B - <<'PY'
import json, re, subprocess, sys
from pathlib import Path

trial = Path("target/deferred")
record = json.loads(Path("bench/results/deferred.json").read_text())
names = json.loads(Path(".tools/source/tests/compiler-suite/corpus.json").read_text())["cases"]
pattern = re.compile(record["emit_cases"]["case_name_pattern"], re.I)
for binary, out, cases, code in [
    ("ts-rattle", "cases", list(filter(pattern.search, names)), 2),
    ("ts-baml", "vm", record["vm_emit"]["selection_paths"], 0),
]:
    args = [sys.executable, "-B", "tests/corpus.py", trial / "target" / binary,
            "--lane", "emit", "--timeout", "600", "--output", trial / out]
    result = subprocess.run(args + [arg for case in cases for arg in ("--case", case)])
    assert result.returncode == code
PY
```

Status 2 for Rattle records four known harness rejections. Check the separate exact, difference and rejection counts in `summary.json`.

### Memory across watch edits

[watch.py](watch.py) opens a fresh watched project with one source and three explicit library files. It alternates between a type error and a valid assignment for 50 edits. Each sample waits for the correct TS2322 count and completion message. On Linux it sums `Pss_Anon` and `SwapPss` in KiB over the process tree, including the launcher. This measures anonymous memory and any swapped pages at the end of each cycle. It excludes resident file mappings such as code.

Each edit overwrites the source in one write. The valid assignment uses spaces in place of quotes, so the source never shrinks. Truncating first could produce a separate rebuild of the empty file. Holding the file open between truncation and writing reproduced both notifications in Go and both plain Rattle builds.

For the watch measurements, `after`, `before`, `rustc` and `before-rust` in [the raw samples](results/watch.jsonl) are controls from [the build before caching](https://github.com/none23/ts-rattle/tree/cbf9f6d80a891d6e6e8b3a5c3c839e82dcd9850a). The `shared-tables` build contains the [Unicode table change](https://github.com/none23/ts-rattle/commit/8a9ddfb48cf7fb4c55a072a748686cb4d608fe9b). The current builds are `plain-after` and `plain-before`. The standalone compiler names follow the setup above.

```sh
baml=$(realpath ../ts-baml)
mkdir target/uncached target/cached
git archive cbf9f6d | tar -xf - -C target/uncached
git archive 8a9ddfb | tar -xf - -C target/cached
target/cached/scripts/build --release
(
  cd target/uncached
  scripts/build --release
  scripts/build-rust --release
  python3 -B bench/before.py "$baml"
  target/before/scripts/build-rust --release
)
taskset -c 2 python3 -B bench/watch.py after target/uncached/target/ts-rattle --host
taskset -c 2 python3 -B bench/watch.py before target/uncached/target/before/target/ts-rattle --host
taskset -c 2 python3 -B bench/watch.py shared-tables target/cached/target/ts-rattle --host
taskset -c 2 python3 -B bench/watch.py plain-after target/ts-rattle --host
taskset -c 2 python3 -B bench/watch.py plain-before target/before/target/ts-rattle --host
taskset -c 2 python3 -B bench/watch.py baml target/ts-baml --host
taskset -c 2 python3 -B bench/watch.py before-baml target/before/target/ts-baml --host
taskset -c 2 python3 -B bench/watch.py go target/ts-go
taskset -c 2 python3 -B bench/watch.py theo .tools/theo/build/ts-rattle
```

We ran three rounds on CPU 2, reversing compiler order in the second round. We measured the two packed VM builds together in a separate set of rounds with the same settings. For each process the growth is the last reading minus the first. The report uses the median of those three differences. The script emits one JSON line. The stored samples also record the round number. Add `--steps 500` for [the longer runs](results/watch-long.jsonl), one independent process per selected build.
