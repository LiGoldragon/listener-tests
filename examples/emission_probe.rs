use listener_emission::{Emission, Listen_Data, Listening_Data, Outcome};
use listener_library::*;
use nexus_serving::{EmissionLane, Emitting, Unobserved};
use std::{path::PathBuf, process::ExitCode, time::Duration};

fn value(name: &str) -> String {
    std::env::var(name).unwrap_or_else(|_| panic!("{name} must be set"))
}

fn main() -> ExitCode {
    let directory = Directory(value("LIVE_DIRECTORY"));
    let job_id = JobId(value("JOB_ID"));
    let seconds = value("TIMEOUT_SECONDS").parse::<i64>().expect("timeout");
    let shortest = value("SHORTEST_MILLISECONDS")
        .parse::<i64>()
        .expect("shortest");
    // The translator's public socket, `<runtime>/listener-translator.sock`: the lane writes the
    // emission whole within the timeout, then reads the answer within it, each frame within the
    // capacity (bytes).
    let lane = EmissionLane::from(PathBuf::from(value("EMISSION_SOCKET")));
    let timeout = Duration::from_secs(
        value("EMISSION_TIMEOUT_SECONDS")
            .parse()
            .expect("emission timeout"),
    );
    let capacity = value("EMISSION_FRAME_CAPACITY")
        .parse::<usize>()
        .expect("emission frame capacity");
    let outcome: Result<Outcome, Unobserved> = lane.emit(
        &Emission::Listen(Listen_Data {
            program: Program(value("SECRET_PROGRAM")),
            live_location: LiveLocation { directory, job_id },
            live_format: LiveFormat {
                sample_rate: SampleRate(48_000),
                channels: Channels::Mono,
            },
            backend: Backend {
                backend_name: BackendName("fixture-live".into()),
                protocol: Protocol::OpenAiRealtimeTranscription(Streaming {
                    sample_rate: SampleRate(24_000),
                    chunk: Chunk(Milliseconds(100)),
                    shortest: Shortest(Milliseconds(shortest)),
                }),
                service_address: ServiceAddress(value("SERVICE_ADDRESS")),
                model_name: ModelName("configured-model".into()),
                secret_entry: SecretEntry("fixture-key".into()),
                language: Language("en".into()),
                instruction: Instruction("Keep every restart.".into()),
                timeout: Timeout(Seconds(seconds)),
            },
            term_vector: vec![Term("Criome".into()), Term("Listener".into())],
            segmenting: Segmenting {
                quiet: Quiet(Decibels(-50)),
                pause: Pause(Milliseconds(300)),
                longest: Longest(Seconds(10)),
                joiner: Joiner(Text(" | ".into())),
            },
            stall: Stall(Seconds(1)),
            reopenings: Reopenings(2),
            sample_position_option: None,
        }),
        timeout,
        capacity,
    );
    match outcome {
        Ok(Outcome::Listening(Listening_Data::Heard(heard))) => {
            println!("HEARD\t{}", heard.text.0);
            ExitCode::SUCCESS
        }
        Ok(Outcome::Listening(Listening_Data::Failure(failure))) => {
            // The failure is typed since Listener 1.3.0: it prints as its arm, with no words of its own.
            println!("FAILURE\t{failure:?}");
            ExitCode::from(3)
        }
        Ok(Outcome::Listening(Listening_Data::Partial(partial))) => {
            println!("PARTIAL\t{partial:?}");
            ExitCode::from(6)
        }
        Ok(other) => {
            println!("WRONG\t{other:?}");
            ExitCode::from(4)
        }
        Err(error) => {
            println!("UNOBSERVED\t{error:?}");
            ExitCode::from(5)
        }
    }
}
