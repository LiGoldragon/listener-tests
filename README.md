# listener-tests

Independent tests of the Listener: Memory oracles (`tests/scenarios.rs`; the tests that run the store
in a child process under a file-size limit or a strace fault are `tests/kernel_refusals.rs`, a
binary of its own so that no store test reopens a store beside a spawning thread), the greetings of its
sockets (`tests/greetings.rs`), and runtime scenarios that run the built Listener binaries end to end
(`runtime/`).

Version 0.8.0 tests Listener 1.8.0. The Listener's crates and its three contracts are pinned in
`Cargo.toml`, the contracts at the revs that Listener pins. UPGRADES.md lists every version.

## Store fixture

`fixtures/listener-1.6.0/listener.matrix` is a store of format 5, written by Listener 1.6.0. A test opens
it with the current memory and reads it back whole, twice. `fixtures/README.md` says how it was made.

## Memory oracles

```sh
cargo test --features datom --no-fail-fast        # against the pinned listener-memory (Cargo.toml)
cargo test                                         # the same without the datom spellings
cargo clippy --all-targets --features datom -- -D warnings
cargo fmt --check
# the publication crash sweep, which needs strace (the flake's publication-crash check)
cargo test --features datom --test kernel_refusals -- --ignored --exact --nocapture \
  a_crash_after_the_record_commits_and_before_publication_leaves_the_final_path_absent_or_complete
```

The oracles for `Recover` assert that an outstanding delivery claim is settled as Kept on every open and
is never offered again; an explicit `Recall` or `RecallJob` answers with the settled text and starts no
handoff of its own.

To test an unlanded Listener, build through a Cargo `--config` patch that points the Listener,
listener-library, signal-listener and meta-signal-listener git sources at local checkouts.

## Runtime scenarios

```sh
PRIVATE_CAPTURE_CHECK=<private_capture> EMISSION_PROBE=<emission_probe> \
  LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh [NAME...]
```

`emission_probe` sends one `Hear` emission, of a running recording, to the translator's public socket,
`<runtime>/listener-translator.sock` (`EMISSION_SOCKET`), with the timeout in seconds
(`EMISSION_TIMEOUT_SECONDS`) and the frame capacity in bytes (`EMISSION_FRAME_CAPACITY`) from
its environment, beside the variables of the hearing itself.

See `runtime/README.md` for the tools, the isolation, and what each scenario proves.
