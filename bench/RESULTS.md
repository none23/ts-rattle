# Starting a Rattle port from BAML

**I'd start from Rust for a new Rattle implementation.** I'd start from this BAML tree to preserve its behavior or study the decisions made during its refactor. The strongest evidence for each choice comes from the code we could carry across and from changing two modules in isolation.

## What carried across

Rattle accepts a Rust dialect. Both ports used that dialect first, then moved to plain Rattle. [We measured](results/lineage.json) how much of each starting tree survived each step by looking for [five consecutive lines](README.md#measurements-outside-the-timer) of the earlier code in the later tree.

| Earlier tree → later tree | Theo, starting from Rust | This port, starting from BAML |
| --- | ---: | ---: |
| Original → Rust dialect | 94.0% | 0.5% |
| Rust dialect → plain Rattle | 85.5% | 95.9% |
| Original → plain Rattle | 79.6% | 0.5% |

The large advantage for Rust is at the start. Theo could compile much of [his Rust code](https://github.com/pingdotgg/ts-rust/tree/c816e7c52171bf8da40db6a4e0e3febcfe086288) in [Rattle's Rust dialect](https://github.com/pingdotgg/ts-rattle/tree/8b3c3541572c84c2cc52c5ad210a009c75c7e3d9) directly. Translating BAML changes even a simple function signature and field access. Its 1,526 matching runs include multiline lists of arguments, such as `checker`, `left`, `operator_token`, `right`, `left_type`. These percentages measure textual similarity. They can't tell us how many hours either port took.

The second step was much more local for us. Between [our dialect build](https://github.com/none23/ts-rattle/tree/f0178c65a63bf75e57137dc0c3b3eb3c2ddb24eb) and [plain Rattle](https://github.com/none23/ts-rattle/tree/1477befca0fe1acda6570890b6e5ba1b1167cd39), 862 of 1,739 translated source modules stayed byte-identical. We regenerated the other 877 from shared rules. Even there, most lines were unchanged. Both builds use the same BAML snapshot. [Theo's later tree](https://github.com/pingdotgg/ts-rattle/tree/7816fdbcce30d89ebb68157f62fccedd50874434) also includes other development. The second row measures all of that change.

For the BAML source the reusable part was the compiler's structure. We could keep its parser, work stacks, caches, interfaces and ordered diagnostic checks. One [translator](../port) handles all 1,740 production files and the older snapshot. It also translates the original internal test functions and two observers used to run Microsoft's build and watch scenarios.

The [module check](../tests/translation.py) gives a second way to measure reuse. It pairs each source function with the public definitions in the corresponding Rattle module by owner and name. It checks which functions have separate definitions, which were specialized and which implement reference identity. It also accounts for the generated interface dispatchers. A matching definition establishes coverage. The behavioral tests check its meaning.

| How the translator handled the source | [Before](results/translation-before.json) | [Refactored](results/translation-after.json) |
| --- | ---: | ---: |
| Source function and method bodies | 13,444 | 17,376 |
| One named Rattle function per body | 13,438 | 17,363 |
| Generic bodies → concrete functions | 2 → 7 | 9 → 70 |
| Identity helpers implemented at call sites | 4 | 4 |
| Total translated definitions | 13,445 | 17,433 |
| Additional interface dispatchers | 486 | 486 |

The cost was implementing behavior the BAML VM supplied. For example, two mutable records can have equal fields while still denoting distinct syntax nodes. [Typed handles](../src/runtime.rt) keep identity stable when a pool grows. [Generated comparisons](../src/equality.rt) can also follow record contents. This design works under both Rattle and rustc. It retains temporary records for the life of the process.

### Moving from the Rust dialect to plain Rattle

The runtime became useful once we needed explicit checks. All BAML list reads already went through [one implementation](../src/runtime/collections.rt). Adding checked negative indexing there covered the compiler. [One arithmetic rule](../port/emit.py#L830) handles integer overflow, intentional wrapping and shifts. JavaScript needs NaN for expressions such as `0 / 0`. [The floating-point helpers](../src/runtime/floats.rt) use Rattle's `MaybeNan`. We compare the folded values in JavaScript and declarations against Go, including invalid roots, negative shifts and signed zero.

One cost appeared only when generating machine code. Our 3,102 storage pools are grouped by type. Deriving `Drop` added a constraint for every associated cell type and exceeded Rattle's limit for a single function. A small program that only constructed and released the two heaps reproduced it. [Deriving from the existing bounds](../port/generate.py#L178) let both heaps compile without changing the layout. This problem followed from our choice of storage for the port.

The original Python transport also carried over, including a [race in mapper cleanup](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/scripts/ts_baml_mapper_process.py#L151-L160). An editor request could succeed while a worker lost a final diagnostic. In a test with 561 lines of stderr followed by a reply, the port lost diagnostics in 7 of 24 runs. [Waiting for the readers before closing their pipes](../host/mapper.py#L182-L190) fixed all 24. [Live editor comparisons](../README.md#editor-behavior) now check for worker errors too.

### A difference in scheduling

BAML launches an API writer and then saves its handle. A native thread can answer before its parent gets to that second step. The reader can then wait for the previous writer and block on input while the next request sits in its queue. In four of 30 translated sessions, a checker cleanup timer happened to wake the reader about 30 seconds later. This occurred with both BAML snapshots under Rattle and with the refactored code under rustc. Five runs of the packed BAML program and ten of Go had no such pause. The sample is too small to estimate how often this happens.

[Forcing that order](../tests/writer.py) before a timer existed caused a 45-second timeout. We made the worker wait for the parent to release its existing semaphore. All 30 sessions with forced timing then passed. The normal release completed 120 sessions on one CPU and 120 with seven logical CPUs available. Each made 23 real API calls. The longest request after initialization took 76 ms or less across both sets. These were stress checks under load.

This is where the refactor helped most directly. The new source separates the code that sends a response from the code that schedules it. That made it easier to see what the two tasks expected of one another. [The translation rule](../port/emit.py#L1535) works on both snapshots because they share the same receipt registration function.

## What the refactor bought us

The newer code is easier to audit locally. In [13,109 functions with matching names and owners](results/lineage.json), the 95th percentile of branch points fell from 24 to 12. The total across the program fell only 5.5%. Some work moved into the 4,267 new functions. For example, [option validation](../src/compiler/unit_option_validation.rt#L4) now reads as a guard and eleven ordered calls. The [source comparison](README.md#what-the-refactor-changed) explains how we counted branches, moves and renames.

The change is visible in the generated Rattle too. The main option validation function went from 721 lines to 23. Across **all** generated public functions, including the new helpers, the median grew slightly from 23 lines to 25. The benefit shows up in the longest functions.

| Generated Rattle function size | [Before](results/translation-before.json) | [Refactored](results/translation-after.json) |
| --- | ---: | ---: |
| 95th percentile, lines | 144 | 89 |
| 99th percentile, lines | 318 | 145 |
| Functions over 200 lines | 352 | 77 |
| Lines across all functions | 639,946 | 646,010 |

Adding short helpers can lower a percentile. The absolute count over 200 lines also fell by **78%** while the total line count rose by about 1%. That is the clearest benefit of starting with the refactored BAML tree.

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

- The [parser](../src/parser/unit_references.rt#L341) selects a spelling for each byte it examines. A byte other than `i` or `r` produces an empty byte buffer. The old scan used a numeric miss. Restoring it removes **1,049,003 buffers** in both modes. All other pool counts stay fixed.
- The [checker](../src/checker/unit_recursion_identity.rt#L208) puts the initial type on a work list before it knows whether there is an intersection to traverse. The old helper handled simple types directly. Work lists created at this site went from 15,345 to 1,528,770. Restoring the old helper removes **1,513,425 type lists** in the full check. All other pool counts stay fixed.

Together the changes add **2,562,428 entries**. With both old modules, the rest of the newer snapshot saves **1,071,001 entries** relative to the older snapshot. That explains the observed net increase of 1,491,427. The intervening history includes functional changes too. Only the module swaps isolate these particular edits.

### The same operations on the Rust path

The 12 lines of `has_matching_recursion_identity` are byte-identical in [Theo's Rust source](https://github.com/pingdotgg/ts-rust/blob/c816e7c52171bf8da40db6a4e0e3febcfe086288/crates/ts_goport/src/checker/relater_p1.rs#L2668-L2679), [his first Rattle port](https://github.com/pingdotgg/ts-rattle/blob/8b3c3541572c84c2cc52c5ad210a009c75c7e3d9/crates/goport_core/src/checker/relater_p1.rs#L2738-L2749) and [his plain Rattle port](https://github.com/pingdotgg/ts-rattle/blob/7816fdbcce30d89ebb68157f62fccedd50874434/crates/goport_core/src/checker/relater_p1.rt#L2802-L2813). It visits intersection members recursively and compares other types directly. [Our source](https://github.com/none23/ts-baml/blob/ee21f18d6ba65140c28d6db0c9d1dec782c93a68/baml_src/ns_checker/recursion_identity.baml#L130-L163) keeps the traversal on an explicit stack. That avoids a native call for each level of nesting, but a single-element stack costs a whole list even for a simple type.

The module scan shows the same advantage for Rust. [The original](https://github.com/pingdotgg/ts-rust/blob/c816e7c52171bf8da40db6a4e0e3febcfe086288/crates/ts_goport/src/ast/utilities_p3.rs#L1618-L1646) and [the plain Rattle version](https://github.com/pingdotgg/ts-rattle/blob/7816fdbcce30d89ebb68157f62fccedd50874434/crates/goport_core/src/ast/utilities_p3.rt#L1631-L1659) search for either initial byte and compare borrowed slices. Neither needs to construct a buffer for a miss. Both choices were already present in Rust before the port.

These examples explain a fraction of the cost. In the refactored port, the full check stored 6,173,039 explicit frame records occupying 389.7 MiB, about a quarter of its typed pool space. The older port used 393.3 MiB for frames. This larger cost is shared by the two BAML versions and depends on how our runtime represents them.

For a maintained port I would keep the split into named helpers, use a numeric or optional result for a scan miss, and defer building the work list until an intersection actually needs it. The main build keeps the refactored source behavior so these costs remain visible.

## What happens in watch mode

**Long-lived sessions are the main limitation of this port.** In a [one-file watch project](README.md#memory-across-watch-edits) we alternated between valid and invalid assignments. All 4,995 initial builds and edits across the two experiments gave the expected diagnostic count.

Growth in anonymous memory since the initial compile, in MiB. The first column is the median of [three independent sessions](results/watch.jsonl) per build. The last two columns come from [a separate longer session](results/watch-long.jsonl) on six builds.

| Implementation | 50 edits | 250 edits | 500 edits |
| --- | ---: | ---: | ---: |
| Refactored BAML → plain Rattle | 26.0 | 130.2 | 261.0 |
| Earlier BAML → plain Rattle | 25.9 | 130.4 | 260.6 |
| Theo's plain Rattle port | 2.2 | 3.1 | 3.3 |
| Microsoft Go, same TypeScript revision | 5.3 | 5.2 | 5.4 |
| Rust, same TypeScript revision | 4.7 | 6.3 | 8.3 |
| Refactored BAML → Rattle, before caching | 37.5 | 180.7 | 357.6 |
| Earlier BAML → Rattle, before caching | 37.5 | — | — |
| Refactored BAML → Rattle, after caching | 25.8 | — | — |
| Refactored BAML → rustc, before caching | 35.9 | — | — |
| Earlier BAML → rustc, before caching | 35.9 | — | — |
| Theo's later Rust starting point | 1.9 | — | — |
| Theo's initial Rattle port, rustc | 1.8 | — | — |
| Theo's initial Rattle port, Rattle | 2.2 | — | — |

Changing the BAML snapshot barely moved this result. Changing the way we store one table did. Each checker used to decode three integer arrays and a byte buffer from generated Unicode data. The arrays alone occupied about 8.8 MB more after 50 edits. In the earlier dialect build, [sharing the data per heap](../src/text/unit_js_case.rt#L106) while allocating a fresh table record for each checker cut median growth **31%**. The plain Rattle compiler also uses that cache.

The current port still grew by another 130.8 MiB over the last 250 edits. Its arenas keep temporary records, strings and buffers until exit. For an editor or a watch service, I would prioritize reclaiming that storage over further changes to the BAML helpers. These growth rates apply to this project and edit sequence.
