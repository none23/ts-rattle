# How fast this port is

A normal run checks [the benchmark project](README.md#workload) in 108 ms. [Theo's Rattle port](https://github.com/pingdotgg/ts-rattle/tree/7816fdbcce30d89ebb68157f62fccedd50874434) takes 155 ms. The first version of this port took 9.86 s on one core, and that number is now 0.198 s.

Theo's is still ahead in some setups. His optional `--fast` mode checks the same project in 80 ms, and [other cases](#where-theos-port-is-faster) are below.

All times come from an Intel Core i7-12700H with 6 fast cores and 8 slow ones, running Linux, on December 24, 2026. They are medians.

## Eleven projects

Each compiler ran 24 times per project with every core available, as it would from a shell. Times are in ms, and lower is better.

| Project | Ours | Theo | Theo `--fast` | Ours, one thread | Theo, one thread | Ours, `--noCheck` | Theo, `--noCheck` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| T3 Code contracts | 108 | 155 | **80** | **170** | 324 | **19** | 24 |
| Effect's own source | 496 | 504 | **326** | **1,148** | 1,597 | **248** | 280 |
| arktype | **146** | 162 | 160 | **229** | 345 | **10.8** | 11.6 |
| drizzle-orm | **104** | 150 | 151 | **179** | 289 | **13.0** | 14.5 |
| kysely | 38.7 | **37.5** | 39.6 | **67** | 107 | **8.7** | 10.1 |
| query-core | **22.8** | 35.0 | 24.5 | **44** | 72 | **8.0** | 9.7 |
| rxjs | 30.0 | 33.4 | **23.7** | **57** | 91 | **12.6** | 12.7 |
| ts-pattern | **18.7** | 34.1 | 28.1 | **35** | 59 | **4.8** | 8.1 |
| type-fest | **146** | 168 | 176 | **329** | 528 | **8.2** | 10.5 |
| typebox | **29.0** | 29.1 | 30.0 | **53** | 90 | **8.0** | 10.4 |
| zod | **94** | 101 | 109 | **173** | 270 | 25.2 | **24.1** |

In the geometric mean, Theo's port takes 1.22 times as long as ours by default, 1.61 times with `--singleThreaded` and 1.18 times with `--noCheck`. His `--fast` takes 1.04 times as long as our default.

Much of that comes from where the processes run. Ours asks for the fast cores, and Theo's takes what Linux gives it. With both limited to the 6 fast cores, the default modes are about even:

| Limited to the fast cores | Ours | Theo | Theo `--fast` | Ours, one thread | Theo, one thread | Ours, `--noCheck` | Theo, `--noCheck` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| T3 Code contracts | 105 | 117 | **64** | **169** | 191 | **18** | 21 |
| Effect's own source | 486 | 379 | **373** | 1,135 | **974** | 241 | **203** |
| arktype | 145 | **137** | 138 | 226 | **217** | 10.3 | **8.4** |
| drizzle-orm | **101** | 116 | 115 | 178 | **170** | 12.5 | **10.1** |
| kysely | 37.5 | **33.1** | **33.1** | 66 | **65** | 8.3 | **7.2** |
| query-core | 21.8 | 23.7 | **20.8** | 42.9 | **42.8** | **7.3** | 7.6 |
| rxjs | 29.2 | 27.1 | **19.6** | 56 | **54** | 12.1 | **9.1** |
| ts-pattern | **17.7** | 23.3 | 23.4 | **33** | 35 | **4.2** | 6.0 |
| type-fest | **143** | 150 | 151 | **323** | 343 | 7.6 | **6.8** |
| typebox | 28.1 | **25.1** | 25.4 | **53** | 55 | 7.6 | **7.3** |
| zod | 92 | **70** | 97 | 171 | **160** | 23.8 | **17.1** |

Here Theo's port takes 0.98 times as long as ours by default, 0.99 times with one thread and 0.92 times with `--noCheck`.

Two things tilt these tables. The nine projects below Effect are the ones [our profile](../scripts/profile) was recorded on, so our build is tuned to them. The benchmark project and Effect's source are not among them. Theo's port also follows a later TypeScript revision.

## Against Go and Rust

One process on one fast core, 20 rounds, with [the runner's checks](README.md#workload) that all four read the same 395 files.

| Compiler | `--noCheck` | Check | Peak memory |
| --- | ---: | ---: | ---: |
| This port | 44 ms | 198 ms | 175 MiB |
| Theo's Rattle port, TypeScript 7.2 | 52 ms | 205 ms | 137 MiB |
| Rust port at our TypeScript revision | 139 ms | 695 ms | 285 MiB |
| Microsoft Go at our TypeScript revision | 217 ms | 1,502 ms | 432 MiB |

This port was ahead of Theo's in all 20 rounds. A check executes 1.64 billion instructions in ours and 1.76 billion in his.

Writing files gives a similar picture. With every core, JavaScript takes us 145 ms and Theo 154 ms. With declarations and source maps it is 367 ms and 457 ms. On one fast core, declarations take us 648 ms and Theo 607 ms.

## Where Theo's port is faster

- **`--fast`.** His threads share one store of types, so none of them works out a type that another already has. Our checkers are processes and can't share types. This helps most where files use the same large types, as contracts and Effect do.
- **Effect's own source.** With one thread ours executes 22% more instructions there.
- **Many compilers at once.** Two at a time take ours 175 ms and Theo's 200 ms. Four take 286 ms and 246 ms, and eight take 587 ms and 443 ms. Four processes cost more memory and more page faults than four threads.
- **Memory.** One process of ours peaks at 175 MiB on the benchmark project, against 137 MiB.
- **Watch mode**, [below](#watch-mode).

## The output

Ours matches Go on all eleven projects, including the 4,721 lines of diagnostics for Effect's source. Theo's prints different diagnostics for Effect and drizzle-orm. His later TypeScript revision may explain that, and we didn't look into it. [The README](../README.md#verification) covers the corpus and the other tests.

## What made it faster

- **Memory.** Every object is at a fixed address and a reference is four bytes. Facts about nodes, symbols and types that the BAML source keeps in maps are fields here.
- **Recursion.** The BAML source walks trees and types with work stacks. This port uses plain recursive functions.
- **Work done at build time.** The release holds TypeScript's own libraries already parsed and bound. Theo's does this too.
- **Several processes.** Large programs are parsed, checked and written by several processes. User files are divided the way Go divides them. The library files are shared out, and a checker that is done takes files from a busy one.
- **Doing less.** The checker remembers questions it gets asked again, and creates members of types when a comparison reaches them.
- **Machine code.** The compiler inlines by a recorded profile. [Theo's layout tool](../third_party/README.md#build-tool) then puts the code that runs side by side.

[port/changes.patch](../port/changes.patch) has the changes to the BAML source. Nothing is kept between two runs.

## Watch mode

[One file, edited 500 times](README.md#memory-across-watch-edits), adds 165 MiB of anonymous memory to our session, which starts at 14 MiB. Theo's goes from 5 to 8 MiB. Ours frees memory only when it exits, so restart a session that runs for days.

## The first version

[An earlier study](https://github.com/none23/ts-rattle/blob/a45ba73975d9e3a6dc3c3eb42b7088ba03de719a/bench/RESULTS.md) compared the unchanged BAML source, translated to Rattle, with its BAML original and with Theo's ports. It covers what carried over from BAML and what the refactor of the BAML source changed.
