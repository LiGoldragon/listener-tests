//! Refuse capture unless the actual typed Configuration addresses this test's graph.
use datom_codec::{Actualizing, Budget, Potential};
use listener_library::{PulseServer, Source};
use std::{env, io::Read, process::ExitCode};

fn verify() -> Result<(), &'static str> {
    let expected = env::args().nth(1).ok_or("missing private socket")?;
    let mut input = String::new();
    std::io::stdin()
        .read_to_string(&mut input)
        .map_err(|_| "configuration unreadable")?;
    let size = input.len().max(1);
    let reply = Potential::<meta_signal_listener::Output>::from(input.trim())
        .actualize(&mut Budget {
            remaining: size.try_into().map_err(|_| "invalid configuration size")?,
            reader: size.try_into().map_err(|_| "invalid configuration size")?,
            depth: 0,
            maximum_depth: 64,
        })
        .map_err(|_| "configuration did not decode against the pinned meta contract")?;
    let meta_signal_listener::Output::Configuration(configuration) = reply else {
        return Err("configuration was not returned");
    };
    match (
        configuration.source,
        configuration.recording_settings.pulse_server,
    ) {
        (Source::Default, _) | (_, PulseServer::Default) => {
            Err("Default source/server is forbidden")
        }
        (Source::SourceName(_), PulseServer::AudioServerAddress(server))
            if server.0 != expected =>
        {
            Err("Pulse server is not the private PipeWire Pulse socket")
        }
        (Source::SourceName(source), _)
            if matches!(source.0.as_str(), "fixture.monitor" | "no-such-source") =>
        {
            Ok(())
        }
        _ => Err("source is neither the fixture nor its missing-source probe"),
    }
}

fn main() -> ExitCode {
    match verify() {
        Ok(()) => ExitCode::SUCCESS,
        Err(reason) => {
            eprintln!("{reason}");
            ExitCode::FAILURE
        }
    }
}
