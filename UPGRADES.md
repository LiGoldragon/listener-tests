# Upgrades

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
