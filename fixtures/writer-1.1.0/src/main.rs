//! Writes a Listener 1.1.0 store: `<path>` is the file `listener.memory`.
//! Built against listener-memory 44d56b9 (Listener 1.1.0) and its pins, it makes
//! the file exactly as 1.1.0 does: through `MemoryDefinition::create` and
//! `execute`. The content: two jobs, `kept` (interrupted, then heard with three
//! tries, `Unanswered` among them) and `imported`, and a delivery claim.
use std::path::Path;
fn old_configuration() -> old_library::Configuration {
    use old_library as old;
    old::Configuration {
        backend_vector: vec![old::Backend {
            backend_name: old::BackendName("realtime".into()),
            protocol: old::Protocol::OpenAiRealtimeTranscription(old::Streaming {
                sample_rate: old::SampleRate(24000),
                chunk: old::Chunk(old::Milliseconds(100)),
                shortest: old::Shortest(old::Milliseconds(100)),
            }),
            service_address: old::ServiceAddress("wss://realtime.invalid".into()),
            model_name: old::ModelName("m".into()),
            secret_entry: old::SecretEntry("k".into()),
            language: old::Language("en".into()),
            instruction: old::Instruction("verbatim".into()),
            timeout: old::Timeout(old::Seconds(13)),
        }],
        order: old::Order(vec![old::BackendName("realtime".into())]),
        delivery: old::Delivery::Kept,
        sequence: old::Sequence::AsRecorded,
        audio_kept: old::AudioKept(old::Retention::Forever),
        text_kept: old::TextKept(old::Retention::Forever),
        term_vector: vec![old::Term("Listener".into())],
        kilobits: old::Kilobits(24),
        source: old::Source::Named(old::SourceName("fixture.monitor".into())),
        history_length: old::HistoryLength(20),
        paste_program: old::PasteProgram(old::Program("/p".into())),
        copy_program: old::CopyProgram(old::Program("/c".into())),
        secret_program: old::SecretProgram(old::Program("/s".into())),
        audio_directory: old::AudioDirectory(old::Directory("/a".into())),
        live_directory: old::LiveDirectory(old::Directory("/l".into())),
        segmenting: old::Segmenting {
            quiet: old::Quiet(old::Decibels(-50)),
            pause: old::Pause(old::Milliseconds(600)),
            longest: old::Longest(old::Seconds(30)),
            joiner: old::Joiner(old::Text(" ".into())),
        },
        stall: old::Stall(old::Seconds(5)),
        reopenings: old::Reopenings(3),
        start_deadline: old::StartDeadline(old::Seconds(2)),
        desktop_deadline: old::DesktopDeadline(old::Seconds(5)),
        budget: old::Budget(old_translator::DatomReadingBudget {
            reading_steps: old_translator::ReadingSteps(1024),
            reading_depth: old_translator::ReadingDepth(64),
        }),
        recording_settings: old::RecordingSettings {
            pulse_server: old::PulseServer::Default,
            pulse_application_name: old::PulseApplicationName("fixture".into()),
            sample_rate: old::SampleRate(48000),
            channels: old::Channels::Mono,
            capture_fragment_bytes: old::CaptureFragmentBytes(3840),
            capture_buffer_bytes: old::CaptureBufferBytes(15360),
            pending_pcm_frames: old::PendingPcmFrames(9600),
            opus_frame_duration: old::OpusFrameDuration::TwentyMilliseconds,
            opus_application: old::OpusApplication::Voice,
            bitrate_control: old::BitrateControl::Variable,
            encoding_complexity: old::EncodingComplexity(5),
            audio_signal: old::AudioSignal::Voice,
            audio_bandwidth: old::AudioBandwidth::Fullband,
            discontinuous_transmission: old::DiscontinuousTransmission::Disabled,
            forward_error_correction: old::ForwardErrorCorrection::Disabled,
            expected_packet_loss: old::ExpectedPacketLoss(0),
            page_packets: old::PagePackets(1),
            audio_durability: old::AudioDurability::SyncEachPage,
            gap_handling: old::GapHandling::Interrupt,
        },
    }
}

fn write_1_1_0_store(path: &Path) -> old_memory::state::Record {
    use old_library as old;
    use old_memory::operations as op;
    use old_memory::{CreatingMemory as _, ExecutingMemory as _, InspectingMemory as _};
    let memory = old_memory::MemoryDefinition {
        path: path.to_owned(),
        table_name: "listener",
        record_key: "state".into(),
    }
    .create(old_configuration())
    .unwrap();
    let run = |input, moment, id: Option<&str>| {
        memory
            .execute(op::Execution {
                input,
                moment: old::Moment(moment),
                job_id_option: id.map(|x| old::JobId(x.into())),
            })
            .unwrap()
    };
    run(
        op::Input::Turn(old::Options {
            delivery_option: None,
            backend_name_vector_option: None,
        }),
        100,
        Some("kept"),
    );
    run(op::Input::Interrupt(old::JobId("kept".into())), 101, None);
    let tries = vec![
        old::Try {
            backend_name: old::BackendName("realtime".into()),
            failing: old::Failing::Unobserved(old_nexus::Unobserved::Unanswered),
        },
        old::Try {
            backend_name: old::BackendName("realtime".into()),
            failing: old::Failing::Unobserved(old_nexus::Unobserved::Unsubmitted),
        },
        old::Try {
            backend_name: old::BackendName("realtime".into()),
            failing: old::Failing::Failure(old::Failure("closed".into())),
        },
    ];
    run(
        op::Input::Record(op::Record_Data {
            job_id: old::JobId("kept".into()),
            hearing: old::Hearing::Heard(old::Heard_Data {
                transcript: old::Transcript {
                    backend_name: old::BackendName("file".into()),
                    provider_id_option: Some(old::ProviderId("provider-1".into())),
                    text: old::Text("kept text".into()),
                },
                try_vector: tries,
            }),
        }),
        102,
        None,
    );
    run(
        op::Input::Import(op::Import_Data {
            moment: old::Moment(90),
            text: old::Text("imported text".into()),
        }),
        103,
        Some("imported"),
    );
    memory.inspect().unwrap()
}

fn main() {
    let path = std::env::args().nth(1).unwrap();
    let record = write_1_1_0_store(Path::new(&path));
    let tries = &record
        .job_vector
        .iter()
        .find(|j| j.job_id.0 == "kept")
        .unwrap()
        .try_vector;
    println!("WRITER 1.1.0 tries written: {tries:?}");
    println!(
        "WRITER delivery claim: {:?}; jobs {}",
        record.delivery_claim,
        record.job_vector.len()
    );
}
