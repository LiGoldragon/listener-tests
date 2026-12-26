//! What the Listener's memory keeps and answers, asked through its one operation.
use listener_library::*;
use listener_memory::{
    CreatingMemory, Error, ExecutingMemory, InspectingMemory, Memory, OpeningMemory, operations::*,
    state::Audio,
};
use meta_signal_listener::Set;
use signal_listener::JobChange;
use std::{collections::BTreeMap, fs, sync::Arc, thread};
use tempfile::TempDir;

mod support;
use support::*;

const DAY: i64 = 86_400;

/// A store in a directory of its own, and what is asked of it, moment by moment.
struct Fixture {
    memory: Option<Memory>,
    directory: TempDir,
    moment: i64,
}

impl Fixture {
    fn new(sequence: Sequence) -> Self {
        let directory = TempDir::new().unwrap();
        Self {
            memory: Some(create(directory.path(), sequence)),
            directory,
            moment: 0,
        }
    }
    fn memory(&self) -> &Memory {
        self.memory.as_ref().unwrap()
    }
    fn reopen(&mut self) {
        self.memory = None;
        self.memory = Some(store(self.directory.path()).open().unwrap());
    }
    fn ask(&self, input: Input) -> Output {
        execute(self.memory(), input, self.moment, None).output
    }
    fn set(&self, set: Set) {
        assert_eq!(
            self.ask(Input::Apply(set.clone())),
            Output::Applying(Applying::Set(set))
        );
    }
    fn begin(&mut self, id: &str) -> Fresh_Data {
        self.moment += 1;
        let options = Options {
            delivery_option: None,
            backend_name_vector_option: None,
        };
        self.begin_with(id, options)
    }
    fn begin_with(&self, id: &str, options: Options) -> Fresh_Data {
        match execute(self.memory(), Input::Admit(options), self.moment, Some(id)).output {
            Output::Admitting(Admitting::Fresh(fresh)) => fresh,
            other => panic!("{other:?}"),
        }
    }
    fn end(&self, id: &str) {
        assert_eq!(
            self.ask(Input::Seal),
            Output::Sealing(Sealing::JobId(job_id(id)))
        );
    }
    fn heard(&self, id: &str, text: &str) -> Option<String> {
        self.next(Input::Record(Record_Data {
            job_id: job_id(id),
            hearing: Hearing::Transcript(Transcript {
                backend_name: BackendName("speech".into()),
                text: Text(text.into()),
            }),
        }))
    }
    fn exhausted(&self, id: &str) -> Option<String> {
        self.next(Input::Record(Record_Data {
            job_id: job_id(id),
            hearing: Hearing::Exhausted(vec![Try {
                backend_name: BackendName("speech".into()),
                failing: Failing::Failure(Failure::NothingHeard),
            }]),
        }))
    }
    fn finish(&self, id: &str) -> Option<String> {
        self.next(Input::Finish(job_id(id)))
    }
    /// The text that is to be handed next.
    fn next(&self, input: Input) -> Option<String> {
        match self.ask(input) {
            Output::Next(Next::Ready(ready)) => Some(ready.job_id.0),
            Output::Next(Next::Nothing) => None,
            other => panic!("{other:?}"),
        }
    }
    /// One dictation, from its beginning to its text handed.
    fn dictate(&mut self, id: &str, text: &str) -> Fresh_Data {
        let fresh = self.begin(id);
        self.end(id);
        assert_eq!(self.heard(id, text).as_deref(), Some(id));
        assert_eq!(self.finish(id), None);
        fresh
    }
    fn states(&self) -> BTreeMap<String, State> {
        let record = self.memory().inspect().unwrap();
        (record.job_vector.into_iter())
            .map(|job| (job.job_id.0, job.state))
            .collect()
    }
    fn delivery(&self, id: &str) -> Delivery {
        let record = self.memory().inspect().unwrap();
        (record.job_vector.into_iter())
            .find(|job| job.job_id.0 == id)
            .unwrap()
            .delivery
    }
    fn requeue(&self, id: &str) -> Requeueing {
        match self.ask(Input::Requeue(job_id(id))) {
            Output::Requeueing(requeueing) => requeueing,
            other => panic!("{other:?}"),
        }
    }
    /// The texts of the history, newest first.
    fn history(&self) -> Vec<String> {
        match self.ask(Input::Recollect) {
            Output::Recollected(history) => history.into_iter().map(|past| past.text.0).collect(),
            other => panic!("{other:?}"),
        }
    }
    fn last(&self) -> Option<String> {
        match self.ask(Input::Last) {
            Output::Lasting(Lasting::Ready(ready)) => Some(ready.text.0),
            Output::Lasting(Lasting::NothingKept) => None,
            other => panic!("{other:?}"),
        }
    }
}

fn execute(memory: &Memory, input: Input, moment: i64, id: Option<&str>) -> Committed {
    memory.execute(execution(input, moment, id)).unwrap()
}

fn job_id(id: &str) -> JobId {
    JobId(id.into())
}

fn states<const N: usize>(states: [(&str, State); N]) -> BTreeMap<String, State> {
    BTreeMap::from(states.map(|(id, state)| (id.to_string(), state)))
}

#[test]
fn a_store_is_opened_as_it_was_left_and_one_opens_it_at_a_time() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    fixture.dictate("one", "one");
    fixture.memory().execute(import("old", 0, "old")).unwrap();
    fixture.set(Set::Kilobits(Kilobits(40)));
    let left = fixture.memory().inspect().unwrap();
    assert!(matches!(
        store(fixture.directory.path()).open(),
        Err(Error::StoreHeld)
    ));
    fixture.reopen();
    assert_eq!(fixture.memory().inspect().unwrap(), left);

    let other = TempDir::new().unwrap();
    assert!(matches!(
        store(other.path()).open(),
        Err(Error::MissingStore)
    ));
    let foreign = other.path().join("listener.matrix");
    fs::write(&foreign, "not a store").unwrap();
    assert!(store(other.path()).open().is_err());
    assert!(matches!(
        store(other.path()).create(configuration(Sequence::AsReady)),
        Err(Error::StoreAlreadyExists)
    ));
    assert_eq!(fs::read(&foreign).unwrap(), b"not a store");
}

#[test]
fn calls_at_the_same_instant_are_all_kept() {
    let fixture = Fixture::new(Sequence::AsReady);
    let memory = Arc::new(fixture.memory.unwrap());
    let threads: Vec<_> = (0..8)
        .map(|n| {
            let memory = memory.clone();
            thread::spawn(move || memory.execute(import(&n.to_string(), n, "text")).unwrap())
        })
        .collect();
    threads
        .into_iter()
        .for_each(|thread| drop(thread.join().unwrap()));
    assert_eq!(memory.inspect().unwrap().job_vector.len(), 8);
}

#[test]
fn texts_are_handed_one_at_a_time_as_recorded_or_as_ready() {
    for (sequence, as_heard) in [(Sequence::AsReady, true), (Sequence::AsRecorded, false)] {
        let mut fixture = Fixture::new(sequence);
        for id in ["first", "second", "third"] {
            fixture.begin(id);
            fixture.end(id);
        }
        let handed = fixture.heard("second", "two");
        assert_eq!(handed.as_deref(), as_heard.then_some("second"));
        // One that no backend heard is not waited for.
        let handed = fixture.exhausted("first");
        assert_eq!(handed.as_deref(), (!as_heard).then_some("second"));
        assert_eq!(fixture.heard("third", "three"), None);
        assert_eq!(fixture.finish("second").as_deref(), Some("third"));
        assert_eq!(fixture.finish("third"), None);
        assert_eq!(
            fixture.states(),
            states([
                ("first", State::Failed),
                ("second", State::Delivered),
                ("third", State::Delivered),
            ])
        );
        let twice = execution(Input::Finish(job_id("third")), 9, None);
        assert!(matches!(
            fixture.memory().execute(twice),
            Err(Error::WrongState(_))
        ));
    }
}

#[test]
fn one_records_at_a_time_and_an_end_is_of_the_one_that_records() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    assert_eq!(fixture.ask(Input::Seal), Output::Sealing(Sealing::Idle));
    assert_eq!(
        fixture.ask(Input::Drop),
        Output::Dropping(Dropping::NothingRecording)
    );
    fixture.begin("one");
    let again = Input::Admit(Options {
        delivery_option: None,
        backend_name_vector_option: None,
    });
    assert_eq!(fixture.ask(again), Output::Admitting(Admitting::Running));
    fixture.end("one");
    fixture.begin("two");
    // The end of a recording that is over is not the end of the one that runs.
    assert_eq!(
        fixture.ask(Input::Interrupt(job_id("one"))),
        Output::Interrupting(Interrupting::NothingRecording)
    );
    assert_eq!(
        fixture.ask(Input::Drop),
        Output::Dropping(Dropping::JobId(job_id("two")))
    );
    fixture.begin("three");
    fixture.ask(Input::AbortStart(job_id("three")));
    assert_eq!(
        fixture.states(),
        states([("one", State::Transcribing), ("two", State::Cancelled)])
    );
}

#[test]
fn a_recording_begins_with_what_is_set_or_asked_and_keeps_it() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    fixture.set(Set::Backend(backend("other")));
    let begun = fixture.begin("plain");
    fixture.end("plain");
    fixture.set(Set::Delivery(Delivery::Kept));
    fixture.set(Set::Kilobits(Kilobits(64)));
    fixture.set(Set::AudioDirectory(AudioDirectory(Directory(
        "/fixture/after".into(),
    ))));
    let asked = Options {
        delivery_option: Some(Delivery::Copied),
        backend_name_vector_option: Some(vec![BackendName("other".into())]),
    };
    let custom = fixture.begin_with("custom", asked);
    assert_eq!(begun.kilobits, Kilobits(24));
    assert_eq!(begun.audio_location.directory.0, "/fixture/audio");
    assert_eq!(custom.kilobits, Kilobits(64));
    assert_eq!(custom.audio_location.directory.0, "/fixture/after");
    let record = fixture.memory().inspect().unwrap();
    let [plain, custom] = &record.job_vector[..] else {
        panic!("{record:?}")
    };
    assert_eq!(plain.delivery, Delivery::Pasted);
    assert_eq!(plain.backend_name_vector[0].0, "speech");
    assert_eq!(custom.delivery, Delivery::Copied);
    assert_eq!(custom.backend_name_vector[0].0, "other");

    fixture.end("custom");
    let named = |name: &[&str]| {
        Input::Admit(Options {
            delivery_option: None,
            backend_name_vector_option: Some(
                name.iter()
                    .map(|name| BackendName((*name).into()))
                    .collect(),
            ),
        })
    };
    assert_eq!(
        fixture.ask(named(&["speech", "nobody"])),
        Output::Admitting(Admitting::UnknownBackend(UnknownBackend(BackendName(
            "nobody".into()
        ))))
    );
    assert_eq!(
        fixture.ask(named(&[])),
        Output::Admitting(Admitting::NoBackend)
    );
}

#[test]
fn what_was_stopped_is_heard_and_copied_and_what_was_being_handed_is_not_handed_again() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    for id in ["handing", "waiting", "hearing"] {
        fixture.begin(id);
        fixture.end(id);
    }
    fixture.begin("recording");
    assert_eq!(fixture.heard("handing", "a").as_deref(), Some("handing"));
    assert_eq!(fixture.heard("waiting", "b"), None);
    fixture.reopen();
    let Output::Recovered(recovery) = fixture.ask(Input::Recover) else {
        panic!()
    };
    assert_eq!(recovery.hear.0, [job_id("hearing"), job_id("recording")]);
    assert_eq!(
        recovery.next,
        Next::Ready(Ready {
            job_id: job_id("waiting"),
            text: Text("b".into()),
            delivery: Delivery::Copied,
        })
    );
    assert_eq!(
        fixture.states(),
        states([
            ("handing", State::Delivered),
            ("waiting", State::Waiting),
            ("hearing", State::Transcribing),
            ("recording", State::Transcribing),
        ])
    );
    assert_eq!(fixture.delivery("recording"), Delivery::Copied);
    assert_eq!(fixture.finish("waiting"), None);
    assert_eq!(fixture.history(), ["b", "a"]);
}

#[test]
fn an_old_recording_asked_for_again_is_heard_by_what_is_set_now_and_never_loses_its_text() {
    let mut fixture = Fixture::new(Sequence::AsRecorded);
    let fresh = fixture.dictate("done", "first text");
    fixture.begin("busy");
    assert_eq!(
        fixture.requeue("busy"),
        Requeueing::JobState(JobState {
            job_id: job_id("busy"),
            state: State::Recording
        })
    );
    assert!(matches!(
        fixture.requeue("nobody"),
        Requeueing::NoSuchJob(_)
    ));
    fixture.set(Set::Backend(backend("other")));
    fixture.set(Set::Order(vec![BackendName("other".into())]));
    assert_eq!(fixture.requeue("done"), Requeueing::JobId(job_id("done")));
    let record = fixture.memory().inspect().unwrap();
    assert_eq!(record.job_vector[0].backend_name_vector[0].0, "other");
    assert_eq!(record.job_vector[0].delivery, Delivery::Copied);
    // It does not wait its turn, and no other waits for it.
    assert_eq!(fixture.heard("done", "again").as_deref(), Some("done"));
    fixture.finish("done");
    assert_eq!(fixture.last().as_deref(), Some("again"));
    fixture.requeue("done");
    assert_eq!(fixture.exhausted("done"), None);
    assert_eq!(fixture.states()["done"], State::Delivered);
    assert_eq!(fixture.last().as_deref(), Some("again"));

    fixture.set(Set::Order(Vec::new()));
    assert_eq!(fixture.requeue("done"), Requeueing::NoBackend);
    fixture.ask(Input::Forget(vec![fresh.audio_location]));
    assert!(matches!(fixture.requeue("done"), Requeueing::NoAudio(_)));
}

#[test]
fn recall_answers_the_newest_text_and_the_history_is_as_long_as_it_is_set() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    assert_eq!(fixture.last(), None);
    fixture.dictate("one", "one");
    fixture.dictate("two", "two");
    fixture.begin("silent");
    fixture.end("silent");
    fixture.exhausted("silent");
    fixture.memory().execute(import("old", -5, "old")).unwrap();
    assert_eq!(fixture.last().as_deref(), Some("two"));
    assert_eq!(fixture.history(), ["two", "one", "old"]);
    fixture.set(Set::HistoryLength(HistoryLength(2)));
    assert_eq!(fixture.history(), ["two", "one"]);
    assert!(matches!(
        fixture.ask(Input::Find(job_id("old"))),
        Output::Finding(Finding::Ready(_))
    ));
    assert_eq!(
        fixture.ask(Input::Find(job_id("silent"))),
        Output::Finding(Finding::NothingKept)
    );
}

#[test]
fn text_and_audio_are_kept_each_for_its_own_time() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    let one = fixture.dictate("one", "one").audio_location;
    fixture.begin("recording");
    fixture.set(Set::AudioKept(AudioKept(Retention::Days(Days(1)))));
    fixture.set(Set::TextKept(TextKept(Retention::Days(Days(2)))));
    fixture.moment = 1 + DAY;
    assert_eq!(fixture.ask(Input::Prune), Output::Pruned(vec![one.clone()]));
    // It is erased in the memory once its file is, and only that very file.
    let elsewhere = AudioLocation {
        directory: Directory("/fixture/elsewhere".into()),
        ..one.clone()
    };
    fixture.ask(Input::Forget(vec![elsewhere]));
    let audio = |fixture: &Fixture| {
        fixture.memory().inspect().unwrap().job_vector[0]
            .audio
            .clone()
    };
    assert_ne!(audio(&fixture), Audio::Erased);
    fixture.ask(Input::Forget(vec![one]));
    assert_eq!(audio(&fixture), Audio::Erased);
    assert_eq!(fixture.last().as_deref(), Some("one"));
    fixture.moment = 1 + 2 * DAY;
    assert_eq!(fixture.ask(Input::Prune), Output::Pruned(Vec::new()));
    // What records is never pruned, and a job of which nothing is kept is gone.
    assert_eq!(fixture.states(), states([("recording", State::Recording)]));
}

#[test]
fn a_setting_is_taken_whole_or_not_at_all() {
    let fixture = Fixture::new(Sequence::AsReady);
    fixture.set(Set::Backend(backend("other")));
    for term in ["one", "two", "one"] {
        fixture.set(Set::Term(Term(term.into())));
    }
    fixture.set(Set::RemoveTerm(Term("one".into())));
    let before = fixture.memory().inspect().unwrap();
    assert_eq!(before.configuration.term_vector, [Term("two".into())]);
    let name = |name: &str| BackendName(name.into());
    let unknown = |set: Set, name: BackendName| {
        assert_eq!(
            fixture.ask(Input::Apply(set)),
            Output::Applying(Applying::UnknownBackend(UnknownBackend(name)))
        )
    };
    unknown(
        Set::Order(vec![name("other"), name("nobody")]),
        name("nobody"),
    );
    unknown(Set::RemoveBackend(name("nobody")), name("nobody"));
    // One that the order names is not taken out.
    unknown(Set::RemoveBackend(name("speech")), name("speech"));
    let mut recording = before.configuration.recording_settings.clone();
    recording.sample_rate = SampleRate(44_100);
    for set in [
        Set::RecordingSettings(recording),
        Set::Stall(Stall(Seconds(0))),
        Set::Kilobits(Kilobits(-1)),
    ] {
        assert_eq!(
            fixture.ask(Input::Apply(set)),
            Output::Applying(Applying::InvalidValue)
        );
    }
    assert_eq!(fixture.memory().inspect().unwrap(), before);
    fixture.set(Set::RemoveBackend(name("other")));
}

/// Who follows the jobs holds what a fresh question would answer.
#[test]
fn the_changes_told_make_the_jobs_that_are_answered() {
    let mut fixture = Fixture::new(Sequence::AsReady);
    let location = fixture.begin("one").audio_location;
    let mut followed = states([("one", State::Recording)]);
    let heard = |id: &str, hearing| {
        Input::Record(Record_Data {
            job_id: job_id(id),
            hearing,
        })
    };
    let transcript = Hearing::Transcript(Transcript {
        backend_name: BackendName("speech".into()),
        text: Text("text".into()),
    });
    let admit = Input::Admit(Options {
        delivery_option: None,
        backend_name_vector_option: None,
    });
    for (input, id, told) in [
        (Input::Seal, None, 1),
        (admit.clone(), Some("two"), 1),
        (Input::Drop, None, 1),
        (admit, Some("three"), 1),
        (heard("one", transcript), None, 1),
        (Input::Finish(job_id("one")), None, 1),
        (Input::Requeue(job_id("one")), None, 1),
        (Input::Recover, None, 1),
        (heard("one", Hearing::Exhausted(Vec::new())), None, 1),
        (heard("three", Hearing::Exhausted(Vec::new())), None, 1),
        (Input::Forget(vec![location]), None, 0),
        (
            Input::Apply(Set::TextKept(TextKept(Retention::Days(Days(0))))),
            None,
            0,
        ),
        (Input::Prune, None, 1),
        (Input::Prune, None, 0),
    ] {
        let question = format!("{input:?}");
        let changes = execute(fixture.memory(), input, 9, id).changes;
        assert_eq!(changes.job_change_vector.len(), told, "{question}");
        for change in changes.job_change_vector {
            match change {
                JobChange::JobState(job) if job.state != State::Delivered => {
                    followed.insert(job.job_id.0, job.state);
                }
                JobChange::JobState(job) => drop(followed.remove(&job.job_id.0)),
                JobChange::Forgotten(id) => drop(followed.remove(&id.0)),
            }
        }
        let Output::Standing(standing) = fixture.ask(Input::Pending) else {
            panic!()
        };
        let standing: BTreeMap<_, _> = (standing.into_iter())
            .map(|job| (job.job_id.0, job.state))
            .collect();
        assert_eq!(followed, standing, "{question}");
    }
}
