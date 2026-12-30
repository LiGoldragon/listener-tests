# Listener runtime scenarios

Scenarios that run the built Listener binaries end to end, each in a private stack: a private
PipeWire graph with one synthetic monitor, loopback transcription fixtures, a notify program that writes what it
is given, and a desktop sink that records what the paste and copy programs receive. The live
Listener, the live Nexus, his desktop and the host audio graph are never addressed.

## One command

```sh
PRIVATE_CAPTURE_CHECK=<path> LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh  # every scenario
PRIVATE_CAPTURE_CHECK=<path> LISTENER_BIN_DIR=<dir> PULSE_BIN_DIR=<dir> runtime/run.sh NAME...    # named scenarios
```

- `LISTENER_BIN_DIR` holds `listener`, `listener-nexus`, `listener-translator` and `listener-create`, built from
  the candidate source (the packaged `bin/` of the candidate build works).
- `PULSE_BIN_DIR` holds `paplay`, `parecord` and `pactl`.
- `audio_source_lost` kills and restarts the private graph's `pipewire`, `wireplumber` and
  `pipewire-pulse`; they are the rig's own, never the host's.
- Also on `PATH`: `python3` (standard library only), `opusinfo` (opus-tools), and
  `ffmpeg` or `opusdec` for the independent oracle, plus `pipewire`, `pipewire-pulse`, `pw-cli`, `pw-dump`
  and `wireplumber` for the isolated graph.
- `run.sh` exits 0 only when every judged check of every named scenario passes. It prints the
  work directory and `results.jsonl`, one JSON line per scenario with each check's name, result and
  detail.
- Optional: `LISTENER_RIG_ROOT` (the work directory: logs, receipts, fixture logs; default a fresh
  directory under `TMPDIR`), `LISTENER_RIG_SOCK_ROOT` (where the short socket directory is made;
  default `XDG_RUNTIME_DIR`), `PYTHON`.

## The rig's words

The Translator is started with a file of words. The rig writes its own, `words.datom` in the scenario's
directory (`words` and `set_words` in `rig/rig.py`): each title and each sentence begins `rig:` and names what
happened, so a refused address is said as `rig: fixture AddressRefused` and an interrupted recording as
`rig: recording MicrophoneLost`. A notification found in the notify program's log is therefore matched to the one
sentence that made it; a scenario that changes the words uses the prefix `rig2:`.

## How the stack is launched

The Nexus and the Translator are started one by one in one directory, the scenario's `state`, and find each
other's sockets there by name. The rig writes `configuration.datom` and `words.datom` in it and runs
`listener-create`; it then starts the Translator, waits for its three sockets, sets its programs on `tuning`
(`programs` and `tune` in `rig/rig.py`), and starts the Nexus. Before each start it removes the sockets the last
one left, as a unit does. Each program has an environment of its own; the recording-edge scenarios put the
`LD_PRELOAD` interposer in the Nexus's alone.

A scenario ends one program, by the process it started, and starts it again; the other one goes on.

Each scenario runs in its own process and is torn down before the next starts. The kernel assigns
fresh loopback ports, so stale fixtures cannot satisfy another scenario's readiness probe.

## What is real, and what is a stand-in

| Part | Grade | Note |
| --- | --- | --- |
| Nexus, Translator, `listener`, the Memory state machine, delivery claims, recovery | exercised | Built binaries, real processes, real sockets |
| Capture and Opus encoding, the kept file | exercised for encoding | The source is the only monitor in a private PipeWire graph, not a microphone |
| OpenAI, HTTP and websocket | client exercised | The service is a protocol-shaped loopback fixture |
| The transcription result | stand-in | The fixture decodes the uploaded Opus with an independent oracle and answers with the utterance ids |
| The credential | stand-in | A program prints a fixed fixture key. It is not a credential |
| Paste and copy | spawning and standard input exercised | The desktop is a sink that writes receipts; a gate holds it blocked on demand |
| Notification | the call exercised | The notify program is the rig's own: it accepts, fails or hangs |
| Process death | exercised | `SIGKILL` of one of the two programs, not power loss |

The judges are not only the Listener's own output: the kept file (`opusinfo` and the oracle), the
uploaded bytes (sha256), the fixture request and notify logs, the desk receipts, the Jobs view,
and the subscriber's frames. The rig never reads the store file.

## Scenarios

| Scenario | Proves |
| --- | --- |
| `private_source_guard`, `guard_refuses_default`, `guard_refuses_external_server` | The private graph and exact source/server are proven before recording; unsafe configurations fail closed without a capture |
| `missing_source_refused` | A named source absent from the private graph is refused without falling through to hardware |
| `realtime_session` | One recording over one websocket session: the sound arrives as it is recorded, one commit after its end, one text; the session's configuration is exact |
| `realtime_failures` | Each way a session can fail (refused, closed, broken, silent past its time, malformed) is said once by its cause; the audio is kept and no connection is opened again |
| `live_stall_fallback` | A withheld live completion reaches its deadline and the completed-file backend succeeds without partial live text |
| `nonblocking_next_recording` | A third press begins the next recording while the previous job is still hearing |
| `streaming_crash_recovery` | The next start recovers a crashed streaming recording from its kept audio and copies its text once |
| `page_sync_writer`, `gated_finish` | A normal-page or final sync does not block capture or the next job; the kept Opus stays whole |
| `happy_openai` | Begin and End, kept decodable Ogg Opus, one transcription request with the expected shape, persisted text, focused delivery once |
| `ordering_asrecorded` | A second recording begins during the first transcription; AsRecorded delivers in recording order |
| `ordering_asready` | Both recordings are delivered; readiness order is observed, not asserted |
| `configure_while_recording` | A recording is heard with the settings it began with; the same one heard again takes the changed ones |
| `configure_sequence_snapshot` | An old AsRecorded job waits behind unfinished hearing even after Configure.Sequence.AsReady; a new AsReady job passes it; the old job drains once when eligible |
| `blocker` | Jobs waiting behind an occupied claim drain in recording order once the blocker is released |
| `failure` | Fallback after HTTP 500, exhaustion keeps audio and Retranscribe answers `Retranscribed.Handed.{ text Copied }` and copies the text, an answer without a text, non-loopback HTTP refused, malformed reply, missing credential |
| `desktop_deadline` | A hung paste times out without replay or fallback copy; the program and a grandchild it forked in its own process group are both gone at the deadline, and the next job delivers normally |
| `uncertain_paste_translator` | The Translator is killed mid-paste: the Nexus goes on, says the paste was `Unanswered`, and copies nothing; the program left running completes once |
| `uncertain_paste_nexus` | The Nexus is killed mid-paste and started again: the claim is settled, Jobs is empty, no replay, the program left running completes once |
| `restart_settles_paste_nexus` | An unanswered paste is never replayed: the Nexus is killed and started again three times; the receipts stay at one invocation |
| `restart_settles_paste_translator` | The same, with the Translator killed mid-paste first |
| `recall_after_unanswered_paste` | An explicit RecallJob and an explicit Recall each hand the retained text to the desk exactly once; a restart between them adds none |
| `restart_drains_later_jobs` | The Waiting job behind an unanswered claim is delivered once after the open; the settled job is not replayed |
| `restart_hearing` | The Nexus is killed mid-transcription and started again: the job is heard again and delivered once; the stale reply adds nothing |
| `audio_source_lost` | The private audio server (pipewire-pulse and pipewire of the private graph) is killed mid-capture: the job leaves Recording on its own within a few seconds, with no Cancel; one notification says the recording was interrupted, its microphone lost; the audio recorded before the loss is transcribed and delivered once; with the graph started again the next Begin begins a new job that records and delivers |
| `words_changed_while_running` | The words file is changed while the Listener runs: the next notification is in the new words; earlier ones are not said again |
| `words_say_what_happened` | What happened is typed and its sentence is found by its name: a status, what a program said, a cause without a detail, and one the file has no sentence for, said by its name |
| `words_unreadable_refuse_start` | A Translator that cannot read its words ends before it binds a socket |
| `partial_capture` | The Nexus is killed mid-recording: the next start leaves the file as it is, and its text is delivered once |
| `cancel_capture_failure` | A missing source is refused; Cancel keeps job and audio; Retranscribe answers its text, copied, and its refusals |
| `retention_audio`, `retention_text` | Audio and text expire independently; expired audio is removed at the next start; expired text is not recallable |
| `subscribe_fold`, `subscribe_race` | A subscriber's fold equals the Jobs view, including after a subscription opened mid-flood |
| `slow_subscriber_meta`, `slow_subscriber_ordinary` | A stopped subscriber past capacity converges by a replacement snapshot and misses no removal |
| `notify_program` | The notify program is given a title and a sentence; one that fails or hangs does not stop the job settling, and is a line of the Translator's log |
| `calls_end_by_name` | Each way the call of a program can end is answered by `Recall` and said in the words by its name: untuned, not found, an exit code, killed, past its deadline, the text not taken whole |
| `repeated_restart` | Each of the two programs is killed and started again, then told to end (TERM) and started again, on an idle store: no replay, history intact |
| `failure_limits` | A backend slower than its timeout fails; a redirect is not followed |
| `delivery_modes` | A failed paste is said and kept, and not copied; Copied uses only copy; Kept makes no desktop effect and the text stays recallable |
| `refusals` | Typed refusals (unknown backend, no backend, nothing kept, no such job, invalid value) with no effect |
| `begin_while_recording_end_when_idle` | `End` with nothing recording answers `Ended.Unchanged` and leaves no job; `Begin` while a job records answers `Begun.Unchanged`, starts no job and leaves the first recording going (both its utterances reach the kept audio); `End` then answers `Ended.JobId.<id>` of that first job, which is delivered once; a further `End` answers `Ended.Unchanged` |
| `levels_stream` | `Levels` opened during a recording with sound playing answers `Level.Opened.<n>` and then at least three `Level.Changed.<n>` lines, one every configured level interval (50 ms in the rig), some with n above 0, none above 1000 |
| `retranscribe_copies_only` | A job delivered by paste is asked for again: `Retranscribe` answers when it settles, `Retranscribed.Handed.{ text Copied }`; the text reaches the copy program once and the paste program not at all, and the copy is said. `Configure.RetranscriptionDelivery.Pasted` makes the next one a paste |
| `nothing_heard` | A backend answers with an empty text: the dictation ends Failed, the failed try is said as `rig: fixture NothingHeard`, nothing is pasted or copied and the audio is kept; `Retranscribe` answers `Retranscribed.Untranscribed.[ { fixture Failure.NothingHeard } ]`, and once the service hears words, `Handed` |
| `slow_retranscription` | A backend takes 10 s for a retranscription: the Listener answers `Jobs` meanwhile, and `Retranscribe` answers when the text has come; the service is asked once |
| `translator_gone` | The Translator is killed while a recording runs: the recording goes on, the live hearing is lost, and the next backend of the `Order` hears it whole; it is pasted once |
| `nexus_gone` | Without a Nexus a request is answered `Unsubmitted`; the next one is answered when it is back |

## Continuity prototype scenarios

With the Listener 5.1.x prototype binaries, set `LISTENER_RIG_CONTINUITY=1` to use the extended notice words and include these scenarios. Without the flag the rig uses the earlier words format and excludes them. Set `PRIVATE_CREATE_V7` to the `create_v7` binary from the same `cargo build --features datom --examples` command used for the capture oracle.

| Scenario | Proves |
| --- | --- |
| `continuity_failure_and_retry` | A played refusal is logged, visible in the unified query during retry and retained after success and reopening; the retry exposes phase and transferred time while text is held. |
| `continuity_live_handover` | Live sound crosses the handover with a delayed successor acknowledgement and a fixture ceiling; received PCM is compared byte-for-byte with a single uncut retry. One notice each for long capture and repeated Begin. |
| `continuity_two_hours` | Two hours of generated Opus go through the real decoder and WebSocket client at a fixture rate, with sample-based rotation and then ten-minute pieces. Requires ffmpeg with libopus. This is not a two-hour live capture. |
| `continuity_migrate_v7` | A private Matrix seeded using 5.0.4 opens and keeps its text, with no invented duration or failure cause. |

## Audit repair scenarios (Listener 5.2)

Set both `LISTENER_RIG_CONTINUITY=1` and `LISTENER_RIG_AUDIT=1` for the new words format.
The played service tests compare full-page prefixes plus an unfinished next page at two sample rates,
and exercise a blank audible piece, a wholly blank retry, matching repeated text and a clean retry.
For the old-store and unreadable-store cases, `LISTENER_RIG_LEGACY_FIXTURES` names the root with
`v5/listener.matrix`, `v6/listener.matrix` and the invented `audio/` those stores reference.
Use fresh synthetic fixtures from the 1.9.0 audit writer, not his stores; the rig opens copies.
Both formats must still contain the seeded `kept text`, `realtime` attempt with `Service.quota`
and audio before the test. The audit binary creates v5 from its recorded layout, and v6 directly
with the actual 1.9.0 memory implementation. The runner also tests text junk, empty and truncated stores.

## Long sound, a slow disk and a broken answer

Set `LISTENER_RIG_CONTINUITY=1`, `LISTENER_RIG_AUDIT=1` and `LISTENER_RIG_LONG=1`. For Listener 5.3 set `LISTENER_RIG_PARTS=1` as well: the words then have the notices of 5.3, and what 5.3 answers otherwise than 5.2 is expected of it. Without it the scenarios run against 5.2, and their failed checks are what 5.3 mends. They need `numpy` in the `PYTHON` given, and `ffmpeg` with libopus.

The sound is made of words that can be heard back (`rig/word_audio.py`): each is a row of tones that spells its number, as long as a word is spoken, with pauses between sentences. The played services hear them in the bytes or samples they are sent, and answer with them. The words said and the words of the text are compared one by one: a lost, a doubled and a cut word are each counted.

| Scenario | Proves |
| --- | --- |
| `long_file_service` | One and three hours of kept sound through a file service that refuses more than 25 MB or 1500 seconds in one request |
| `long_session_service` | The same through a live service that takes no more than 60 minutes of sound in one session |
| `long_live` | Three minutes recorded live, with sessions that end 100 seconds after they began |
| `long_live_hours` | 1 h 49 min recorded live, with sessions that end after 60 minutes; only with `LISTENER_RIG_HOURS=1` |
| `long_live_hours_stall_5` | The same with a `Stall` of 5 seconds, which a pause of the disk can outlast |
| `slow_disk_recovers` | The disk takes nothing for a while: it is told, the recording goes on and the text is whole |
| `slow_disk_bound` | The disk takes nothing, up to the bound: the recording ends, it is told, and all until then is kept and heard |
| `slow_disk_killed` | The Nexus is killed while sound waits: it was told before |
| `broken_answer`, `broken_file_answer` | An empty and a repeating answer of the first service: the next is asked and its text is given; where none is better, the first is, with its notice |
| `quiet_recording` | A recording in which nothing is to be heard: every service is asked, nothing is pasted |
| `upgrade_from_5_2` | A store of 5.2 opens in 5.3 with its jobs, texts and settings; only with `LISTENER_RIG_PARTS=1`, and `LISTENER_RIG_OLDER_BIN` is the `bin` of 5.2 |

The disk is made slow by the `LD_PRELOAD` interposer of the recording edges, in the Nexus's environment alone.

## What he is told

The variables are those of the long sound. For Listener 5.3.3 and later set `LISTENER_RIG_TOLD=1` as well, in every scenario; without it they run against 5.3.2, and their failed checks are what 5.3.3 mends.

| Scenario | Proves |
| --- | --- |
| `recording_cut_killed`, `recording_cut_ended` | The Nexus is killed, or ended, while he speaks, and both programs start again as in the Home: he is told so while he speaks on, once, and what was kept is transcribed. A recording he had ended himself is not called cut |
| `begin_refused` | No service, a service that is not there, no such microphone, no writing, a sound server that stands still and one that is gone: his key is refused, he is told why, once, and no job is left. Then his key begins as before |
| `begin_refused_full_disk`, `recording_full_disk` | No room on the disk when he presses his key, and while he speaks: he is told, though the Home ends the Translator in the moment the Nexus ends for its store. They fail before 5.3.4. Only with `LISTENER_RIG_SMALL_DISK=1`, and the scenario's `state` directory is a disk of its own of 64 MiB at most, mounted before the rig starts |

## Isolation

Sockets live in a fresh directory of mode 0700 under `LISTENER_RIG_SOCK_ROOT`, named `lr-*`, and
it is removed when `run.sh` exits. The Listener's own sockets are in the scenario's `state` directory, and
every client is run there. The rig's dummy key is `rig-dummy-key-not-a-credential`; it protects
nothing and is only the fixture services' expectation. The PipeWire processes strip inherited
`PULSE_*`, `PIPEWIRE_*` and `XDG_*` variables; the compatibility server listens only on
its private socket. Before Begin, the rig reads the actual Listener configuration and graph and
refuses Default sources, foreign servers, unexpected nodes or processes it does not own. Loopback
fixture ports are assigned afresh by the kernel.

## Limits

The rig does not exercise a real microphone, the real desktop, a real OpenAI service,
real unplug or sleep, power loss, or long runs. Those need a consented trial and are not part of
this command.

`cargo build --features datom --examples` in this repository builds `private_capture`, which
`PRIVATE_CAPTURE_CHECK` names: the recording preflight has it decode the actual meta reply and check
its typed server and source.

A job a start recovers is copied, not pasted (the rig's `RetranscriptionDelivery`), so the recovery
scenarios count the receipts of the copy program.
