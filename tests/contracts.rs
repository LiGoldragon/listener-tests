//! The two contracts as they are spelled and as they cross a socket.
use listener_library::*;
use signal::Frame;

fn archived<T>(value: &T)
where
    T: PartialEq
        + std::fmt::Debug
        + rkyv::Archive
        + for<'a> rkyv::Serialize<
            rkyv::api::high::HighSerializer<
                rkyv::util::AlignedVec,
                rkyv::ser::allocator::ArenaHandle<'a>,
                rkyv::rancor::Error,
            >,
        >,
    T::Archived: for<'a> rkyv::bytecheck::CheckBytes<rkyv::api::high::HighValidator<'a, rkyv::rancor::Error>>
        + rkyv::Deserialize<T, rkyv::api::high::HighDeserializer<rkyv::rancor::Error>>,
{
    let bytes = rkyv::to_bytes::<rkyv::rancor::Error>(value).unwrap();
    assert_eq!(
        &rkyv::from_bytes::<T, rkyv::rancor::Error>(&bytes).unwrap(),
        value
    );
    assert!(rkyv::from_bytes::<T, rkyv::rancor::Error>(&bytes[..bytes.len() / 2]).is_err());
}

fn job(state: State) -> JobState {
    JobState {
        job_id: JobId("a1".into()),
        state,
    }
}

fn answers() -> Vec<(&'static str, signal_listener::Output)> {
    use signal_listener::*;
    let handed = |handing| Handed {
        text: Text("two words".into()),
        handing,
    };
    vec![
        (
            "Begun.JobId.a1",
            Output::Begun(Beginning::JobId(JobId("a1".into()))),
        ),
        ("Ended.Unchanged", Output::Ended(Ending::Unchanged)),
        (
            "Recalled.{ «two words» Pasted }",
            Output::Recalled(handed(Handing::Pasted)),
        ),
        (
            "Recalled.{ «two words» NotPasted.PasteCallEnd.PasteExit.FocusMoved }",
            Output::Recalled(handed(Handing::NotPasted(NotPasted::PasteCallEnd(
                PasteCallEnd::PasteExit(PasteExit::FocusMoved),
            )))),
        ),
        (
            "Retranscribed.Untranscribed.[ { speech Failure.NothingHeard } ]",
            Output::Retranscribed(Retranscription::Untranscribed(vec![Try {
                backend_name: BackendName("speech".into()),
                failing: Failing::Failure(Failure::NothingHeard),
            }])),
        ),
        (
            "Refused.JobState.{ a1 Recording }",
            Output::Refused(Refused_Data::JobState(job(State::Recording))),
        ),
        (
            "Subscribed.Opened.[ { a1 Waiting } ]",
            Output::Subscribed(Frame::Opened(vec![job(State::Waiting)])),
        ),
        (
            "Subscribed.Changed.Forgotten.a1",
            Output::Subscribed(Frame::Changed(JobChange::Forgotten(JobId("a1".into())))),
        ),
        (
            "Level.Changed.420",
            Output::Level(Frame::Changed(Level(420))),
        ),
    ]
}

fn settings() -> Vec<(&'static str, meta_signal_listener::Input)> {
    use meta_signal_listener::*;
    vec![
        ("Configuration", Input::Configuration),
        (
            "Configure.Kilobits.32",
            Input::Configure(Set::Kilobits(Kilobits(32))),
        ),
        (
            "Configure.Order.[ speech other ]",
            Input::Configure(Set::Order(vec![
                BackendName("speech".into()),
                BackendName("other".into()),
            ])),
        ),
        (
            "Configure.RetranscriptionDelivery.Copied",
            Input::Configure(Set::RetranscriptionDelivery(RetranscriptionDelivery(
                Delivery::Copied,
            ))),
        ),
        (
            "Remember.{ 7 «two words» }",
            Input::Remember(Remember_Data {
                moment: Moment(7),
                text: Text("two words".into()),
            }),
        ),
    ]
}

#[test]
fn what_crosses_a_socket_is_read_as_it_was_written_and_half_of_it_is_refused() {
    answers().iter().for_each(|(_, answer)| archived(answer));
    settings().iter().for_each(|(_, asked)| archived(asked));
}

#[cfg(feature = "datom")]
#[test]
fn both_contracts_are_spelled_by_their_names() {
    use datom_codec::{Actualizing, Budget, Composing, Potential};
    fn read<T: Composing>(text: &str) -> Result<T, datom_codec::Error> {
        Potential::<T>::from(text).actualize(&mut Budget {
            remaining: 1024,
            reader: 4096.try_into().unwrap(),
            depth: 0,
            maximum_depth: 64,
        })
    }
    for (text, answer) in answers() {
        assert_eq!(read::<signal_listener::Output>(text).unwrap(), answer);
    }
    for (text, asked) in settings() {
        assert_eq!(read::<meta_signal_listener::Input>(text).unwrap(), asked);
    }
    assert!(read::<signal_listener::Input>("Toggle").is_err());
}
