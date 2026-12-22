# ts-rattle

An independent TypeScript 7 port from [ts-baml](https://github.com/none23/ts-baml/tree/ee21f18d6ba65140c28d6db0c9d1dec782c93a68) to [Rattle](https://github.com/anthropics/rattle/tree/3237c1496bb7566637d2bacf51c67d8c984d4e56).

The experiment asks which parts of the refactored BAML compiler transfer well to a systems language and what we have to change to make them fast. The compatibility target is TypeScript 7.1.0-dev.20261008.1. The TypeScript, ts-rust and Effect source credits are in [UPSTREAM.json](UPSTREAM.json) and [third_party](third_party). The standard library declaration files in [lib](lib) come from that TypeScript revision.

The Rust-derived [ts-rattle](https://github.com/pingdotgg/ts-rattle) is an independent comparison. Its compiler source is excluded from this port.
