# <img src="logo.svg" width="48" height="48" align="middle" alt=""> ts-rattle

A TypeScript 7 compiler in [Rattle](https://github.com/anthropics/rattle), for x86-64 Linux. It has the command line, project builds, watch mode, the language server and the native API. It also has the diagnostics and editor features of [Effect's TypeScript extension](https://github.com/Effect-TS/tsgo).

It follows TypeScript **7.1.0-dev.20261008.1** and is tested against Microsoft's Go compiler at that commit. In [the full test corpus](#how-it-is-tested) all 15,205 comparable variants give the same diagnostics and files.

This is an experiment. The compiler is built with `--unproved`, so Rattle doesn't check its memory safety. Use it on code you trust.

## Try it

[Download the latest release](https://github.com/none23/ts-rattle/releases/latest). It needs x86-64 Linux and a CPU with AVX2. Watch mode, `--lsp` and `--api` also need Python 3.12+.

```sh
curl -fL https://github.com/none23/ts-rattle/releases/latest/download/ts-rattle-linux-x86_64.tar.gz | tar xz
./ts-rattle/ts-rattle -p path/to/tsconfig.json --noEmit
```

## Speed

Times for a type check with every core available, in ms. [The benchmark page](bench/RESULTS.md) has eleven projects, one thread, memory, and what makes it fast.

| Project | This port | Microsoft's Go compiler |
| --- | ---: | ---: |
| T3 Code contracts | 105 | 902 |
| Effect's own source | 411 | 1,957 |
| type-fest | 141 | 1,001 |
| zod | 77 | 580 |

Over all eleven, Go takes 7.6 times as long.

## Build from source

You need a CPU with AVX2, Python 3.12+ and a C compiler with static libc. You also need the Rattle compiler at the [pinned revision](UPSTREAM.json). If you have one, set `RATTLE` to the absolute path of `rattle/build/rattle` in its checkout. Otherwise `scripts/bootstrap` builds it. That takes hours, about 32 GiB of RAM, rustup, Git 2.49+, Bash, GNU utilities and network access.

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

`scripts/build` without `--release` makes a development build, and `--check` stops after checking the source. `THREADS` sets the number of compile jobs. The release build uses `-O3 --whole-program --no-fallback` and [a recorded profile](scripts/profile.txt). [A layout tool](third_party/README.md#build-tools) then puts the code that runs side by side. `LAYOUT=no` leaves that step out.

A release is two programs. `target/ts-rattle` runs batch commands, and starts `target/ts-rattle-server` for watch, `--lsp` and `--api`. Keep them together, along with [lib](lib) and [host](host). The host is Python. It provides OS services to sessions, while a batch command reads and writes files itself.

Memory is reclaimed at exit, so prefer short-lived commands. In a [one-file watch test](bench/RESULTS.md#watch-mode), 500 edits added 165 MiB.

`scripts/package` makes `target/ts-rattle-linux-x86_64.tar.gz` for other machines. Extract it and run `sha256sum -c SHA256SUMS` inside.

## How it works

- **Generated code.** Most of [src](src) is plain Rattle, translated from a [BAML](https://github.com/BoundaryML/baml) source that isn't published. Each generated file names the module it comes from. The files here build without it, but the next translation overwrites edits to them.
- **Handwritten code.** The [runtime](src/runtime.rt), its [helpers](src/runtime), the [entry point](src/main.rt) and [host.c](src/host.c), which maps the heap and calls the operating system.
- **Heap.** All objects are in one mapping at a fixed address. A handle is the object's address divided by eight, in 32 bits. Allocation moves a pointer. Objects that a function doesn't let out go on a second stack. Each identifier in the program has one name object, so most name lookups compare handles.
- **First heap.** A release appends a heap to each program with the [library files](lib) already parsed and bound, and tables such as the diagnostic messages. A process maps it privately.
- **Several processes.** Without `--singleThreaded`, four processes check a program with enough files. User files are divided the way Go divides them, so diagnostics come out the same. The library files are shared out. Up to two more processes start with those, as long as half of the processors stay free. A checker that is done takes files from one that isn't. Workers also emit.
- **Arithmetic.** Plain Rattle leaves overflow and bounds to the programmer. Generated integer operations check overflow, shifts mask the count, and list accesses check positions. [Floating-point operations](src/runtime/floats.rt) follow JavaScript.

The TypeScript 6 JavaScript API, WebAssembly, Windows and macOS are out of scope.

## How it is tested

Microsoft's compiler tests have 12,826 cases. Its Go harness rejects 29 that use obsolete settings, and the other 12,797 expand to 15,205 variants. The results against Microsoft's Go compiler:

| | Same | Different | Skipped upstream |
| --- | ---: | ---: | ---: |
| Diagnostics and emit | 15,205 | 0 | 0 |
| Emit with `--noCheck` | 15,203 | 2 | 0 |
| Inferred types and symbols | 14,215 | 0 | 990 |

The two differences are in how [Microsoft's harness](https://github.com/microsoft/TypeScript/blob/fed0bf24149fb1ed36039212648bafdafc1ea10e/tsc/internal/testutil/harnessutil/harnessutil.go#L666-L693) words a missing global type when nothing is checked. On the command line both compilers print the same.

Microsoft's 555 command line, build and watch scenarios pass, as do comparisons of the language server and the native API. Of 1,078 Effect projects, one gets an extra warning, on the re-export of an experimental type.

The tools for those comparisons live with the BAML source. The tests here need Go 1.27 and a clone of Microsoft's TypeScript. Run them after a release build.

```sh
git clone --revision=fed0bf24149fb1ed36039212648bafdafc1ea10e --depth 1 \
  https://github.com/microsoft/TypeScript .tools/typescript
python3 -B tests/prepare.py    # builds Microsoft's compiler as target/ts-go
python3 -B tests/services.py   # both transports of the native API, an editor session and a watch edit
python3 -B tests/cli.py        # options, written files, incremental builds and clean, compared with Go
python3 -B bench/prepare.py    # downloads the benchmark project
python3 -B tests/parallel.py   # one process, several, and several with one killed
```

`--go` and `--reference` of `tests/prepare.py` name a Go toolchain and a TypeScript clone in other places.

## License

[Apache 2.0](LICENSE). Copyright 2026 none23.

The compiler is derived from Microsoft's TypeScript, and parts come from other projects. [third_party](third_party/README.md) lists them with their licenses.
