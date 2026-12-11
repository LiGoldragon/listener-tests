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
        },
    }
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
        Input::Turn(Options {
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
    let Output::Turning(Turning::Fresh(fresh)) = result.output else {
        panic!("fresh recording expected")
    };
    assert_eq!(fresh.audio_location.job_id, JobId(id.into()));
    fresh
}
pub fn stop(memory: &listener_memory::Memory, id: &str) {
    assert_eq!(
        execute(
            memory,
            Input::Turn(Options {
                delivery_option: None,
                backend_name_vector_option: None
            }),
            0,
            None
        )
        .output,
        Output::Turning(Turning::Running(JobId(id.into())))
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
pub const STATE_SCHEMA: &str = "listener-state-v1";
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
