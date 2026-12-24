# How fast this port is

A normal run checks [the benchmark project](README.md#workload) in 112 ms. Microsoft's Go compiler at the same TypeScript revision takes 1,014 ms. The first version of this port took 9.86 s on one core, and that number is now 0.198 s.

All times come from an Intel Core i7-12700H with 6 fast cores and 8 slow ones, running Linux, on December 24, 2026. They are medians.

## Eleven projects

Each compiler ran 8 times per project with every core available, as it would from a shell. Times are in ms.

| Project | This port | Go | This port, one thread | Go, one thread | This port, `--noCheck` | Go, `--noCheck` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| T3 Code contracts | 112 | 1,014 | 169 | 1,635 | 19.1 | 68 |
| Effect's own source | 434 | 1,836 | 1,057 | 5,426 | 269 | 1,271 |
| arktype | 149 | 774 | 229 | 1,302 | 11.2 | 49 |
| drizzle-orm | 105 | 677 | 176 | 956 | 13.3 | 107 |
| kysely | 39.4 | 212 | 66 | 369 | 8.9 | 48 |
| query-core | 22.9 | 211 | 44 | 274 | 8.6 | 46 |
| rxjs | 30.5 | 254 | 56 | 332 | 13.1 | 76 |
| ts-pattern | 19.1 | 194 | 33.2 | 231 | 5.0 | 39.4 |
| type-fest | 141 | 968 | 322 | 1,831 | 8.1 | 47 |
| typebox | 29.3 | 184 | 54 | 342 | 8.2 | 48 |
| zod | 94 | 570 | 174 | 1,054 | 25.1 | 117 |

In the geometric mean Go takes 6.8 times as long by default, 6.2 times with `--singleThreaded` and 5.4 times with `--noCheck`.

The nine projects below Effect are the ones [our profile](../scripts/profile) was recorded on, so our build is tuned to them. The benchmark project and Effect's source are not among them.

## One process

One process on one fast core, 20 rounds, with [the runner's checks](README.md#workload) that both read the same 395 files.

| Compiler | `--noCheck` | Check | Peak memory |
| --- | ---: | ---: | ---: |
| This port | 44 ms | 198 ms | 175 MiB |
| Microsoft Go | 217 ms | 1,502 ms | 432 MiB |

## Weak spots

- **Many compilers at once.** One run on the benchmark project takes about 110 ms. Two at a time take 175 ms, four take 286 ms and eight take 587 ms, since each starts four processes.
- **Types that many files share.** The checkers are processes and can't share types, so each works out the ones it needs. On the benchmark project four of them use 2.3 times the CPU time of one.
- **Watch mode**, [below](#watch-mode).

## The output

Ours matches Go on all eleven projects, including the 4,721 lines of diagnostics for Effect's source. [The README](../README.md#how-it-is-tested) covers the corpus and the other tests.

## What makes it fast

- **Memory.** Every object is at a fixed address and a reference is four bytes. Facts about nodes, symbols and types are fields, not entries in maps.
- **Work done at build time.** The release holds TypeScript's own libraries already parsed and bound.
- **Several processes.** Large programs are parsed, checked and written by several processes. User files are divided the way Go divides them. The library files are shared out, and a checker that is done takes files from a busy one.
- **Doing less.** The checker remembers questions it gets asked again, and creates members of types when a comparison reaches them.
- **Machine code.** The compiler inlines by a recorded profile. [A layout tool](../third_party/README.md#build-tools) then puts the code that runs side by side.

Nothing is kept between two runs.

## Watch mode

[One file, edited 500 times](README.md#memory-across-watch-edits), adds 165 MiB of anonymous memory to our session, which starts at 14 MiB. Ours frees memory only when it exits, so restart a session that runs for days.
