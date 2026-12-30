# listener-tests

Independent tests of the Listener: what its memory keeps and answers (`tests/memory.rs`), a store whose write
the kernel refuses (`tests/kernel_refusals.rs`), its two contracts as they are spelled and as they cross a socket
(`tests/contracts.rs`), and runtime scenarios that run the built Listener binaries end to end (`runtime/`).

The Rust tests of version 0.14.0 test Listener 5.0.4; its runtime scenarios, Listener 5.2 and 5.3. The Listener's memory and its matching three contracts
(`listener-library` 0.13.1, `signal-listener` and `meta-signal-listener` 6.1.0) are pinned in [Cargo.toml](Cargo.toml).
This repository has no local generator. [UPGRADES.md](UPGRADES.md) lists every version.

## Tests of the memory and the contracts

```sh
cargo test --features datom          # against the pinned listener-memory (Cargo.toml)
cargo test                           # the same without the spellings
cargo clippy --all-targets --features datom -- -D warnings
cargo fmt --check
```

To test an unlanded Listener, build through a Cargo `--config` patch that points the Listener,
listener-library, signal-listener and meta-signal-listener git sources at local checkouts.

## Runtime scenarios

```sh
PRIVATE_CAPTURE_CHECK=<private_capture> \
  LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh [NAME...]
```

See `runtime/README.md` for the tools, the isolation, and what each scenario proves.
