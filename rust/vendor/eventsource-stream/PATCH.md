# Temporary EventSource parser fix

Rig 0.31.0 depends on [eventsource-stream 0.2.3](https://crates.io/crates/eventsource-stream/0.2.3). [RUSTSEC-2026-0733](https://rustsec.org/advisories/RUSTSEC-2026-0733.html) reports a panic on a leading UTF-8 byte order mark and lists no patched release. The Cargo workspace uses this local copy for the affected dependency.

The source is Julian Popescu’s [0.2.3 release](https://github.com/jpopesculian/eventsource-stream/tree/3d46f1c758f9ee4681e9da0427556d24c53f9c01). The original registry archive has SHA-256 digest `74fef4569247a5f429d9156b9d0a2599914385dd189c539334c625d8099d90ab`, verified against the original workspace lockfile. All six source files and the README came from that archive. The original license is MIT OR Apache-2.0. This distribution includes the Apache 2.0 license.

The only source change is in `src/event_stream.rs`. It skips the full byte length of the UTF-8 marker, following [upstream PR 10](https://github.com/jpopesculian/eventsource-stream/pull/10). The manifest is based on Cargo.toml.orig with development dependencies limited to the library tests. Examples, standalone integration tests, CI configuration and the original nested lockfile are omitted.

The workspace test `crates/openjarvis-engine/tests/eventsource.rs` checks streams with and without the marker at every possible byte split. Run it with `cargo test --locked -p openjarvis-engine --test eventsource` from the Rust workspace. The local crate’s own tests require a separate run.

Keep reviewing upstream advisories while this source is vendored. Once Rig accepts a fixed release or stops using this parser, remove the workspace patch, the local copy and the extra engine test dependency as appropriate. Refresh Cargo.lock and rerun the regression, workspace tests and advisory checks.
