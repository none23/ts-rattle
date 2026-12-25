# How fast this port is

A normal run checks [the benchmark project](README.md#workload) in 105 ms. Microsoft's Go compiler at the same TypeScript revision takes 902 ms. The first version of this port took 9.86 s on one core, and that number is now 0.198 s.

All times come from an Intel Core i7-12700H with 6 fast cores and 8 slow ones, running Linux, on December 25, 2026. They are medians. The [single-process times](#one-process) and the CPU time below are a day older.

## Eleven projects

Each compiler ran 8 times per project with every core available, as it would from a shell. Times are in ms.

| Project | This port | Go | This port, one thread | Go, one thread | This port, `--noCheck` | Go, `--noCheck` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| T3 Code contracts | 105 | 902 | 176 | 1,542 | 18.8 | 72 |
| Effect's own source | 411 | 1,957 | 1,037 | 5,446 | 263 | 1,275 |
| arktype | 141 | 785 | 221 | 1,286 | 11.0 | 54 |
| drizzle-orm | 75 | 696 | 175 | 1,012 | 13.4 | 126 |
| kysely | 33.6 | 214 | 64 | 414 | 9.2 | 46 |
| query-core | 21.4 | 186 | 42 | 276 | 8.2 | 42 |
| rxjs | 25.8 | 220 | 52 | 335 | 12.7 | 75 |
| ts-pattern | 18.1 | 190 | 31.0 | 265 | 4.8 | 38.7 |
| type-fest | 141 | 1,001 | 310 | 1,852 | 8.1 | 54 |
| typebox | 25.1 | 220 | 52 | 350 | 8.0 | 43 |
| zod | 77 | 580 | 171 | 1,058 | 25.6 | 120 |

In the geometric mean Go takes 7.6 times as long by default, 6.5 times with `--singleThreaded` and 5.6 times with `--noCheck`.

The nine projects below Effect are the ones [our profile](../scripts/profile) was recorded on, so our build is tuned to them. The benchmark project and Effect's source are not among them.

## One process

One process on one fast core, 20 rounds, with [the runner's checks](README.md#workload) that both read the same 395 files.

| Compiler | `--noCheck` | Check | Peak memory |
| --- | ---: | ---: | ---: |
| This port | 44 ms | 198 ms | 175 MiB |
| Microsoft Go | 217 ms | 1,502 ms | 432 MiB |

## Weak spots

- **Many compilers at once.** One run on the benchmark project takes about 105 ms. Two at a time take 164 ms, four take 236 ms and eight take 504 ms, since each starts four processes.
- **Types that many files share.** The checkers are processes and share almost nothing they find out about types, so each works out the ones it needs. On the benchmark project four of them use 2.3 times the CPU time of one.
- **Watch mode**, [below](#watch-mode).

## The output

Ours matches Go on all eleven projects, including the 4,721 lines of diagnostics for Effect's source. [The README](../README.md#how-it-is-tested) covers the corpus and the other tests.

## What makes it fast

- **Memory.** Every object is at a fixed address and a reference is four bytes. Facts about nodes, symbols and types are fields, not entries in maps.
- **Work done at build time.** The release holds TypeScript's own libraries already parsed and bound.
- **Several processes.** Large programs are parsed, checked and written by several processes. User files are divided the way Go divides them. The library files are shared out, up to two more processes start with those, and a checker that is done takes files from a busy one. Working out how a generic type varies with its parameters is slow, so the checkers share those results. On a CPU with two kinds of cores, the checkers stay on the fast ones and what helps them runs on the slow ones.
- **Doing less.** The checker remembers questions it gets asked again, and creates members of types when a comparison reaches them. The command doesn't look for the hints that only an editor shows.
- **Machine code.** The compiler inlines by a recorded profile. [A layout tool](../third_party/README.md#build-tools) then puts the code that runs side by side.

Nothing is kept between two runs.

## Watch mode

[One file, edited 500 times](README.md#memory-across-watch-edits), adds 165 MiB of anonymous memory to our session, which starts at 14 MiB. Ours frees memory only when it exits, so restart a session that runs for days.
