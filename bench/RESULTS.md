# Starting a Rattle port from BAML

**I'd start from Rust for a new Rattle implementation.** I'd start from this BAML tree to preserve its behavior or study the decisions made during its refactor. The strongest evidence for each choice comes from the code we could carry across and from changing two modules in isolation.

## What carried across

Rattle accepts a Rust dialect. In [Theo's initial Rattle tree](https://github.com/pingdotgg/ts-rattle/tree/8b3c3541572c84c2cc52c5ad210a009c75c7e3d9), **94.0%** of the five-line sequences measured in [his Rust tree](https://github.com/pingdotgg/ts-rust/tree/c816e7c52171bf8da40db6a4e0e3febcfe086288) still occur. Even the [later plain Rattle version](https://github.com/pingdotgg/ts-rattle/tree/7816fdbcce30d89ebb68157f62fccedd50874434) retains **79.6%**. These are [overlapping windows](README.md#measurements-outside-the-timer) of nonblank source with line comments removed. They measure text reuse. They tell us little about the time spent making the remaining code work.

For the BAML source the reusable part was the compiler's structure. We could keep its parser, work stacks, caches, interfaces and ordered diagnostic checks. One [translator](../port) handles all 1,740 production files and the older snapshot. It also translates the original internal test functions and two observers used to run Microsoft's build and watch scenarios.

The cost was implementing behavior the BAML VM supplied. For example, two mutable records can have equal fields while still denoting distinct syntax nodes. [Typed handles](../src/runtime.rt) keep identity stable when a pool grows. [Generated comparisons](../src/equality.rt) can also follow record contents. This design works under both Rattle and rustc. It retains temporary records for the life of the process.

The original Python transport also carried over, including a [race in mapper cleanup](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/scripts/ts_baml_mapper_process.py#L151-L160). An editor request could succeed while a worker lost a final diagnostic. In a test with 561 lines of stderr followed by a reply, the port lost diagnostics in 7 of 24 runs. [Waiting for the readers before closing their pipes](../host/mapper.py#L182-L190) fixed all 24. [Live editor comparisons](../README.md#editor-behavior) now check for worker errors too.

### A difference in scheduling

BAML launches an API writer and then saves its handle. A native thread can answer before its parent gets to that second step. The reader can then wait for the previous writer and block on input while the next request sits in its queue. In four of 30 translated sessions, a checker cleanup timer happened to wake the reader about 30 seconds later. This occurred with both BAML snapshots under Rattle and with the refactored code under rustc. Five runs of the packed BAML program and ten of Go had no such pause. The sample is too small to estimate how often this happens.

[Forcing that order](../tests/writer.py) before a timer existed caused a 45-second timeout. We made the worker wait for the parent to release its existing semaphore. All 30 sessions with forced timing then passed. The normal release completed 120 sessions on one CPU and 120 with seven logical CPUs available. Each made 23 real API calls. The longest request after initialization took 76 ms or less across both sets. These were stress checks under load.

This is where the refactor helped most directly. The new source separates the code that sends a response from the code that schedules it. That made it easier to see what the two tasks expected of one another. [The translation rule](../port/emit.py#L1526) works on both snapshots because they share the same receipt registration function.

## What the refactor bought us

The newer code is easier to audit locally. In [13,109 functions with matching names and owners](results/lineage.json), the 95th percentile of branch points fell from 24 to 12. The total across the program fell only 5.5%. Some work moved into the 4,267 new functions. For example, [option validation](../src/compiler/unit_option_validation.rt#L4) now reads as a guard and eleven ordered calls. The [source comparison](README.md#what-the-refactor-changed) explains how we counted branches, moves and renames.

The new source also introduced language features that the older compiler didn't exercise, including guarded arms and function-valued parameters. Implementing one shared decoder in BAML meant generating eleven concrete methods with our current lowering. A different translator could retain a generic method.

## Which changes cost memory

Both snapshots target the same Microsoft revision. The following builds all use our Rattle backend and the same [395-file project](README.md#reproduce). For the last three rows we copied one or two complete earlier modules into the **refactored** compiler. No other Rattle source changed. The project still produced the same [clean and partial output](results/contracts-emit.jsonl), and each build rejected the same invalid schema assignment.

| BAML source used by the port | Frontend entries | Full check entries | Full check slot MiB |
| --- | ---: | ---: | ---: |
| Before refactoring | 10,389,493 | 53,043,409 | 1,540.9 |
| Refactored | 11,202,403 | 54,534,836 | 1,589.0 |
| Earlier module reference scan | 10,153,400 | 53,485,833 | 1,565.0 |
| Earlier recursion identity helper | 11,202,403 | 53,021,411 | 1,554.3 |
| Both earlier modules | 10,153,400 | 51,972,408 | 1,530.3 |

The full check includes the frontend. An entry is one value appended to a typed pool. Slot size includes the header of a vector and excludes its separately allocated buffer. [Recorded counts](results/pools.json) include all pool differences for each module swap and sites with more than 10,000 allocations in the two modules. [Reproduction steps](README.md#isolate-two-changes-to-the-baml-source) describe how to get the complete per-type and per-line reports.

- The [parser](../src/parser/unit_references.rt#L340) selects a spelling for each byte it examines. A byte other than `i` or `r` produces an empty byte buffer. The old scan used a numeric miss. Restoring it removes **1,049,003 buffers** in both modes. All other pool counts stay fixed.
- The [checker](../src/checker/unit_recursion_identity.rt#L208) puts the initial type on a work list before it knows whether there is an intersection to traverse. The old helper handled simple types directly. Work lists created at this site went from 15,345 to 1,528,770. Restoring the old helper removes **1,513,425 type lists** in the full check. All other pool counts stay fixed.

Together the changes add **2,562,428 entries**. With both old modules, the rest of the newer snapshot saves **1,071,001 entries** relative to the older snapshot. That explains the observed net increase of 1,491,427. The intervening history includes functional changes too. Only the module swaps isolate these particular edits.

For a maintained port I would keep the split into named helpers, use a numeric or optional result for a scan miss, and defer building the work list until an intersection actually needs it. The main build keeps the refactored source behavior so these costs remain visible.

## What happens in watch mode

In a [separate watch test](README.md#memory-across-watch-edits) we alternated between valid and invalid source in one file. All 11 configurations gave the expected diagnostic count on the initial compile and every edit in each of three runs.

| Implementation | Median growth after 50 edits, MiB |
| --- | ---: |
| Older BAML port, Rattle | 37.6 |
| Refactored BAML port, Rattle | 37.6 |
| Older BAML port, rustc | 36.1 |
| Refactored BAML port, rustc | 35.7 |
| Refactored BAML port, Rattle with shared Unicode data | 25.8 |
| Microsoft Go, same TypeScript revision | 3.7 |
| Rust, same TypeScript revision | 4.0 |
| Theo's later Rust starting point | 10.0 |
| Theo's initial Rattle port, rustc | 8.0 |
| Theo's initial Rattle port, Rattle | 8.2 |
| Theo's plain Rattle port | 8.1 |

Changing the BAML snapshot barely moved this result. Changing the way we store a single table did. Each checker used to decode three integer arrays and a byte buffer from generated Unicode data. The arrays alone occupied about 8.8 MB more after 50 edits. [Sharing the data per heap](../src/text/unit_js_case.rt#L101) while allocating a fresh table record for each checker cut median growth **31%**. This change is in the main compiler.

This is still a limitation of our port. Its arenas keep other temporary records, strings and buffers until exit. A longer session, a bigger project or a different set of edits can change both the size and rate of growth. [All 51 readings per run](results/watch.jsonl) are available in KiB.
