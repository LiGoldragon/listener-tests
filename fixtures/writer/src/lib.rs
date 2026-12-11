#![forbid(unsafe_code)]

// The schema-1 writer is deliberately the published pre-realtime crate, not a copy of the
// migration's private types. This makes the migration test independent of its reader.
fn legacy_configuration() -> listener_library::Configuration {
    use listener_library as old;
    old::Configuration {
        backend_vector: vec![
            old::Backend {
                backend_name: old::BackendName("file".into()),
                protocol: old::Protocol::OpenAiTranscription,
                service_address: old::ServiceAddress("https://file.invalid".into()),
                model_name: old::ModelName("file-model".into()),
                secret_entry: old::SecretEntry("old/file".into()),
                language: old::Language("en".into()),
                instruction: old::Instruction("raw".into()),
                timeout: old::Timeout(old::Seconds(11)),
            },
            old::Backend {
                backend_name: old::BackendName("gemini".into()),
                protocol: old::Protocol::Gemini,
                service_address: old::ServiceAddress("https://gemini.invalid".into()),
                model_name: old::ModelName("gemini-model".into()),
                secret_entry: old::SecretEntry("old/gemini".into()),
                language: old::Language("es".into()),
                instruction: old::Instruction("whole".into()),
                timeout: old::Timeout(old::Seconds(12)),
            },
            old::Backend {
                backend_name: old::BackendName("realtime".into()),
                protocol: old::Protocol::OpenAiRealtimeTranscription,
                service_address: old::ServiceAddress("wss://realtime.invalid".into()),
                model_name: old::ModelName("realtime-model".into()),
                secret_entry: old::SecretEntry("old/realtime".into()),
                language: old::Language("en".into()),
                instruction: old::Instruction("verbatim".into()),
                timeout: old::Timeout(old::Seconds(13)),
            },
        ],
        order: old::Order(vec![
            old::BackendName("realtime".into()),
            old::BackendName("file".into()),
        ]),
        delivery: old::Delivery::Pasted,
        sequence: old::Sequence::AsRecorded,
        audio_kept: old::AudioKept(old::Retention::Forever),
        text_kept: old::TextKept(old::Retention::Forever),
        term_vector: vec![old::Term("Listener".into())],
        kilobits: old::Kilobits(32),
        source: old::Source::Named(old::SourceName("fixture.monitor".into())),
        history_length: old::HistoryLength(23),
        paste_program: old::PasteProgram(old::Program("/old/paste".into())),
        copy_program: old::CopyProgram(old::Program("/old/copy".into())),
        secret_program: old::SecretProgram(old::Program("/old/secret".into())),
        audio_directory: old::AudioDirectory(old::Directory("/old/audio".into())),
        budget: old::Budget(translator::DatomReadingBudget {
            reading_steps: translator::ReadingSteps(1024),
            reading_depth: translator::ReadingDepth(64),
        }),
        recording_settings: old::RecordingSettings {
            pulse_server: old::PulseServer::Named(old::AudioServerAddress(
                "unix:/fixture/s".into(),
            )),
            pulse_application_name: old::PulseApplicationName("old-listener".into()),
            sample_rate: old::SampleRate(48000),
            channels: old::Channels::Mono,
            capture_fragment_bytes: old::CaptureFragmentBytes(3840),
            capture_buffer_bytes: old::CaptureBufferBytes(15360),
            pending_pcm_frames: old::PendingPcmFrames(8),
            opus_frame_duration: old::OpusFrameDuration::TwentyMilliseconds,
            opus_application: old::OpusApplication::Voice,
            bitrate_control: old::BitrateControl::Variable,
            encoding_complexity: old::EncodingComplexity(5),
            audio_signal: old::AudioSignal::Voice,
            audio_bandwidth: old::AudioBandwidth::Automatic,
            discontinuous_transmission: old::DiscontinuousTransmission::Disabled,
            forward_error_correction: old::ForwardErrorCorrection::Disabled,
            expected_packet_loss: old::ExpectedPacketLoss(0),
            page_packets: old::PagePackets(2),
            audio_durability: old::AudioDurability::SyncEachPage,
            gap_handling: old::GapHandling::Interrupt,
        },
    }
}

/// Writes the two historical jobs and a delivery claim, then closes the store.
pub fn write_store(path: &std::path::Path, table_name: &'static str, key: &str) {
    use listener_library as old;
    use listener_memory::operations as op;
    use listener_memory::{CreatingMemory as _, ExecutingMemory as _, InspectingMemory as _};
    let legacy = listener_memory::MemoryDefinition {
        path: path.to_owned(),
        table_name,
        record_key: key.into(),
    }
    .create(legacy_configuration())
    .unwrap();
    let run = |input, moment, id: Option<&str>| {
        legacy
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
    let attempt = old::Try {
        backend_name: old::BackendName("realtime".into()),
        failing: old::Failing::Failure(old::Failure("closed".into())),
    };
    run(
        op::Input::Record(op::Record_Data {
            job_id: old::JobId("kept".into()),
            hearing: old::Hearing::Heard(old::Heard_Data {
                transcript: old::Transcript {
                    backend_name: old::BackendName("file".into()),
                    provider_id_option: Some(old::ProviderId("provider-1".into())),
                    text: old::Text("kept text".into()),
                },
                try_vector: vec![attempt],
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
    let before = legacy.inspect().unwrap();
    assert_eq!(before.delivery_claim.0, Some(old::JobId("kept".into())));
    drop(legacy);
}

/// A kernel store stamped with a schema Listener does not know: `version` 3 is one later than
/// the 1.1.0 store's. It holds no table.
pub fn write_future_store(path: &std::path::Path, version: u32) {
    drop(
        memory::Memory::open_with_schema(
            path,
            &memory::Schema {
                version: memory::SchemaVersion::new(version),
            },
        )
        .unwrap(),
    );
}

/// A kernel store at the schema 1.1.0 stamps whose `state` row in the table `listener` is not a
/// Listener record.
pub fn write_malformed_store(path: &std::path::Path) {
    let kernel = memory::Memory::open_with_schema(
        path,
        &memory::Schema {
            version: memory::SchemaVersion::new(2),
        },
    )
    .unwrap();
    let table: memory::Table<&str, String> = memory::Table::new("listener");
    kernel
        .write(|transaction| table.insert(transaction, "state", &"not a Listener Record".into()))
        .unwrap();
}
