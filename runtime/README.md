# Listener runtime scenarios

Scenarios that run the built Listener binaries end to end, each in a private stack: a private
session bus, a private PipeWire graph with one synthetic monitor, loopback transcription fixtures, a notification
fixture, and a desktop sink that records what the paste and copy programs receive. The live
Listener, the live Nexus, the real bus and the host audio graph are never addressed.

## One command

```sh
PRIVATE_CAPTURE_CHECK=<path> EMISSION_PROBE=<path> LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh  # every scenario
PRIVATE_CAPTURE_CHECK=<path> LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh NAME...    # named scenarios
```

- `LISTENER_BIN_DIR` holds `listener`, `listener-meta`, `listener-pair`, `listener-nexus`,
  `listener-nexus-engine` and `listener-translator`, built from the candidate source (the packaged
  `bin/` of the candidate build works). `listener-nexus` execs `listener-nexus-engine` from its own
  directory, so the two stay together.
- `PULSE_BIN_DIR` holds `paplay`, `parecord` and `pactl`.
- `audio_source_lost` kills and restarts the private graph's `pipewire`, `wireplumber` and
  `pipewire-pulse`; they are the rig's own, never the host's.
- Also on `PATH`: `python3` (standard library only), `dbus-daemon`, `opusinfo` (opus-tools), and
  `ffmpeg` or `opusdec` for the independent oracle, plus `pipewire`, `pipewire-pulse`, `pw-cli`, `pw-dump`
  and `wireplumber` for the isolated graph.
- `run.sh` exits 0 only when every judged check of every named scenario passes. It prints the
  work directory and `results.jsonl`, one JSON line per scenario with each check's name, result and
  detail.
- Optional: `LISTENER_RIG_ROOT` (the work directory: logs, receipts, fixture logs; default a fresh
  directory under `TMPDIR`), `LISTENER_RIG_SOCK_ROOT` (where the short socket directory is made;
  default `XDG_RUNTIME_DIR`), `PYTHON`.

## The rig's words

Listener 1.3.x keeps the words of its notifications in its Configuration, as a `Wording`: phrases of
parts, each fixed words (`Said.«…»`) or a slot the Nexus fills (`JobSlot`, `BackendSlot`,
`FailureSlot`, `DetailSlot`, `StatusSlot`). The rig's `config_datom` ends with one, `RIG_WORDING` in
`rig/rig.py` (`make_wording`, `reworded`, `wording_datom`, `phrase_said`). Each phrase begins `rig:` and, apart from
its slots, names itself: a recording-interrupted notice is `rig: Interrupted` with the body
`rig: job <id> interrupted: rig: MicrophoneLost`, a refused address is `rig: AddressRefused`, a
service status `rig: ServiceStatus 500`. A notification found in the fixture's log is therefore matched
to the phrase that made it; scenarios that change the words use the prefix `rig2:`.

## How the stack is launched

The Nexus and the Translator are started together by the pair launcher, never one by one:

```sh
listener-pair '{ rig <runtime> <state> }' <nexus-executable> <translator-executable> \
  70000 8388608 25 1048576 64     # frame deadline ms, frame capacity bytes, retry delay ms, text node limit, text depth limit
```

The five integers are the rig's own test data, named once in `rig/rig.py`. The launcher prepares
the place, starts both executables with a piped standard input, writes each its bootstrap, and
waits; when either ends it stops the other and ends, and SIGTERM or SIGINT stops both. It passes
the Nexus executable no argument, so the rig writes it as a one-line wrapper in the scenario's
private `pair/` directory, `exec env -i <the Nexus's environment> <bin>/listener-nexus '<Startup>'`,
the Startup being `Create.{ <capacity> <configuration> }` or `Open.<capacity>`. The wrapper
carries the Nexus's own environment (and, for the recording-edge scenarios, the `LD_PRELOAD`
interposer), so neither reaches the launcher or the Translator. The translator executable is
`<bin>/listener-translator`.

A running pair has four sockets in `<runtime>`: `listener.sock` and `listener-meta.sock` (the
Nexus's), `listener-translator.sock` and `listener-meta-translator.sock` (the Translator's two text
lanes). There is no separate emission socket: emissions go to `listener-translator.sock`. The clients
find the place through `$XDG_CONFIG_HOME/nexus/listener.datom`, `{ rig }`.

Because one side's death ends the other, a scenario that killed one side kills it, waits for the
launcher to end and starts the pair again with `Open`. The sockets the ended pair left are not
removed: the new pair must replace them itself, and the rig waits for all four to be bound anew.
The Nexus is found as the launcher's child named `listener-nexus*`, the Translator as its child
named `listener-transl*`; a signal goes to nothing else.

Each scenario runs in its own process and is torn down before the next starts. The kernel assigns
fresh loopback ports, so stale fixtures cannot satisfy another scenario's readiness probe.

## What is real, and what is a stand-in

| Part | Grade | Note |
| --- | --- | --- |
| The pair launcher, Nexus, Translator, `listener`, `listener-meta`, the Memory state machine, delivery claims, recovery | exercised | Built binaries, real processes, real sockets |
| Capture and Opus encoding, the kept file | exercised for encoding | The source is the only monitor in a private PipeWire graph, not a microphone |
| OpenAI and Gemini HTTP | client exercised | The service is a protocol-shaped loopback fixture |
| The transcription result | stand-in | The fixture decodes the uploaded Opus with an independent oracle and answers with the utterance ids |
| The credential | stand-in | A program prints a fixed fixture key. It is not a credential |
| Paste and copy | spawning and standard input exercised | The desktop is a sink that writes receipts; a gate holds it blocked on demand |
| Notification | the D-Bus call exercised | The service is a fixture that accepts, refuses or answers with a wrong type |
| Process death | exercised | `SIGKILL` of one side of the pair, not power loss; the launcher then stops the other side with SIGTERM |

The judges are not only the Listener's own output: the kept file (`opusinfo` and the oracle), the
uploaded bytes (sha256), the fixture request and notify logs, the desk receipts, the Jobs view,
and the subscriber's frames. The rig never reads the store file.

## Scenarios

| Scenario | Proves |
| --- | --- |
| `private_source_guard`, `guard_refuses_default`, `guard_refuses_external_server` | The private graph and exact source/server are proven before recording; unsafe configurations fail closed without a capture |
| `missing_source_refused` | A named source absent from the private graph is refused without falling through to hardware |
| `live_capture_artifacts` | Synthetic source samples reach the live file unchanged, the end mark follows the last write, and kept Opus remains valid |
| `realtime_out_of_order` | Real websocket commits may complete out of order but are joined in stream order; session configuration is exact |
| `realtime_minimum_padding` | The configured provider minimum survives configuration, Matrix and the ordinary walk; the byte-level padding oracle is `emission_sessions` |
| `realtime_reopen` | A dropped pending span is replayed byte-identically once after reconnect; a later distinct span remains distinct |
| `realtime_interrupted_partial` | A provider closes after completing one span while recording continues; the completed prefix stays and the next backend follows only the remaining growing sound |
| `realtime_partial_after_raw_failure` | After one live span completes, raw ENOSPC stalls that stream; completed text stays and the file backend receives only the suffix from kept Opus |
| `realtime_partial_fallback` | Only a failed accepted span is retried; completed text and audio remain intact |
| `realtime_partial_streaming_fallback` | A live fallback gets source samples, not the first adapter's padding |
| `realtime_anonymous_short_fallback` | The provider's anonymous short-buffer refusal rejects only one commit |
| `live_backend_fallback` | Live A fails mid-recording and live B catches up byte-identically from the stream's beginning before stop |
| `live_stall_fallback` | A withheld live completion reaches its deadline and the completed-file backend succeeds without partial live text |
| `nonblocking_next_recording` | A third press begins the next recording while the previous job is still hearing |
| `cancel_disconnects_live`, `streaming_crash_recovery` | Cancel erases live artifacts, disconnects, and no audio event reaches the realtime service after the Cancel reply; Open recovers a crashed streaming recording from kept audio |
| `cancel_while_opening` | Cancel while the provider has received the session update but held back `session.updated` (six seconds): the fixture sees the connection end within 1.5 s of the Cancel reply, no audio append, no reconnect, and the next Begin begins |
| `cancel_opening_long_chunk` | `cancel_while_opening` with the live backend's streaming chunk at 10 000 ms and the provider's hold at 15 s: the fixture sees the connection end within 1.5 s of the Cancel reply (the measured time is in the detail), no audio append, no reconnect, and the next Begin begins; a withdrawal seen once a chunk fails it (Listener 1.3.3: 9.6 s) |
| `page_sync_writer`, `gated_finish`, `full_live_stream` | A normal-page or final sync does not block capture or the next job; raw and kept Opus stay whole, and injected live ENOSPC does not interrupt Opus or file fallback |
| `happy_openai` | Begin and End, kept decodable Ogg Opus, one transcription request with the expected shape, persisted text, focused delivery once |
| `happy_gemini` | Gemini request shape, key header, inline audio byte-identical to the kept file |
| `ordering_asrecorded` | A second recording begins during the first transcription; AsRecorded delivers in recording order |
| `ordering_asready` | Both recordings are delivered; readiness order is observed, not asserted |
| `configure_recording_snapshot` | Hold an admitted job at its first Opus header sync, configure before Began, and verify provider fields and secret-program selection for the old and next job |
| `configure_admitted_snapshot` | Configure while the first job is transcribing. The old paste-to-copy still finishes using the old programs, deadline and wording; the next job uses the replacement programs, hits the shorter deadline and says the new words |
| `configure_sequence_snapshot` | An old AsRecorded job waits behind unfinished hearing even after Configure.Sequence.AsReady; a new AsReady job passes it; the old job drains once when eligible |
| `blocker` | Jobs waiting behind an occupied claim drain in recording order once the blocker is released |
| `failure` | Fallback after HTTP 500, exhaustion keeps audio and Retranscribe answers `Retranscribed.Transcribed.{ «text» Copied }` and copies the text, zero candidates (`Retranscribed.Untranscribed.[]`), non-loopback HTTP refused, malformed reply, missing credential |
| `desktop_deadline` | A hung paste times out without replay or fallback copy; the program and a grandchild it forked in its own process group are both gone at the deadline, and the next job delivers normally |
| `uncertain_paste_translator` | The Translator is killed mid-paste (the launcher stops the Nexus and ends) and the pair is started again: Open settles the paste Kept, no copy fallback, the program left running completes once |
| `uncertain_paste_nexus` | The Nexus is killed mid-paste (the launcher stops the Translator and ends) and the pair is started again: the claim is settled on Open, Jobs is empty, no replay, the program left running completes once |
| `restart_settles_paste_nexus` | An unanswered paste is never replayed: three Nexus kills, each followed by an Open; the receipts stay at one invocation |
| `restart_settles_paste_translator` | The same, with the Translator killed mid-paste first, then three Nexus kills |
| `recall_after_unanswered_paste` | An explicit RecallJob and an explicit Recall each hand the retained text to the desk exactly once; a restart between them adds none |
| `restart_drains_later_jobs` | The Waiting job behind an unanswered claim is delivered once after the open; the settled job is not replayed |
| `restart_hearing` | The Nexus is killed mid-transcription and the pair is started again: Open re-hears the job and delivers once; the stale reply adds nothing |
| `recovery_waits_for_translator` | The same recovery, with the Translator started late (a wrapper in `pair/` sleeps `TRANSLATOR_DELAY_SECONDS`, then execs it): the Nexus holds its recovery emissions until the Translator's socket listens, so the job is delivered once, is not Failed, and no notification carries the rig's Unsubmitted phrase (Listener 1.2.3). It judges the recovered job's one paste and the exit status of every client call; the re-hear reaches the service only after the Translator is up. It does not read the stored tries, which Jobs and History do not show |
| `recovery_stopped_while_waiting` | The pair is started with the Translator very late and stopped while the Nexus still waits for it; on the next start the job B that waited behind the job A in hearing is delivered (and A before it), once each, not skipped as Kept |
| `recovery_claims_wait_for_bind` | Listener 1.3.2: nothing is claimed before the Translator is bound. A job B that waits behind a paste A that was in flight when the Nexus was killed is not claimed by the next start's recovery while the Translator is still unbound; the pair is stopped during that wait and started again, and B's text is delivered once, A's not replayed (on 1.3.1 recovery claimed B at once and the next start settled it Kept, so B was never delivered) |
| `audio_source_lost` | The private audio server (pipewire-pulse and pipewire of the private graph) is killed mid-capture: the job leaves Recording on its own within a few seconds, with no Cancel; one recording-interrupted notification carries the rig's microphone-lost phrase; the audio recorded before the loss is transcribed and delivered once; with the graph started again the next Begin begins a new job that records and delivers |
| `wording_set_round_trip` | `Configure.Wording` sets the whole wording; Configuration reads it back as it was set, and again after the Nexus restarts |
| `wording_applies_to_next_notification` | Words changed while the Nexus runs are the words of the next notification, application name included; earlier notifications are not said again |
| `wording_renders_typed_failures` | A failure is rendered with the configured phrase of its arm: a status slot, a detail slot from the world (the paste program's exit), and a phrase without a slot |
| `wording_refuses_unfillable_slots` | Six phrases each holding a slot their context cannot fill are refused as InvalidValue and leave the Configuration byte for byte as it was; a wording whose slots fit is accepted |
| `create_refuses_unfillable_wording` | A Create that brings in such a phrase ends the pair before it binds its sockets and makes no store |
| `partial_capture` | The Nexus is killed mid-recording: the file fails `opusinfo` before Open, is repaired on Open, and its text is delivered once |
| `cancel_capture_failure` | A missing source is refused; Cancel keeps job and audio; Retranscribe answers its text, copied, and its refusals |
| `retention_audio`, `retention_text` | Audio and text expire independently; expired audio is removed at the next start; expired text is not recallable |
| `subscribe_fold`, `subscribe_race` | A subscriber's fold equals the Jobs view, including after a subscription opened mid-flood |
| `slow_subscriber_meta`, `slow_subscriber_ordinary` | A stopped subscriber past capacity converges by a replacement snapshot and misses no removal |
| `notify_typed` | Accepted, refused and wrong-type notifications are judged by the service's own log; a refused notification does not stop the job settling |
| `repeated_restart` | Three Open cycles on an idle store, after the Nexus is killed, after the Translator is killed and after the launcher is told to end (TERM), each start replacing the sockets the last pair left: no replay, history intact |
| `unsubmitted` | The Translator is killed while a recording runs (the launcher stops the Nexus with it): with the pair down a read-only request reaches nothing; once the pair is started again, Open recovers the recording from its kept audio and delivers it once |
| `failure_limits` | A backend slower than its timeout fails; a redirect is not followed |
| `delivery_modes` | Paste failure falls back to copy; Copied uses only copy; Kept makes no desktop effect and the text stays recallable |
| `refusals` | Typed refusals (unknown backend, no backend, nothing kept, no such job, invalid value) with no effect |
| `begin_while_recording_end_when_idle` | Listener 2.2.0: `End` with nothing recording answers `Ended.Unchanged` and leaves no job; `Begin` and `BeginCustom` while a job records answer `Begun.Unchanged` and `CustomBegun.Unchanged`, start no job and leave the first recording going (both its utterances reach the kept audio); `End` then answers `Ended.Ended.<id>` of that first job, which is delivered once; a further `End` answers `Ended.Unchanged` |
| `levels_stream` | Listener 2.2.0: `Levels` opened during a recording with sound playing answers `Level.Opened.<n>` and then at least three `Level.Changed.<n>` lines, one every configured level interval (50 ms in the rig), some with n above 0, none above 1000 |
| `retranscribe_copies_only` | Listener 1.5.0: a job delivered by paste is retranscribed; `Retranscribe` answers when the job settles, `Retranscribed.Transcribed.{ «text» Copied }` (the rig's `RetranscriptionDelivery` is `Copied`); the text reaches the copy program once, the paste program is not run for it, the copy notice is shown, the job goes Transcribing again and ends Delivered (the subscriber's frames); `Configure.RetranscriptionDelivery.Pasted` then makes the next retranscription a paste, answered `… Pasted }` |
| `nothing_heard` | Listener 1.5.0: a backend answers with an empty text (`{"do":"empty"}` in the HTTP fixture): a fresh dictation ends Failed, the failed try is notified with the rig's `rig: NothingHeard` phrase, exhaustion is notified, nothing is pasted or copied and the audio is kept; `Retranscribe` of that job answers `Retranscribed.Untranscribed.[ { fixture Failure.NothingHeard } ]`; once the service hears words the next retranscription answers `Transcribed` and is copied alone |
| `slow_retranscription` | Listener 1.5.0: the fixture backend answers a retranscription only 80 s after it is asked, past the rig's admission deadline (the 70 s frame deadline of the pair launcher; the backend's own timeout is 160 s here). With Listener 1.5.0 the answer still arrives, after about 80 s, and no try fails on the way. The checks hold whatever the client sees: the Listener answers `Jobs` meanwhile with the job Transcribing, the client returns, the backend is asked once, and the job ends Delivered by copy alone, once. What the client saw (the answer, when, or its failure) is the scenario's observation `what the client saw of the slow Retranscribe` |
| `emission_sessions` | Run by `emissions/direct.py`, not by `scenarios.py`: the pair is started with only the realtime fixture, and the probe sends `Listen` emissions straight to `listener-translator.sock`. It judges reopen with identical replay, out-of-order completions joined in stream order, exact minimum padding of the final short span, a silent tail not sent, the stall and deadline failures, a dropped caller closing the provider connection, a stalled handshake, a whole silent span sent nowhere, missing audio, and a missing directory (`missing_directory`: a Listen whose live directory does not exist, a fresh path under the probe's own private root, never created: it must answer `FAILURE\tLiveAudioUnreadable`, exit 3, within 1.0 s, with no new `connected` row in the realtime fixture's log; Listener 1.3.4 answered `StreamStalled` after the stall with one connection). Its observations, the measured seconds and connection count of `missing_directory` among them, are in `emission_sessions.json` |

## Isolation

Sockets live in a fresh directory of mode 0700 under `LISTENER_RIG_SOCK_ROOT`, named `lr-*`, and
it is removed when `run.sh` exits. Every client call carries its own `XDG_RUNTIME_DIR`,
`XDG_CONFIG_HOME` and `HOME`. The rig's dummy key is `rig-dummy-key-not-a-credential`; it protects
nothing and is only the fixture services' expectation. The PipeWire processes strip inherited
`PULSE_*`, `PIPEWIRE_*`, `XDG_*` and `DBUS_*` variables; the compatibility server listens only on
its private socket. Before Begin, the rig reads the actual Listener configuration and graph and
refuses Default sources, foreign servers, unexpected nodes or processes it does not own. Loopback
fixture ports are assigned afresh by the kernel.

## Limits

The rig does not exercise a real microphone, the real desktop, real OpenAI or Gemini services,
real unplug or sleep, power loss, or long runs. Those need a consented trial and are not part of
this command.

Build the independent sender with `cargo build --features datom --examples` in this test
repository. For the full suite, set `EMISSION_PROBE` to that executable. The probe is given the
translator's socket (`EMISSION_SOCKET`), the lane timeout (`EMISSION_TIMEOUT_SECONDS`, set in
`emissions/direct.py`) and the frame capacity (`EMISSION_FRAME_CAPACITY`, the rig's
`FRAME_CAPACITY_BYTES`) beside its `Listen` fields. Also
set `PRIVATE_CAPTURE_CHECK` to the sibling `private_capture` executable: the recording
preflight decodes the actual meta reply and checks its typed server and source. To
run only its loopback session checks, name `emission_sessions` on the same
command. This case sends Listen directly to the real translator of a pair: no recording
or audio server is opened. Its observations are in `emission_sessions.json`; for
`missing_directory` they are `missing_directory` (exit and answer) and `missing_directory_oracle`
(`answered_seconds`, the seconds from starting the probe to its answer; `new_connections`, the
fixture's new `connected` rows; `directory_still_absent`). The missing_audio case keeps its own shape:
the directory exists, the stream does not.
