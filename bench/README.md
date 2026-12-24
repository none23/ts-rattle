# Measure the compilers

[RESULTS.md](RESULTS.md) has the findings. This page covers the inputs and how to repeat the measurements. An [earlier study](https://github.com/none23/ts-rattle/blob/a45ba73975d9e3a6dc3c3eb42b7088ba03de719a/bench/RESULTS.md) compared the first port of the unchanged BAML source, its BAML predecessor and both of Theo's ports. Its tools and raw data are at that commit.

## Compilers

Start with the [build and reference setup](../README.md). Run from the repository root. Theo's release needs `musl-gcc` here, since with this machine's glibc the prestarted compiler fails its startup check.

```sh
git clone --revision=780dc512d64f40afebffa6a7028207649fb7ed1c https://github.com/pingdotgg/ts-rust .tools/ts-rust71
git clone --revision=7816fdbcce30d89ebb68157f62fccedd50874434 https://github.com/pingdotgg/ts-rattle .tools/theo
cargo build --release --locked --manifest-path .tools/ts-rust71/Cargo.toml \
  --target-dir "$PWD/target/ts-rust71" -p ts_goport --bin tsgo
(cd .tools/theo && CC=musl-gcc tools/release.sh)
scripts/build --release
```

`rust71` is the Rust port at our exact TypeScript revision. Theo's Rattle port follows a slightly later one.

## Workload

[prepare.py](prepare.py) verifies two archive hashes and extracts the production TypeScript sources for [T3 Code contracts](https://github.com/pingdotgg/t3code/tree/18d1c4db96696dea89f83a209ff5675a773ad5ea/packages/contracts) and Effect 4.1.3. No install scripts run.

The fixture inherits T3's strict options, `noEmit` and `skipLibCheck`, omits tests and the editor plugin, and provides the same 99 [declaration libraries](libraries.txt) as explicit inputs with `noLib`. This prevents either version from substituting its bundled libraries. Every invocation must exit successfully, write no diagnostics and return the same ordered 395 paths and content hashes from `--listFiles`. [run.py](run.py) rejects even a one-file difference.

```sh
python3 -B bench/prepare.py
python3 -B bench/run.py ours=target/ts-rattle theo=.tools/theo/build/ts-rattle \
  go=target/ts-go rust71=target/ts-rust71/release/tsgo \
  --rounds 30 --warmup 2 --cpu 4 --output target/samples.jsonl
```

The runner pins each process to one logical CPU with `--singleThreaded` and `GOMAXPROCS=1`. Each measurement uses a fresh process, warm OS file caches and no persistent build info. The frontend run adds `--noCheck`. The check run includes the frontend. Each pair of measured rounds uses a reproducibly shuffled compiler order and then its reverse. The JSON Lines records include the executable hash, input fingerprint and round. Negative rounds are warmups. Repeat an interrupted command with `--resume`.

The runner requests ordinary 4 KiB pages for every compiler, which removes a source of variation between rounds. Both Rattle ports ask for huge pages in normal use.

- `wall_s` measures the time until the command returns and closes its output streams. `tree_wall_s` includes waiting for any remaining children, for [builds that release memory in a child](https://github.com/pingdotgg/ts-rattle/blob/7816fdbcce30d89ebb68157f62fccedd50874434/crates/goport_cell/src/exit.rt#L14-L30).
- `cpu_s` is user and system time across the waited processes. `max_rss_kib` is the largest resident peak of one process.

[instructions.py](instructions.py) counts user-space instructions and cycles on the same project with `perf stat`.

```sh
python3 -B bench/instructions.py ours target/ts-rattle --cpu 4
```

### Eleven projects

[projects.py](projects.py) times whole commands with every core available, as a user runs them. It adds Effect's own source to the benchmark project, with TypeScript's own libraries, and the nine npm packages that [our profile](../scripts/profile) was recorded on. It downloads what is missing and checks the hashes.

```sh
python3 -B bench/projects.py ours=target/ts-rattle theo=.tools/theo/build/ts-rattle
python3 -B bench/projects.py ours=target/ts-rattle theo=.tools/theo/build/ts-rattle --cpus 0-11
```

`--cpus` restricts every compiler to some logical CPUs. On our machine 0-11 are the fast cores. To time Theo's `--fast`, wrap his program in a script that adds the flag. The projects differ in whether they have errors, so this runner doesn't look at the output. [The results](RESULTS.md#the-output) say how it compares.

## Check the output

`python3 -B bench/run.py ours=target/ts-rattle --probe` adds one assignment to a copy of the project.

```ts
export const probe: ProjectClonePhase = "queued";
```

The phase type is inferred from Effect's schema. The full check must return exit code 2 and the exact TS2322 diagnostic from the pinned Go compiler. With `--noCheck` the same assignment must produce no diagnostic.

`python3 -B bench/check_emit.py` emits the project twice in a temporary copy and compares both process streams, exit status, output paths and file hashes against Go. The declaration build fails on purpose. Five inferred types are too large to serialize, and both compilers must still write the same 308 files.

## Memory across watch edits

[watch.py](watch.py) opens a fresh watched project with one source and three library files. It alternates between a type error and a valid assignment. Each sample waits for the correct diagnostic count and completion message, then sums `Pss_Anon` and `SwapPss` over the process tree. This includes the Python host and excludes file mappings such as code.

```sh
taskset -c 2 python3 -B bench/watch.py ours target/ts-rattle --steps 500
taskset -c 2 python3 -B bench/watch.py theo .tools/theo/build/ts-rattle --steps 500
```
