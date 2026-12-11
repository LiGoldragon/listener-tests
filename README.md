# listener-tests

Independent Listener tests: Memory oracles (`tests/scenarios.rs`; the tests that run the store
in a child process under a file-size limit or a strace fault are `tests/kernel_refusals.rs`, a
binary of its own so that no store test reopens a store beside a spawning thread) and runtime
scenarios that run the built Listener binaries end to end (`runtime/`).

Version 0.2.2 adds the runtime scenario `recovery_waits_for_translator`, which proves Listener
1.2.3: a Nexus restarted with a job still in hearing sends no recovery emission before the
Translator has bound. The pair is started with the Translator late (a wrapper sleeps, then execs it);
the recovered job must be transcribed and delivered exactly once, with no "translator could not be
reached" notification. Against 1.2.2 it fails: the job ends Failed and nothing is delivered. The crate pins Listener 1.2.3
(2f9c8c1).

Version 0.2.1 keeps the Listener 1.1.0 store fixture and its writer (`fixtures/writer-1.1.0`)
here alone, with the scenarios that read them; Listener 1.2.2 no longer holds them.

Version 0.2.0 tests Listener on the train: the store is the Matrix engine's file
`listener.matrix` (opened and created through `listener_memory`), the emission lane is
`nexus_serving::EmissionLane`, and `Set::Budget` takes `listener_library::TextBudget`.

## Store fixtures

The store scenarios that need a file an earlier Listener wrote use committed bytes, listed in
`fixtures/README.md` with how each was made. No old Listener is a dependency of this package:
the old crates carry `links = "signal"` and cannot share a lock with the train.

- A store written by Listener 1.1.0 (`fixtures/listener-1.1.0/listener.memory`) is opened,
  read back whole, left byte for byte as it was, and read from the engine's own record on the
  second open. Two first opens at once leave one winner and one StoreHeld refusal, and a refused
  upgrade (a schema-2 file without the row) is retried from a corrected file.
- A schema-1 store (Listener 1.0.x), a store of a later schema and a malformed row are refused
  and left byte for byte unchanged. A 1.0.x store passes through Listener 1.1.0 first.

## Memory oracles

```sh
cargo test --features datom --no-fail-fast        # against the pinned listener-memory (Cargo.toml)
cargo test                                         # the same without the datom spellings
cargo clippy --all-targets --features datom -- -D warnings
cargo fmt --check
# the publication crash sweep, which needs strace (the flake's publication-crash check)
cargo test --features datom --test kernel_refusals -- --ignored --exact --nocapture \
  a_crash_after_the_record_commits_and_before_publication_leaves_the_final_path_absent_or_complete
runtime/memory-candidate.sh <candidate listener source tree>   # against a candidate listener-memory
```

The candidate form copies the repository and the candidate tree, patches the copy to take
`listener-memory` from the candidate, and runs the same suite. The oracles for `Recover` assert
that an outstanding delivery claim is settled as Kept on every open and is never offered again;
an explicit `Recall` or `RecallJob` answers with the settled text and starts no handoff of its
own.

`listener-memory` and `listener-emission` are pinned at one Listener rev in `Cargo.toml`, and the
contracts at the revs that Listener rev pins. To test an unlanded Listener, build through a Cargo
`--config` patch that points the Listener, listener-library, signal-listener and
meta-signal-listener git sources at local checkouts.

## Runtime scenarios

```sh
PRIVATE_CAPTURE_CHECK=<private_capture> EMISSION_PROBE=<emission_probe> \
  LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh [NAME...]
```

`emission_probe` sends one `Listen` emission to the translator's public socket,
`<runtime>/listener-translator.sock` (`EMISSION_SOCKET`), with the timeout in seconds
(`EMISSION_TIMEOUT_SECONDS`) and the frame capacity in bytes (`EMISSION_FRAME_CAPACITY`) from
its environment, beside the variables it already read.

See `runtime/README.md` for the tools, the isolation, and what each scenario proves.
