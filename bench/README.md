# Measure the compilers

[RESULTS.md](RESULTS.md) has the findings. This page covers the inputs and how to repeat the measurements. Run everything from the repository root, after `scripts/build --release` and [the first two steps of the tests](../tests/README.md#what-you-can-run), which build Microsoft's Go compiler as `target/ts-go`. The runners take any compiler with TypeScript's command line, as `NAME=BINARY`.

## Workload

[prepare.py](prepare.py) verifies two archive hashes and extracts the production TypeScript sources for [T3 Code contracts](https://github.com/pingdotgg/t3code/tree/18d1c4db96696dea89f83a209ff5675a773ad5ea/packages/contracts) and Effect 4.1.3. No install scripts run.

The fixture inherits T3's strict options, `noEmit` and `skipLibCheck`, omits tests and the editor plugin, and provides the same 99 [declaration libraries](libraries.txt) as explicit inputs with `noLib`. So no compiler can substitute its bundled libraries. Every invocation must exit successfully, write no diagnostics and return the same ordered 395 paths and content hashes from `--listFiles`. [run.py](run.py) rejects even a one-file difference.

```sh
python3 -B bench/prepare.py
python3 -B bench/run.py ours=target/ts-rattle go=target/ts-go \
  --rounds 30 --warmup 2 --cpu 4 --output target/samples.jsonl
```

The runner pins each process to one logical CPU with `--singleThreaded` and `GOMAXPROCS=1`. Each measurement uses a fresh process, warm OS file caches and no persistent build info. The frontend run adds `--noCheck`. The check run includes the frontend. Each pair of measured rounds uses a reproducibly shuffled compiler order and then its reverse. The JSON Lines records include the executable hash, input fingerprint and round. Negative rounds are warmups. Repeat an interrupted command with `--resume`.

The runner requests ordinary 4 KiB pages for every compiler, which removes a source of variation between rounds. In normal use this port asks for huge pages.

- `wall_s` measures the time until the command returns and closes its output streams. `tree_wall_s` includes waiting for any remaining children, since a compiler may release its memory in one.
- `cpu_s` is user and system time across the waited processes. `max_rss_kib` is the largest resident peak of one process.

[instructions.py](instructions.py) counts user-space instructions and cycles on the same project with `perf stat`.

```sh
python3 -B bench/instructions.py ours target/ts-rattle --cpu 4
```

### Eleven projects

[projects.py](projects.py) times whole commands with every core available, as a user runs them. It adds Effect's own source to the benchmark project, with TypeScript's own libraries, and the nine npm packages that [our profile](../scripts/profile) was recorded on. It downloads what is missing and checks the hashes.

```sh
python3 -B bench/projects.py ours=target/ts-rattle go=target/ts-go --rounds 8
```

`--cpus` restricts every compiler to some logical CPUs. On a CPU with two kinds of cores, that can keep a run on the fast ones. The projects differ in whether they have errors, so this runner doesn't look at the output. [The results](RESULTS.md#the-output) say how it compares.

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
```
