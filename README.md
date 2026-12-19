# listener-tests

Independent Listener tests: Memory oracles (`tests/scenarios.rs`; the tests that run the store
in a child process under a file-size limit or a strace fault are `tests/kernel_refusals.rs`, a
binary of its own so that no store test reopens a store beside a spawning thread) and runtime
scenarios that run the built Listener binaries end to end (`runtime/`).

Version 0.7.0 tests Listener 1.7.0 (ad9aad6) on Signal 18.0.0: the socket and payload greetings are `Greeting::GREETING`, assembled in `tests/greetings.rs` from the per-type `Contracted::CONTRACT_DIGEST`; UPGRADES.md has the pins and the new greetings. Version 0.5.0 tests Listener 1.5.0: a retranscription is handed by its own delivery (`RetranscriptionDelivery`, `Copied` in the rig: the clipboard only, never pasted), `Retranscribe` answers when its job settles (`Retranscribed.Transcribed.{ «text» Copied }` or `Retranscribed.Untranscribed.[ … ]`, in place of `Retranscribing.<job>`), a backend that answers with no words is a failed try (`Failure.NothingHeard`, with its own phrase in the failure wording), and the store is format 4 (`listener-state-v4`). Three runtime scenarios are new: `retranscribe_copies_only`, `nothing_heard` and `slow_retranscription`. Version 0.4.0 tests the Listener proposal 2.2.0: `Begin` and `End` in place of `Toggle`, Memory's `Admit` and `Seal` in place of `Turn`, the `Levels` stream, the `LevelInterval` of the recording settings and store format 3. Its runtime scenarios press `Begin` then `End`, and two are new: `begin_while_recording_end_when_idle` and `levels_stream`. Version 0.3.4 repins to Listener 1.3.6 (366a470), which arms the withdrawal watch and looks for the live stream before any of a Listen's work, and runs the whole rig against it; it adds no scenario. Version 0.3.3 tested Listener 1.3.5: it added the direct-emission case `missing_directory` (in `emission_sessions`): a Listen whose live stream and whole directory are absent must be answered `LiveAudioUnreadable` within a second with no provider connection (Listener 1.3.4 answered `StreamStalled` after the stall, with one connection open). Version 0.3.2 tested Listener 1.3.4: it added `cancel_opening_long_chunk`, the control of `cancel_while_opening` (0.3.1) with a 10-second streaming chunk. Version 0.3.0 and 0.3.1 tested Listener 1.3.3, the j820 line (the words as data, Matrix format 2) merged with
the m83j line (the greeting cohort). Its configuration and the rig's carry a full `Wording` as their
last field, and the rig has words of its own: every phrase begins `rig:` and names itself, so a
notification is matched to the one phrase that made it. New scenarios cover the words (a Set round
trip, words changed while running, a typed failure rendered with its configured phrase, a phrase with
a slot its context cannot fill refused as InvalidValue on Set and on Create), the loss of the audio
server mid-capture (the job leaves Recording on its own, is heard and delivered once, and the next
Begin begins a new job), and a pair stopped while it waits for a delayed Translator (the waiting job
is delivered on the next start, not skipped as Kept). `desktop_deadline` now has the gated program
fork a grandchild and asserts the deadline ends the whole process group; `cancel_disconnects_live`
asserts no audio reaches the realtime service after the Cancel reply; the recovery scenario judges the
recovered job's one paste and every client call's exit status, no longer a search of Jobs and History
for tries they do not show. UPGRADES.md lists every version. The Listener crates are pinned at Listener 1.3.6
(366a470), the three contracts at the revs it pins (listener-library 6abf835, signal-listener 1796f19,
meta-signal-listener 1664c8b); `tests/greetings.rs` holds the golden digests of those contracts.

Version 0.2.3 independently checks the composed greetings of Listener's
ordinary and meta Nexus sockets: each includes its shared caller and payload
contract namespaces, accepts the matching greeting and refuses the 1.2.0
source-only greeting with its current digest. It pins the daemon libraries and
both contracts from the one greeting cohort.

Version 0.2.2 adds the runtime scenario `recovery_waits_for_translator`, which proves Listener
1.2.3: a Nexus restarted with a job still in hearing sends no recovery emission before the
Translator has bound. The pair is started with the Translator late (a wrapper sleeps, then execs it);
the recovered job must be transcribed and delivered exactly once, with no "translator could not be
reached" notification. Against 1.2.2 it fails: the job ends Failed and nothing is delivered.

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
- Since 0.3.0 the 1.1.0 store reads back as the current record: its prose failures as
  `Failure::Described`, and the words Listener 1.2.0 showed as its Wording. Those words are written
  out in `tests/support/mod.rs` (`wording_1_2`) and kept as a datom in `fixtures/wording-1.2.datom`,
  the file Listener's upgrade decodes; one test reads the datom and compares it with the Rust words.
- A Wording is set whole, stored whole and refused, on Create and on Set, when a phrase holds a slot
  its context cannot fill (`a_wording_set_is_stored_whole_and_survives_a_reopen`,
  `a_wording_with_a_slot_its_phrase_cannot_fill_is_refused_on_create_and_on_set`).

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
