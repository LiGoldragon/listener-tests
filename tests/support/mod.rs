//! The settings of a test's store, and the few steps most tests take.
use listener_library::*;
use listener_memory::{CreatingMemory, Memory, MemoryDefinition, operations::*};
use std::path::Path;

pub fn configuration(sequence: Sequence) -> Configuration {
    Configuration {
        backend_vector: vec![backend("speech")],
        order: Order(vec![BackendName("speech".into())]),
        delivery: Delivery::Pasted,
        retranscription_delivery: RetranscriptionDelivery(Delivery::Copied),
        sequence,
        audio_kept: AudioKept(Retention::Forever),
        text_kept: TextKept(Retention::Forever),
        term_vector: Vec::new(),
        kilobits: Kilobits(24),
        source: Source::SourceName(SourceName("fixture.monitor".into())),
        history_length: HistoryLength(20),
        audio_directory: AudioDirectory(Directory("/fixture/audio".into())),
        stall: Stall(Seconds(5)),
        start_deadline: StartDeadline(Seconds(2)),
        desktop_deadline: DesktopDeadline(Seconds(5)),
        publication_capacity: PublicationCapacity(16),
        recording_settings: RecordingSettings {
            pulse_server: PulseServer::AudioServerAddress(AudioServerAddress(
                "unix:/fixture/pulse".into(),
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
    }
}

pub fn backend(name: &str) -> Backend {
    Backend {
        backend_name: BackendName(name.into()),
        protocol: Protocol::OpenAiTranscription,
        service_address: ServiceAddress("https://fixture.invalid".into()),
        model_name: ModelName("model".into()),
        secret_entry: SecretEntry("fixture/key".into()),
        language: Language("en".into()),
        instruction: Instruction("transcribe".into()),
        timeout: Timeout(Seconds(30)),
    }
}

/// The store of a test's own directory.
pub fn store(directory: &Path) -> MemoryDefinition {
    MemoryDefinition {
        path: directory.join("listener.matrix"),
    }
}

pub fn create(directory: &Path, sequence: Sequence) -> Memory {
    store(directory).create(configuration(sequence)).unwrap()
}

pub fn execution(input: Input, moment: i64, id: Option<&str>) -> Execution {
    Execution {
        input,
        moment: Moment(moment),
        job_id_option: id.map(|id| JobId(id.into())),
    }
}

pub fn import(id: &str, moment: i64, text: &str) -> Execution {
    execution(
        Input::Import(Import_Data {
            moment: Moment(moment),
            text: Text(text.into()),
        }),
        moment,
        Some(id),
    )
}
