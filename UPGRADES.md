# Upgrades

## 0.13.1 — Listener 5.0.3 and its matching contracts

- Pin Listener 5.0.3 with `listener-library` 0.13.1 (`8c88c22`), `signal-listener` 6.1.0 (`053c57c`), and
  `meta-signal-listener` 6.1.0 (`ec0c2ef`), the same contract revisions as Listener.
- The tests and runtime rig are unchanged. This repository has no local generator or generated Rust to rename.

## 0.13.0 — Listener 5.0.0: less behind the scenes

- `partial_capture` and `streaming_crash_recovery`: the file of an interrupted recording is left as it is by the next
  start, and heard. `calls_end_by_name` has one exit code of the paste in place of five.
- What the scenarios asked of `BeginCustom`, `Exhausted`, `PublicationCapacity`, the terms in a file service's
  prompt and an `Order` refused for a name is gone; `failure` and `refusals` ask it of `Begin`. `notify_program` also
  looks for the line of each notice that was not shown.
- The test of two calls to one memory at the same instant is gone with the memory's own lock: it has one owner.

## 0.12.0 — Listener 4.0.0: two programs in one place; the tests of the memory written anew

- Runtime rig: the Nexus and the Translator are started one by one in the scenario's `state` directory, and a
  scenario ends one of them alone. `translator_gone` and `nexus_gone` are new. `recovery_waits_for_translator`,
  `recovery_stopped_while_waiting`, `recovery_claims_wait_for_bind` and `unsubmitted` are gone with the pair
  launcher and the wait they tested. `slow_retranscription` takes 10 s and no longer 80.
- The Rust tests compile again. `tests/memory.rs` and `tests/contracts.rs` stand in for `tests/scenarios.rs`,
  each behaviour once; `tests/greetings.rs` is gone with the greeting, and the store of Listener 1.6.0 with its
  format. `tests/kernel_refusals.rs` keeps the refused write alone, and the check `publication-crash`, which
  needed strace, is gone: the Listener's own tests kill a creation before its publication.

## 0.11.0 — Listener 3.0.0: the programs are the Translator's

- Runtime rig: the four programs are written in `programs.datom`, compiled by `listener-compile`, and changed
  on the `tuning` socket. A notification is one call of the notify program, `rig/bin/notify`, so there is no
  session bus. `calls_end_by_name` is new: each way a call can end is answered and said by its name.
  `notify_program` stands in for `notify_typed`.
- The Rust oracles in `tests/` still do not compile; they follow the Listener's next version.

## 0.10.0 — Listener 2.0.0: one file, one session, one text

- Runtime rig: every scenario of a cut recording, a second raw file, a connection opened again and
  Gemini is gone, with `emission_probe` and `runtime/emissions/`. `realtime_session`,
  `realtime_failures` and `configure_while_recording` are new. A recovered job is looked for on the
  copy program, and a failed paste is not looked for there.
- **The Rust oracles in `tests/` do not compile against Listener 2.0.0 yet.** They are mended in
  the next version, with the contracts it brings.


## 0.9.0 — Listener 1.9.0 on the new Ethos

The pair greets with 413289054809589939 (public) and -424248907407963446
(meta); both predecessor greetings are refused. The scenarios follow the
new ordinary and meta heads, use the imported settings wrappers, and
retain the same Matrix format 6 and independent private audio guard.

## 0.8.0 — Listener 1.8.0: the words in a file of the Translator's, four emissions, Matrix format 6

- `Cargo.toml`: the Listener at 7f8a500, listener-library 029082f, signal-listener 0ddc91b,
  meta-signal-listener 12ba4ce. `listener-memory` has no `datom` feature any more.
- Rust: the Configuration has neither words nor a text budget. The tests of words, of slots, of the budget, of
  the form of a path and of the stores older than format 5 are gone, with their fixtures and the two writers;
  one test opens a store Listener 1.6.0 wrote and reads it back whole. `emission_probe` sends `Hear` with a
  running sound in place of `Listen`.
- `tests/greetings.rs`: LIBRARY_OWN -7946450610123692157, META_OWN 6102498376176586376, RELEASE_PUBLIC
  6642126839534260771, RELEASE_META 2099557519810760923; the previous release's are -7415158400981011105 and
  -2282774610039219633.
- Runtime rig: the Translator is started through a wrapper that gives it `words.datom`, a file of whole
  sentences that name what happened (`rig: fixture ServiceStatus 500`). `words_changed_while_running`,
  `words_say_what_happened` and `words_unreadable_refuse_start` stand in for the five scenarios of the wording
  kept as a setting. `runtime/memory-candidate.sh` is gone: a Cargo `--config` patch does the same.

## 0.6.0 — Listener 1.6.0 effective settings at Admit, Matrix format 5

The durable scenarios distinguish a job's captured settings from the current
configuration across Configure and Open, including removed/replaced backends,
requeue, source and capture settings, and the settings handed to delivery.
The private runtime rig gates capture before Began, changes the desktop during
hearing, and changes the sequence while a delivery is waiting. Each scenario
also judges the effects of the new configuration on a later job.

## 0.5.0 — Listener 1.5.0: Retranscribe by its own delivery, answering its outcome; NothingHeard; format 4

Tests Listener 1.5.0 (its contracts listener-library 0.6.0, signal-listener 1.2.0, meta-signal-listener
1.4.0). A retranscription is handed by the configured `RetranscriptionDelivery` (`Copied`: the
clipboard only, never pasted); `Retranscribe` waits until its job settles and answers
`Retranscribed.Transcribed.{ «text» Handing }` or `Retranscribed.Untranscribed.[ { backend Failure.… } ]`
in place of `Retranscribing.<job>`; a backend that answers with no words is a failed try,
`Failure.NothingHeard`, said with the new last phrase of the failure wording; the store is format 4,
`listener-state-v4`.
- Rust, `tests/support/mod.rs` and `tests/scenarios.rs`: `STATE_SCHEMA` is `listener-state-v4`. Every
  Configuration carries `retranscription_delivery: Copied` right after `delivery`, and each
  FailureWording (the test `wording()` and the 1.2.0 `wording_1_2()`) ends with `nothing_heard_words`
  (`No speech was heard in the audio.` in the 1.2.0 words, which is what an upgrade gives). The 1.1.0
  store fixture's expected record takes both. The two `Answering` fixtures implement `retranscribe`
  with `signal_listener::Retranscription`; the paired one answers `Transcribed` and then, from a second
  fixture, `Untranscribed` with a `NothingHeard` try (both survive the Signal archive). Two memory
  scenarios: `requeue_gives_a_delivered_job_the_retranscription_delivery` (a job first delivered by
  `Pasted` is requeued with `Copied`, is handed by it when heard again, survives a reopen, while a
  refused `InProgress` Requeue and a new Admit keep their own) and
  `set_retranscription_delivery_changes_what_requeue_gives` (the Set is answered `Applied`, changes the
  retranscription delivery alone, and decides the next Requeue, across a reopen). Two existing
  scenarios (`Last` of a retaken job, and a requeued job delivered behind a waiting one) now expect the
  requeued job handed by `Copied`. A datom test spells `Retranscribed.Transcribed.{ «text» Copied }`,
  `Retranscribed.Untranscribed.[ { fixture Failure.NothingHeard } ]`, `Failure.NothingHeard` (and as the
  `Failing.Failure.NothingHeard` of a Try) and `Configure.RetranscriptionDelivery.Copied`, and refuses
  the old `Retranscribing.job`, a handing left out or misspelt and a misspelt arm.
  `fixtures/wording-1.2.datom` is the 1.2.0 words, which have no nothing-heard phrase: its test writes
  the phrase into it before decoding it as the current Wording.
- `tests/greetings.rs`: the golden digests are recomputed from the new contracts by running the code.
  Changed: LIBRARY_OWN -2532288928724740944 (was -7913446312459295863), ORDINARY_OWN 625556714035674953
  (was -7658928631102603115), META_OWN 7662144981755581011 (was 7248284158455440528), RELEASE_PUBLIC
  -7415158400981011105 (was 6397264560490891719), RELEASE_META -2282774610039219633 (was
  3292737838925811623). Unchanged: PUBLIC_CALL_OWN, META_CALL_OWN. PREVIOUS_PUBLIC and PREVIOUS_META are
  now the 1.4.0 release digests (6397264560490891719 and 3292737838925811623).
- Runtime rig: the configuration datom carries `Copied` right after its delivery
  (`retranscription_delivery`) and the phrase `rig: NothingHeard` at the end of its failure wording
  (`FAILURE_ORDER`); the HTTP fixture has the action `{"do":"empty"}` (a whole reply whose text is
  empty). Every Retranscribe expectation is the new answer, and a retranscription now reaches the copy
  program, not the paste program (`failure`, `cancel_capture_failure`, `retention_text`). Three new
  scenarios: `retranscribe_copies_only`, `nothing_heard` and `slow_retranscription` (see
  runtime/README.md). In `slow_retranscription` the fixture backend answers a retranscription 80 s after
  it is asked, past the rig's admission deadline (the 70 s frame deadline given to `listener-pair`): the
  client still received `Retranscribed.Transcribed.{ «utterance 3» Copied }`, after 80 s, with no failed
  try and no exhaustion notice; the job ended Delivered by copy alone. Nothing in the Listener was
  changed for it.
- Evidence, all on Prometheus: `cargo test` 61 passed (3 ignored child-process and strace tests), with `--features datom` 69 passed; clippy `-D warnings` for both and `cargo fmt --check` clean. The whole rig against the gated Listener 1.5.0 package
  (`runtime/run.sh` with no scenario named): exit 0; `emission_sessions` and all 65 scenarios of the Python
  rig pass (405 checks, none failed; 376 for 0.4.0, the three new scenarios add 28 and the cancel
  scenario one).
- Pins: the evidence above was run with listener-memory, listener-emission and listener-wire taken by
  path from the Listener 1.5.0 worktree, and the three contracts at their landed revisions.
  `Cargo.toml` pins listener-library 0.6.0 at f9e0d521, signal-listener 1.2.0 at 3619efbe and
  meta-signal-listener 1.4.0 at 3a500e35; listener-wire, listener-memory and listener-emission are at
  Listener 1.5.0 (b1fecde9), and listener-memory takes `features = ["datom"]`
  (Listener 1.5.0's `listener-memory` has `default = ["datom"]`; this package keeps
  `default-features = false`).

## 0.4.0 — The Listener proposal 2.2.0: Begin and End, Admit and Seal, Levels

Tests the Listener of the proposal 2.2.0 (Listener 1.4.0; its contracts listener-library 0.5.0,
signal-listener 1.1.0, meta-signal-listener 1.3.0). Toggle is gone from the ordinary contract: `Begin`
and `BeginCustom.Options` begin a job when none records and otherwise answer `Begun.Unchanged`
(`CustomBegun.Unchanged`) and change nothing; `End` ends the recording job (`Ended.Ended.<id>`, the
job becomes Transcribing) or answers `Ended.Unchanged`; `Levels` answers a stream, `Level.Opened.<n>`
and then `Level.Changed.<n>` every level interval while a capture runs, a Level being the loudest
sample of the interval in thousandths of full scale (0 to 1000). The recording settings gain the
last field `LevelInterval` (the rig's is 50 ms), and the store is format 3, `listener-state-v3`.
- Rust, `tests/scenarios.rs` and `tests/support/mod.rs`: Memory's `Turn` and `Turning` are `Admit`
  and `Admitting` (`Fresh`, `Running`, `NoBackend`, `UnknownBackend`) and `Seal` and `Sealing`
  (`Running.<id>`, `Idle`). What a second `turn()` did, sealing the recording job, is now `Seal`;
  `stop` seals. New checks: an `Admit` while a job records, whatever its override, answers
  `Admitting::Running` and changes nothing; a `Seal` with nothing recording answers `Sealing::Idle`,
  before the first job and again after it is sealed. The two `Answering` fixtures implement `begin`,
  `begin_custom`, `end` and `levels` (the paired-capability fixture also serves the Levels stream
  from a third publisher: `Level.Opened.0`, then `Level.Changed.250`). The datom spellings are
  `Begun.Began.job`, `Begun.Unchanged`, `CustomBegun.Began.job`, `Ended.Ended.job`,
  `Ended.Unchanged`, the inputs `Begin`, `End`, `Levels` and `BeginCustom.{ None Some.[ fixture ] }`,
  `Toggle` and `ToggleCustom` refused, and the frames `Level.Opened.0`, `Level.Changed.250`,
  `Level.Changed.1000` and `Level.Lagged.731`; two new tests carry the Level frames through the Signal
  archive and the datom spelling. `RecordingSettings` in the support configuration and in the 1.1.0
  store's expected record has `level_interval: 50 ms`, which is what an upgraded store takes
  (`upgrade/level-1.4.datom`); the 1.1.0 store fixture opens, reads back whole, and is upgraded to the
  new format. The hand-built family in `tests/support/mod.rs` is `listener-state-v3` (the kernel
  refusals fixture finds its crash windows only with it).
- `tests/greetings.rs`: the golden digests are recomputed from the new contracts by running the code.
  Changed: LIBRARY_OWN -7913446312459295863 (was 2551238460395181660), ORDINARY_OWN
  -7658928631102603115 (was -515977483640725193), RELEASE_PUBLIC 6397264560490891719 (was
  -8825309290544124026), RELEASE_META 3292737838925811623 (was 7374499263739556963). Unchanged: META_OWN,
  PUBLIC_CALL_OWN, META_CALL_OWN. PREVIOUS_PUBLIC and PREVIOUS_META are now the 1.3.x release digests.
- Runtime rig: the configuration datom ends its recording settings with `50`; every press is `Begin`
  (first) or `End` (second), matched against `Begun.Began.`, `CustomBegun.Began.` and `Ended.Ended.`;
  the preflight that proves the private graph runs before `Begin` and `BeginCustom`. `rig.stream`
  opens any long-lived ordinary stream (`subscribe` uses it). Two new scenarios:
  `begin_while_recording_end_when_idle` (`End` idle answers `Ended.Unchanged`; `Begin` and
  `BeginCustom` while recording answer `Begun.Unchanged` and `CustomBegun.Unchanged`, start no job and
  leave the first recording going, whose kept audio holds both utterances; `End` ends that job, which
  is delivered once; a further `End` is `Ended.Unchanged`) and `levels_stream` (`Levels` during a
  recording with sound playing: `Level.Opened.<n>`, then `Level.Changed.<n>` lines, some above 0,
  none above 1000).
- Evidence, all on Prometheus: `cargo test` 59 passed (3 ignored child-process and strace tests), with
  `--features datom` 66 passed; clippy `-D warnings` for both and `cargo fmt --check` clean. The whole
  rig against the Listener binaries built from the worktree (1.4.0), `runtime/run.sh` with no scenario
  named: exit 0; `emission_sessions` and all 62 scenarios of the Python rig pass (376 checks, none
  failed; 358 before, and the two new scenarios add 18). Run against the first worktree build (numbered
  1.3.7) it passed the same way, 376 checks.
- Pins: the evidence above was run with the Listener crates and the three contracts taken by path from
  their uncommitted worktrees, the same source that landed. `Cargo.toml` pins the landed revisions:
  listener-wire, listener-memory and listener-emission at Listener 1.4.0 2a5dbb73, listener-library
  0.5.0 at 4d3697fa, signal-listener 1.1.0 at 28a96aca and meta-signal-listener 1.3.0 at 9a6c1fa3.

## 0.3.4 — Repin to Listener 1.3.6

No new scenario and no changed test: listener-wire, listener-memory and listener-emission are pinned
to Listener 1.3.6 (366a470; its contracts, greetings and stored format are unchanged from 1.3.5).
Listener 1.3.6 makes `Withdrawal::guarding` arm the watch and look for the live stream before any of
the Listen's work, so a Listen whose stream or directory is already absent makes no credential call
and no connection; and listener-paste judges the window id by its JSON spelling.
- `emission_sessions` against 1.3.6 (package vc9zc68v), 3 of 3 runs plus once inside the whole rig:
  exit 0; `missing_directory` is `FAILURE\tLiveAudioUnreadable` after 0.002 s with 0 new connections
  and the directory still absent (0.002 s in the whole rig's run); `missing_audio` is
  `FAILURE\tLiveAudioUnreadable`.
- Whole rig against 1.3.6 (`runtime/run.sh` with no scenario named): exit 0; all 60 scenarios of the
  Python rig pass (358 checks, none failed, no rerun needed). `cancel_while_opening` ended -0.0 s and
  `cancel_opening_long_chunk` 0.004 s after the Cancel reply.

## 0.3.3 — A Listen with its whole directory missing

One new case in `emission_sessions` (`runtime/emissions/direct.py`), `missing_directory`; the
runtime scenarios are unchanged. It answers the audit u00z finding of Listener 1.3.4: a Listen whose
live stream and live directory are both absent could not arm the inotify watch, opened one provider
connection and answered `StreamStalled` after the stall, where 1.3.3 answered `LiveAudioUnreadable`
at once with no connection. The probe sends such a Listen (the directory a fresh path under the
probe's own private root, never created; the `probe` method takes an optional `directory`) and judges
three things: the answer is `FAILURE\tLiveAudioUnreadable` with exit 3, as `missing_audio`; it came
within 1.0 s; the realtime fixture's log has no new `connected` row for it (the source `drop_caller`
already uses). It records `answered_seconds` and `new_connections` in `emission_sessions.json`, and
the case is part of the final verdict. `missing_audio` is as it was. Pinned to Listener 1.3.5
(56030d2: listener-wire, listener-memory, listener-emission; the contracts are unchanged).
- On Listener 1.3.4 (54b42e4) `missing_directory` fails, 2 of 2 runs: `FAILURE\tStreamStalled` after 1.004 s
  (the Listen's stall is one second) with one new provider connection; `emission_sessions` exits 1.
- On Listener 1.3.5 it passes, 3 of 3 runs: `FAILURE\tLiveAudioUnreadable` after 0.002 s with no new
  connection, and `emission_sessions` exits 0 (0.001 s in the whole rig's run).
- Rig run against 1.3.5: all 60 scenarios of the Python rig pass (358 checks), and `emission_sessions` passes.

## 0.3.2 — Cancel while opening, with a long chunk

One new runtime scenario, `cancel_opening_long_chunk`: the control for Listener 1.3.4's withdrawal
watch. It is `cancel_while_opening` with the live backend's streaming chunk at 10 000 ms
(`Configuration` accepts it; the rig's `config_datom` takes `live_chunk`, default 100) and the
provider's hold at 15 s, so that a withdrawal seen only once a chunk could not pass. It makes the same
seven checks, among them: the fixture sees the connection end within 1.5 s of the Cancel reply, with
the measured time in the detail. The scenario function is the one of `cancel_while_opening`, with the
chunk and the hold as parameters. Pinned to Listener 1.3.4 (54b42e4: listener-wire, listener-memory,
listener-emission; the contracts are unchanged).
- On Listener 1.3.3, which looked for the stream once a chunk, the connection ended 9.582 s and
  9.587 s after the Cancel reply (2 of 2 runs failed that check; 10.0 s after the session update);
  `cancel_while_opening` (100 ms chunk) passed there at 0.092 s.
- On Listener 1.3.4, which watches the stream's directory with inotify, it ended at the Cancel reply
  (-0.0, -0.0 and 0.004 s: 3 of 3 runs passed, 7 of 7 checks).
- Rig run against 1.3.4: all 60 scenarios of the Python rig pass (358 checks), and `emission_sessions` passes.

## 0.3.1 — Cancel while the provider is still opening

One new runtime scenario, `cancel_while_opening` (fails on Listener 1.3.2, passes on 1.3.3), and the
emission probe changed to create the live pcm before each Listen (below). Pinned to Listener 1.3.3. The
realtime fixture receives the session update and holds `session.updated` back for six seconds
(`ws_fixture.py`: the plan option `session_updated_hold`, default 0, the old immediate
acknowledgement, so no other scenario changes). Cancel arrives in that hold; the fixture itself
observes, not Listener's word: the connection ends within 1.5 s of the Cancel reply, no audio
append at any time, no second connection during the hold plus a second, and the next Toggle begins.
On 1.3.2 the connection stayed open for the whole observation (about 6.5 s after the Cancel reply,
3 of 3 runs failed that check); on 1.3.3 it ends 0.06 to 0.10 s after the Cancel reply (3 of 3 runs
pass, and the whole rig's run too).

The Cargo pins of the listener crates (listener-wire, listener-memory, listener-emission) are at
365bd81 (Listener 1.3.3); the contracts stay at the revs 1.3.3 pins. Rig run against 1.3.3: all 59
scenarios of the Python rig pass (351 checks).

`emission_sessions` first failed on 1.3.3 (3 of 3 runs), and the finding is resolved by a change to
the probe (`runtime/emissions/direct.py`), not by a Listener change. The probe started a Listen and
only then wrote the live pcm file; 1.3.2 waited for the file, and 1.3.3 answers
`LiveAudioUnreadable` at once. That is intended: Listener's Nexus makes a job's live pcm before it
sends the Listen and erases it only when the job is heard or cancelled, so for 1.3.3 a Listen whose
pcm is missing has been withdrawn. A direct emission client has to do what the Nexus does, so every
probe case now creates its live pcm before it starts the Listen (`Direct.listen`), except the case
that tests a missing file (`missing_audio`), which starts with `Direct.probe` and keeps its
expectation `LiveAudioUnreadable`. The reopen, stall and deadline cases still reopen, stall and hit
the deadline. The probe passes on both 1.3.2 and 1.3.3.

## 0.3.0 — Listener 1.3.2: the words as data, the lines merged

The j820 line (0.2.1, 0.2.2) merged with the m83j line (0.2.3), and the tests brought to Listener
1.3.x, which keeps the words of its notifications in its Configuration as a `Wording` and stores a
typed `Failure`. The Listener crates are pinned at Listener 1.3.2 (5bc9b8c); the contracts at the revs it
pins (listener-library 6abf835, signal-listener 1796f19, meta-signal-listener 1664c8b), and
`tests/greetings.rs` holds the digests of those contracts.

- The merge keeps m83j's `tests/greetings.rs` and j820's fixture writer (`fixtures/writer-1.1.0`,
  the only writer of a historical version here besides `fixtures/writer`).
- Rust tests: the test configuration carries a full `Wording` (`tests/support`), the store schema
  label is `listener-state-v2`, a prose failure is `Failure::Described`, and the upgraded 1.1.0 store
  holds the words Listener 1.2.0 showed. New: a Wording set whole is stored whole and survives a
  reopen; a phrase with a slot its context cannot fill is refused on Create and on Set; the 1.2.0
  words as a datom (`fixtures/wording-1.2.datom`) equal the words written out in the tests.
  `emission_probe` prints a failure as its arm.
- The rig has words of its own (`rig.RIG_WORDING`): every phrase begins `rig:` and names itself.
  `config_datom` ends with a Wording, and every notification match uses those words.
- New runtime scenarios: `audio_source_lost`, `recovery_stopped_while_waiting`,
  `recovery_claims_wait_for_bind` (fails on 1.3.1: recovery claimed a waiting job before the Translator
  was bound, so a pair stopped in that wait lost it as Kept; passes on 1.3.2),
  `wording_set_round_trip`, `wording_applies_to_next_notification`,
  `wording_renders_typed_failures`, `wording_refuses_unfillable_slots`,
  `create_refuses_unfillable_wording`.
- Changed: `desktop_deadline` (the gated paste program forks a grandchild; the deadline must end the
  whole process group), `cancel_disconnects_live` (no audio event reaches the realtime service
  after the Cancel reply), `recovery_waits_for_translator` (the check that searched Jobs and History
  for tries, which they do not show, is dropped; every client call's exit status is judged; the
  re-hear is shown to reach the service only after the delayed Translator is up).

To upgrade: run against Listener 1.3.x binaries together with its contracts; repin `Cargo.toml` and
recompute the digests in `tests/greetings.rs` first.

## 0.2.3 — the greeting cohort (m83j)

`tests/greetings.rs` independently checks the composed greetings of Listener's ordinary and meta
Nexus sockets: each includes its shared caller and payload contract namespaces, accepts the matching
greeting and refuses the 1.2.0 source-only greeting with its current digest. The daemon libraries and
both contracts are pinned from the one greeting cohort (listener 9ac31b4, listener-library 6dfdf19,
signal-listener 9cdbfaa, meta-signal-listener a3781fb, Nexus 7708f8f, Signal f8483cd, Datom Codec
f95ddde).

## 0.2.2 — the recovery waits for the Translator (j820)

The runtime scenario `recovery_waits_for_translator` proves Listener 1.2.3: a Nexus restarted with a
job still in hearing sends no recovery emission before the Translator has bound. The pair is started
with the Translator late (a wrapper sleeps, then execs it); the recovered job must be transcribed and
delivered exactly once, with no "translator could not be reached" notification. Against 1.2.2 it fails:
the job ends Failed and nothing is delivered. Pinned Listener 1.2.3 (2f9c8c1).

## 0.2.1 — the Listener 1.1.0 writer lives here (j820)

The Listener 1.1.0 store fixture's writer, `fixtures/writer-1.1.0`, is kept in this repository alone,
with the scenarios that read the fixture; Listener 1.2.2 no longer holds it. Pinned Listener 1.2.2
(da7298c).

## 0.2.0 and earlier

0.2.0 tests Listener on the train: the store is the Matrix engine's file `listener.matrix`, the
emission lane is `nexus_serving::EmissionLane`, and `Set::Budget` takes `listener_library::TextBudget`
(3wih). 0.1.1 added synthetic capture gates (lexs).
