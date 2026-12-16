use listener_library::*;
use listener_memory::{ExecutingMemory, InspectingMemory, MemoryDefinition, operations::*};
use matrix_engine::{
    Engine, EngineOpen, FamilyName, QueryPlan, RecordKey, SchemaHash, SchemaVersion,
    TableDescriptor, TableName, TableReference,
};
use signal_listener::JobChange;

// These constructors are test fixtures, not production entry points or clocks.
pub fn configuration(sequence: Sequence) -> Configuration {
    Configuration {
        backend_vector: vec![backend("speech", "model")],
        order: Order(vec![BackendName("speech".into())]),
        delivery: Delivery::Kept,
        retranscription_delivery: RetranscriptionDelivery(Delivery::Copied),
        sequence,
        audio_kept: AudioKept(Retention::Forever),
        text_kept: TextKept(Retention::Forever),
        term_vector: Vec::new(),
        kilobits: Kilobits(24),
        source: Source::Named(SourceName("fixture.monitor".into())),
        history_length: HistoryLength(20),
        paste_program: PasteProgram(Program("/fixture/paste".into())),
        copy_program: CopyProgram(Program("/fixture/copy".into())),
        secret_program: SecretProgram(Program("/fixture/secret".into())),
        audio_directory: AudioDirectory(Directory("/fixture/audio-before".into())),
        live_directory: LiveDirectory(Directory("/fixture/live-before".into())),
        segmenting: Segmenting {
            quiet: Quiet(Decibels(-50)),
            pause: Pause(Milliseconds(600)),
            longest: Longest(Seconds(30)),
            joiner: Joiner(Text(" ".into())),
        },
        stall: Stall(Seconds(5)),
        reopenings: Reopenings(3),
        start_deadline: StartDeadline(Seconds(2)),
        desktop_deadline: DesktopDeadline(Seconds(5)),
        budget: Budget(TextBudget {
            node_limit: NodeLimit(1024),
            depth_limit: DepthLimit(64),
        }),
        recording_settings: RecordingSettings {
            pulse_server: PulseServer::Named(AudioServerAddress(
                "unix:/tmp/listener-test-pulse/s".into(),
            )),
            pulse_application_name: PulseApplicationName("fixture".into()),
            sample_rate: SampleRate(48000),
            channels: Channels::Mono,
            capture_fragment_bytes: CaptureFragmentBytes(3840),
            capture_buffer_bytes: CaptureBufferBytes(15360),
            pending_pcm_frames: PendingPcmFrames(9600),
            opus_frame_duration: OpusFrameDuration::TwentyMilliseconds,
            opus_application: OpusApplication::Voice,
            bitrate_control: BitrateControl::Variable,
            encoding_complexity: EncodingComplexity(5),
            audio_signal: AudioSignal::Voice,
            audio_bandwidth: AudioBandwidth::Fullband,
            discontinuous_transmission: DiscontinuousTransmission::Disabled,
            forward_error_correction: ForwardErrorCorrection::Disabled,
            expected_packet_loss: ExpectedPacketLoss(0),
            page_packets: PagePackets(1),
            audio_durability: AudioDurability::SyncEachPage,
            gap_handling: GapHandling::Interrupt,
            level_interval: LevelInterval(Milliseconds(50)),
        },
        wording: wording(),
    }
}
// The words of a notification, written the way the Nexus's Wording holds them.
pub fn said(text: &str) -> Part {
    Part::Said(Words(Text(text.into())))
}
pub fn phrase(parts: Vec<Part>) -> Phrase {
    Phrase(parts)
}

// The words Listener 1.2.0 showed, written out here on their own: a store from before the words
// were kept comes to hold them. fixtures/wording-1.2.datom is the same words as a datom.
#[allow(dead_code)] // read by tests/scenarios.rs; tests/kernel_refusals.rs has no use for it
pub fn wording_1_2() -> Wording {
    Wording {
        application_name: ApplicationName(Words(Text("Listener".into()))),
        notice_wording: NoticeWording {
            backend_failed: BackendFailed(Notification {
                summary: Summary(phrase(vec![said("Transcription attempt failed")])),
                body: Body(phrase(vec![
                    Part::BackendSlot,
                    said(": "),
                    Part::FailureSlot,
                ])),
            }),
            exhausted: Exhausted(Notification {
                summary: Summary(phrase(vec![said("No transcription was returned")])),
                body: Body(phrase(vec![
                    said("The audio for job "),
                    Part::JobSlot,
                    said(" remains available under its retention policy."),
                ])),
            }),
            text_copied: TextCopied(Notification {
                summary: Summary(phrase(vec![said("Text copied")])),
                body: Body(phrase(vec![
                    said("Job "),
                    Part::JobSlot,
                    said(" is on the clipboard."),
                ])),
            }),
            paste_failed: PasteFailed(Notification {
                summary: Summary(phrase(vec![said("Paste outcome")])),
                body: Body(phrase(vec![
                    said("Job "),
                    Part::JobSlot,
                    said(": "),
                    Part::FailureSlot,
                ])),
            }),
            copy_failed: CopyFailed(Notification {
                summary: Summary(phrase(vec![said("Copy outcome")])),
                body: Body(phrase(vec![
                    said("Job "),
                    Part::JobSlot,
                    said(": "),
                    Part::FailureSlot,
                ])),
            }),
            keep_failed: KeepFailed(Notification {
                summary: Summary(phrase(vec![said("Delivery outcome")])),
                body: Body(phrase(vec![
                    said("Job "),
                    Part::JobSlot,
                    said(": "),
                    Part::FailureSlot,
                ])),
            }),
            interrupted: Interrupted(Notification {
                summary: Summary(phrase(vec![said("Recording interrupted")])),
                body: Body(phrase(vec![
                    said("Job "),
                    Part::JobSlot,
                    said(": "),
                    Part::FailureSlot,
                ])),
            }),
        },
        failure_wording: FailureWording {
            program_unstarted_words: ProgramUnstartedWords(phrase(vec![
                said("Could not start the desktop program: "),
                Part::DetailSlot,
            ])),
            program_without_input_words: ProgramWithoutInputWords(phrase(vec![said(
                "No desktop program input.",
            )])),
            program_unobserved_words: ProgramUnobservedWords(phrase(vec![
                said("Could not observe the desktop program: "),
                Part::DetailSlot,
            ])),
            text_unsupplied_words: TextUnsuppliedWords(phrase(vec![
                said("Could not supply the whole text to the desktop program: "),
                Part::DetailSlot,
            ])),
            program_ended_words: ProgramEndedWords(phrase(vec![
                said("The desktop program ended with "),
                Part::DetailSlot,
                said("."),
            ])),
            key_unsupplied_words: KeyUnsuppliedWords(phrase(vec![said(
                "The credential reader did not supply a key.",
            )])),
            audio_unreadable_words: AudioUnreadableWords(phrase(vec![said(
                "The kept audio could not be read.",
            )])),
            deadline_reached_words: DeadlineReachedWords(phrase(vec![said(
                "The transcription deadline was reached.",
            )])),
            address_refused_words: AddressRefusedWords(phrase(vec![said(
                "The backend address must be HTTPS or a loopback HTTP address.",
            )])),
            model_invalid_words: ModelInvalidWords(phrase(vec![said(
                "The Gemini model must be one path segment.",
            )])),
            exchange_incomplete_words: ExchangeIncompleteWords(phrase(vec![said(
                "The transcription exchange did not complete.",
            )])),
            service_status_words: ServiceStatusWords(phrase(vec![
                said("The transcription service returned HTTP "),
                Part::StatusSlot,
                said("."),
            ])),
            response_malformed_words: ResponseMalformedWords(phrase(vec![said(
                "The transcription service did not return a whole text in its expected format.",
            )])),
            live_unsupported_words: LiveUnsupportedWords(phrase(vec![said(
                "The backend does not support live transcription.",
            )])),
            format_invalid_words: FormatInvalidWords(phrase(vec![said(
                "The streaming format is invalid.",
            )])),
            stall_invalid_words: StallInvalidWords(phrase(vec![said(
                "The stall interval is invalid.",
            )])),
            reopenings_invalid_words: ReopeningsInvalidWords(phrase(vec![said(
                "The reopening count is invalid.",
            )])),
            live_audio_unreadable_words: LiveAudioUnreadableWords(phrase(vec![said(
                "The audio could not be read.",
            )])),
            live_address_refused_words: LiveAddressRefusedWords(phrase(vec![said(
                "The realtime service address is not allowed.",
            )])),
            live_event_malformed_words: LiveEventMalformedWords(phrase(vec![said(
                "The realtime service returned a malformed event.",
            )])),
            stream_stalled_words: StreamStalledWords(phrase(vec![said(
                "The live stream stopped growing before its end mark.",
            )])),
            live_deadline_reached_words: LiveDeadlineReachedWords(phrase(vec![said(
                "The realtime transcription deadline was reached.",
            )])),
            service_closed_opening_words: ServiceClosedOpeningWords(phrase(vec![said(
                "The service closed while opening the session.",
            )])),
            service_closed_segments_words: ServiceClosedSegmentsWords(phrase(vec![said(
                "The service closed before completing all segments.",
            )])),
            session_rejected_words: SessionRejectedWords(phrase(vec![said(
                "The service rejected the transcription session.",
            )])),
            network_words: NetworkWords(phrase(vec![Part::DetailSlot])),
            service_words: ServiceWords(phrase(vec![Part::DetailSlot])),
            runtime_unbuilt_words: RuntimeUnbuiltWords(phrase(vec![
                said("Could not build the emission runtime: "),
                Part::DetailSlot,
            ])),
            bus_unreachable_words: BusUnreachableWords(phrase(vec![
                said("Could not connect to the notification bus: "),
                Part::DetailSlot,
            ])),
            notification_failed_words: NotificationFailedWords(phrase(vec![
                said("The desktop notification did not succeed: "),
                Part::DetailSlot,
            ])),
            notification_unidentified_words: NotificationUnidentifiedWords(phrase(vec![said(
                "The notification service did not return a notification ID.",
            )])),
            described_words: DescribedWords(phrase(vec![Part::DetailSlot])),
            nothing_heard_words: NothingHeardWords(phrase(vec![said(
                "No speech was heard in the audio.",
            )])),
        },
        unobserved_wording: UnobservedWording {
            unsubmitted: Unsubmitted(phrase(vec![said("The translator could not be reached.")])),
            unadmitted: Unadmitted(phrase(vec![said(
                "The translator did not admit the emission.",
            )])),
            undecodable: Undecodable(phrase(vec![said(
                "The translator could not read the emission.",
            )])),
            unanswered: Unanswered(phrase(vec![said("The translator gave no outcome.")])),
        },
        interruption_wording: InterruptionWording {
            microphone_lost: MicrophoneLost(phrase(vec![said("The audio source disconnected.")])),
            unwritable: Unwritable(phrase(vec![said(
                "The recording could not be written in full.",
            )])),
            gap: Gap(phrase(vec![said("The audio source reported a gap.")])),
        },
    }
}

// The tests' own words for a configuration: each failure says its arm's name, then what fills its slot.
pub fn wording() -> Wording {
    Wording {
        application_name: ApplicationName(Words(Text("Hearing".into()))),
        notice_wording: NoticeWording {
            backend_failed: BackendFailed(Notification {
                summary: Summary(phrase(vec![said("tried")])),
                body: Body(phrase(vec![
                    Part::BackendSlot,
                    said(" said "),
                    Part::FailureSlot,
                ])),
            }),
            exhausted: Exhausted(Notification {
                summary: Summary(phrase(vec![said("none")])),
                body: Body(phrase(vec![said("job "), Part::JobSlot])),
            }),
            text_copied: TextCopied(Notification {
                summary: Summary(phrase(vec![said("copied")])),
                body: Body(phrase(vec![Part::JobSlot, said(" copied")])),
            }),
            paste_failed: PasteFailed(Notification {
                summary: Summary(phrase(vec![said("unpasted")])),
                body: Body(phrase(vec![Part::JobSlot, said(" / "), Part::FailureSlot])),
            }),
            copy_failed: CopyFailed(Notification {
                summary: Summary(phrase(vec![said("uncopied")])),
                body: Body(phrase(vec![Part::JobSlot, said(" / "), Part::FailureSlot])),
            }),
            keep_failed: KeepFailed(Notification {
                summary: Summary(phrase(vec![said("unkept")])),
                body: Body(phrase(vec![Part::JobSlot, said(" / "), Part::FailureSlot])),
            }),
            interrupted: Interrupted(Notification {
                summary: Summary(phrase(vec![said("interrupted")])),
                body: Body(phrase(vec![
                    Part::JobSlot,
                    said(" because "),
                    Part::FailureSlot,
                ])),
            }),
        },
        failure_wording: FailureWording {
            program_unstarted_words: ProgramUnstartedWords(phrase(vec![
                said("ProgramUnstarted "),
                Part::DetailSlot,
            ])),
            program_without_input_words: ProgramWithoutInputWords(phrase(vec![said(
                "ProgramWithoutInput",
            )])),
            program_unobserved_words: ProgramUnobservedWords(phrase(vec![
                said("ProgramUnobserved "),
                Part::DetailSlot,
            ])),
            text_unsupplied_words: TextUnsuppliedWords(phrase(vec![
                said("TextUnsupplied "),
                Part::DetailSlot,
            ])),
            program_ended_words: ProgramEndedWords(phrase(vec![
                said("ProgramEnded "),
                Part::DetailSlot,
            ])),
            key_unsupplied_words: KeyUnsuppliedWords(phrase(vec![said("KeyUnsupplied")])),
            audio_unreadable_words: AudioUnreadableWords(phrase(vec![said("AudioUnreadable")])),
            deadline_reached_words: DeadlineReachedWords(phrase(vec![said("DeadlineReached")])),
            address_refused_words: AddressRefusedWords(phrase(vec![said("AddressRefused")])),
            model_invalid_words: ModelInvalidWords(phrase(vec![said("ModelInvalid")])),
            exchange_incomplete_words: ExchangeIncompleteWords(phrase(vec![said(
                "ExchangeIncomplete",
            )])),
            service_status_words: ServiceStatusWords(phrase(vec![
                said("ServiceStatus "),
                Part::StatusSlot,
            ])),
            response_malformed_words: ResponseMalformedWords(phrase(vec![said(
                "ResponseMalformed",
            )])),
            live_unsupported_words: LiveUnsupportedWords(phrase(vec![said("LiveUnsupported")])),
            format_invalid_words: FormatInvalidWords(phrase(vec![said("FormatInvalid")])),
            stall_invalid_words: StallInvalidWords(phrase(vec![said("StallInvalid")])),
            reopenings_invalid_words: ReopeningsInvalidWords(phrase(vec![said(
                "ReopeningsInvalid",
            )])),
            live_audio_unreadable_words: LiveAudioUnreadableWords(phrase(vec![said(
                "LiveAudioUnreadable",
            )])),
            live_address_refused_words: LiveAddressRefusedWords(phrase(vec![said(
                "LiveAddressRefused",
            )])),
            live_event_malformed_words: LiveEventMalformedWords(phrase(vec![said(
                "LiveEventMalformed",
            )])),
            stream_stalled_words: StreamStalledWords(phrase(vec![said("StreamStalled")])),
            live_deadline_reached_words: LiveDeadlineReachedWords(phrase(vec![said(
                "LiveDeadlineReached",
            )])),
            service_closed_opening_words: ServiceClosedOpeningWords(phrase(vec![said(
                "ServiceClosedOpening",
            )])),
            service_closed_segments_words: ServiceClosedSegmentsWords(phrase(vec![said(
                "ServiceClosedSegments",
            )])),
            session_rejected_words: SessionRejectedWords(phrase(vec![said("SessionRejected")])),
            network_words: NetworkWords(phrase(vec![said("Network "), Part::DetailSlot])),
            service_words: ServiceWords(phrase(vec![said("Service "), Part::DetailSlot])),
            runtime_unbuilt_words: RuntimeUnbuiltWords(phrase(vec![
                said("RuntimeUnbuilt "),
                Part::DetailSlot,
            ])),
            bus_unreachable_words: BusUnreachableWords(phrase(vec![
                said("BusUnreachable "),
                Part::DetailSlot,
            ])),
            notification_failed_words: NotificationFailedWords(phrase(vec![
                said("NotificationFailed "),
                Part::DetailSlot,
            ])),
            notification_unidentified_words: NotificationUnidentifiedWords(phrase(vec![said(
                "NotificationUnidentified",
            )])),
            described_words: DescribedWords(phrase(vec![said("Described "), Part::DetailSlot])),
            nothing_heard_words: NothingHeardWords(phrase(vec![said("NothingHeard")])),
        },
        unobserved_wording: UnobservedWording {
            unsubmitted: Unsubmitted(phrase(vec![said("unsubmitted")])),
            unadmitted: Unadmitted(phrase(vec![said("unadmitted")])),
            undecodable: Undecodable(phrase(vec![said("undecodable")])),
            unanswered: Unanswered(phrase(vec![said("unanswered")])),
        },
        interruption_wording: InterruptionWording {
            microphone_lost: MicrophoneLost(phrase(vec![said("unplugged")])),
            unwritable: Unwritable(phrase(vec![said("full")])),
            gap: Gap(phrase(vec![said("gapped")])),
        },
    }
}

// The tests' own words, changed: another application name and another phrase for a copied text.
#[allow(dead_code)] // read by tests/scenarios.rs; tests/kernel_refusals.rs has no use for it
pub fn wording_changed() -> Wording {
    let mut changed = wording();
    changed.application_name = ApplicationName(Words(Text("Changed".into())));
    changed.notice_wording.text_copied.0.summary = Summary(phrase(vec![said("changed copy")]));
    changed
}
// Each of these holds one slot its phrase's context cannot fill, so a Create or a Set that brings
// it in is refused: a job in a status phrase, a detail in a notification of a job, a job in what
// was not observed, a job in why a recording was interrupted, a status in a detail phrase, and a
// failure in a notice phrase of a job's own.
#[allow(dead_code)] // read by tests/scenarios.rs; tests/kernel_refusals.rs has no use for it
pub fn unfillable_wordings() -> Vec<(&'static str, Wording)> {
    let mut status = wording();
    status
        .failure_wording
        .service_status_words
        .0
        .0
        .push(Part::JobSlot);
    let mut notice = wording();
    notice
        .notice_wording
        .exhausted
        .0
        .summary
        .0
        .0
        .push(Part::DetailSlot);
    let mut unobserved = wording();
    unobserved
        .unobserved_wording
        .unanswered
        .0
        .0
        .push(Part::JobSlot);
    let mut interruption = wording();
    interruption
        .interruption_wording
        .gap
        .0
        .0
        .push(Part::JobSlot);
    let mut detail = wording();
    detail
        .failure_wording
        .described_words
        .0
        .0
        .push(Part::StatusSlot);
    let mut copied = wording();
    copied
        .notice_wording
        .text_copied
        .0
        .body
        .0
        .0
        .push(Part::FailureSlot);
    vec![
        ("a job in a status phrase", status),
        ("a detail in a job's notification", notice),
        ("a job in what was not observed", unobserved),
        ("a job in an interruption's cause", interruption),
        ("a status in a detail phrase", detail),
        ("a failure in a copy notice", copied),
    ]
}

pub fn backend(name: &str, model: &str) -> Backend {
    Backend {
        backend_name: BackendName(name.into()),
        protocol: Protocol::OpenAiTranscription,
        service_address: ServiceAddress("https://fixture.invalid".into()),
        model_name: ModelName(model.into()),
        secret_entry: SecretEntry("fixture/key".into()),
        language: Language("en".into()),
        instruction: Instruction("transcribe".into()),
        timeout: Timeout(Seconds(30)),
    }
}
pub fn request(input: Input, moment: i64, id: Option<&str>) -> Execution {
    Execution {
        input,
        moment: Moment(moment),
        job_id_option: id.map(|id| JobId(id.into())),
    }
}
pub fn execute(
    memory: &listener_memory::Memory,
    input: Input,
    moment: i64,
    id: Option<&str>,
) -> Committed {
    memory.execute(request(input, moment, id)).unwrap()
}
pub fn start(memory: &listener_memory::Memory, id: &str, moment: i64) -> Fresh_Data {
    let result = execute(
        memory,
        Input::Admit(Options {
            delivery_option: None,
            backend_name_vector_option: None,
        }),
        moment,
        Some(id),
    );
    assert_eq!(
        result.changes.job_change_vector,
        vec![JobChange::JobState(JobState {
            job_id: JobId(id.into()),
            state: State::Recording
        })]
    );
    let Output::Admitting(Admitting::Fresh(fresh)) = result.output else {
        panic!("fresh recording expected")
    };
    assert_eq!(fresh.audio_location.job_id, JobId(id.into()));
    fresh
}
pub fn stop(memory: &listener_memory::Memory, id: &str) {
    assert_eq!(
        execute(memory, Input::Seal, 0, None).output,
        Output::Sealing(Sealing::Running(JobId(id.into())))
    );
}
pub fn hearing(id: &str, text: &str) -> Input {
    Input::Record(Record_Data {
        job_id: JobId(id.into()),
        hearing: Hearing::Heard(Heard_Data {
            transcript: Transcript {
                backend_name: BackendName("speech".into()),
                provider_id_option: None,
                text: Text(text.into()),
            },
            try_vector: Vec::new(),
        }),
    })
}
pub fn heard(memory: &listener_memory::Memory, id: &str, text: &str) -> Next {
    let result = execute(memory, hearing(id, text), 0, None);
    let Output::Next(next) = result.output else {
        panic!("next expected")
    };
    next
}
pub fn finishing(id: &str) -> Input {
    Input::Finish(Finish_Data {
        job_id: JobId(id.into()),
        handing: Handing::Kept,
    })
}
pub fn finish(memory: &listener_memory::Memory, id: &str) -> Next {
    let Output::Next(next) = execute(memory, finishing(id), 0, None).output else {
        panic!("next expected")
    };
    next
}
pub fn ready_id(next: Next) -> String {
    let Next::Deliverable(ready) = next else {
        panic!("deliverable expected")
    };
    ready.job_id.0
}
// The exact change record a commit is expected to report: each changed job's new state, then
// each job that left Memory as Forgotten; no Set unless one applied.
pub fn changes(states: &[(&str, State)], forgotten: &[&str]) -> Changes {
    Changes {
        job_change_vector: states
            .iter()
            .map(|(id, state)| {
                JobChange::JobState(JobState {
                    job_id: JobId((*id).into()),
                    state: state.clone(),
                })
            })
            .chain(
                forgotten
                    .iter()
                    .map(|id| JobChange::Forgotten(JobId((*id).into()))),
            )
            .collect(),
        set_option: None,
    }
}
pub fn changed(
    memory: &listener_memory::Memory,
    input: Input,
    moment: i64,
    id: Option<&str>,
    expected: Changes,
) -> Output {
    let committed = execute(memory, input, moment, id);
    assert_eq!(committed.changes, expected);
    committed.output
}
// A query or refusal: no reported change and no altered durable state.
pub fn observe(memory: &listener_memory::Memory, input: Input, moment: i64) -> Output {
    let before = memory.inspect().unwrap();
    let output = changed(memory, input, moment, None, changes(&[], &[]));
    assert_eq!(memory.inspect().unwrap(), before);
    output
}
pub fn settings(memory: &listener_memory::Memory) -> Configuration {
    let Output::Configuration(configuration) = observe(memory, Input::Settings, 0) else {
        panic!("configuration expected")
    };
    configuration
}
pub fn import(memory: &listener_memory::Memory, id: &str, moment: i64, text: &str) {
    let committed = execute(
        memory,
        Input::Import(Import_Data {
            moment: Moment(moment),
            text: Text(text.into()),
        }),
        moment,
        Some(id),
    );
    assert_eq!(committed.output, Output::Imported(JobId(id.into())));
    assert_eq!(committed.changes, changes(&[(id, State::Delivered)], &[]));
}
// Records, hears and delivers one job; callers leave no other job waiting before it.
pub fn capture(memory: &listener_memory::Memory, id: &str, moment: i64, text: &str) -> Fresh_Data {
    let fresh = start(memory, id, moment);
    stop(memory, id);
    assert_eq!(ready_id(heard(memory, id, text)), id);
    assert_eq!(finish(memory, id), Next::Nothing);
    fresh
}
pub fn definition_at(path: &std::path::Path) -> MemoryDefinition {
    MemoryDefinition {
        path: path.to_path_buf(),
    }
}
pub type JobView = std::collections::BTreeMap<String, State>;
// How Listener's store keeps its one record in the Matrix engine, written out here on its own
// so that a fixture can build a store by hand: the kernel schema, the table, the family, its
// schema label and the key. A change to any of them is a change of the store's format.
pub const KERNEL_SCHEMA: u32 = 2;
pub const STATE_TABLE: &str = "listener_state_v1";
pub const STATE_FAMILY: &str = "listener-state";
// Matrix format 4, since Listener 1.5.0: the retranscription delivery in the configuration and the
// nothing-heard failure with its words. Listener 1.4.x kept format 3, `listener-state-v3` (the level
// interval in each recording settings), Listener 1.3.x format 2, `listener-state-v2` (typed
// failures, and the Wording in the configuration), and Listener 1.2.x format 1,
// `listener-state-v1`; an open upgrades any of them.
pub const STATE_SCHEMA: &str = "listener-state-v4";
pub const STATE_KEY: &str = "state";
pub fn family() -> TableDescriptor<listener_memory::state::Record> {
    TableDescriptor::new(
        TableName::new(STATE_TABLE),
        FamilyName::new(STATE_FAMILY),
        SchemaHash::for_label(STATE_SCHEMA),
    )
}
// The engine opened at a path with the family declared and registered, at the kernel schema.
pub fn forged_engine(
    path: &std::path::Path,
    version: u32,
) -> matrix_engine::Result<(Engine, TableReference<listener_memory::state::Record>)> {
    let mut engine =
        Engine::open(EngineOpen::new(path, SchemaVersion::new(version)).with_family(&family()))?;
    let table = engine.register_table(family())?;
    Ok((engine, table))
}
pub fn engine_record(
    engine: &Engine,
    table: TableReference<listener_memory::state::Record>,
) -> matrix_engine::Result<Option<listener_memory::state::Record>> {
    let snapshot = engine.match_records(QueryPlan::key(table, RecordKey::new(STATE_KEY)))?;
    Ok(snapshot.records().first().cloned())
}
pub fn standing(memory: &listener_memory::Memory) -> std::collections::BTreeMap<String, State> {
    let Output::Standing(jobs) = observe(memory, Input::Pending, 0) else {
        panic!("pending jobs expected")
    };
    let map: std::collections::BTreeMap<_, _> = jobs
        .iter()
        .map(|job| (job.job_id.0.clone(), job.state.clone()))
        .collect();
    assert_eq!(map.len(), jobs.len(), "a job listed twice: {jobs:?}");
    map
}
