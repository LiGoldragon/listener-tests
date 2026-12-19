//! The independently assembled greeting of each Listener socket.
//!
//! A contract's greeting is `Greeting::GREETING` of its `Input`: the `Input`'s
//! own `Contracted::CONTRACT_DIGEST` composed with its `Output`'s. A type's
//! `CONTRACT_DIGEST` is the digest of its own declaration (pinned below from
//! the released generator output) composed, in order, with the
//! `CONTRACT_DIGEST` of every type its declaration names. These tests assemble
//! each socket's greeting from those parts alone, so an omitted, reordered or
//! unmoved import is observable.

use listener_wire::{meta_call, public_call};
use signal::{ContractDigest, Contracted, Greeting, Handshake, HandshakeReceipt};

// The greetings of the released Listeners that this one refuses. The first two
// pairs are the file digests of Listener 1.5.0 and 1.6.0, which greeted before
// the digest of each type was its own.
const LISTENER_1_5_PUBLIC: ContractDigest = ContractDigest(6_397_264_560_490_891_719);
const LISTENER_1_5_META: ContractDigest = ContractDigest(3_292_737_838_925_811_623);
const LISTENER_1_6_PUBLIC: ContractDigest = ContractDigest(-7_415_158_400_981_011_105);
const LISTENER_1_6_META: ContractDigest = ContractDigest(-2_282_774_610_039_219_633);

// Listener 1.7.0's released greetings, `Greeting::GREETING` of each `Input`.
const RELEASE_PUBLIC: ContractDigest = ContractDigest(-5_043_136_483_466_147_078);
const RELEASE_META: ContractDigest = ContractDigest(-2_920_581_376_316_143_318);
const RELEASE_SIGNAL_LISTENER: ContractDigest = ContractDigest(-1_569_205_468_408_666_484);
const RELEASE_META_SIGNAL_LISTENER: ContractDigest = ContractDigest(-7_638_580_118_882_624_245);

// The own-declaration digests in the released generator output. Keeping them
// apart from their imports makes omission and ordering independently
// observable.
const ORDINARY_INPUT_OWN: ContractDigest = ContractDigest(5_701_952_380_387_606_380);
const ORDINARY_OUTPUT_OWN: ContractDigest = ContractDigest(-3_934_471_156_748_446_628);
const META_INPUT_OWN: ContractDigest = ContractDigest(-5_012_502_960_771_514_524);
const META_OUTPUT_OWN: ContractDigest = ContractDigest(2_339_436_825_479_176_075);
const PUBLIC_CALL_INPUT_OWN: ContractDigest = ContractDigest(-8_558_707_111_215_497_218);
const PUBLIC_CALL_OUTPUT_OWN: ContractDigest = ContractDigest(-4_479_112_251_759_639_049);
const META_CALL_INPUT_OWN: ContractDigest = ContractDigest(3_738_545_062_845_552_402);
const META_CALL_OUTPUT_OWN: ContractDigest = ContractDigest(-2_861_043_572_857_913_669);
// `Failing` is the library type that names a Nexus type, `Unobserved`.
const FAILING_OWN: ContractDigest = ContractDigest(-1_381_743_144_708_766_197);

fn digest<Type: Contracted>() -> ContractDigest {
    Type::CONTRACT_DIGEST
}

fn moved(digest: ContractDigest) -> ContractDigest {
    ContractDigest(digest.0 ^ 1)
}

/// The digests of the types the two socket contracts reach, which a test may
/// move one at a time. Every other type is read as released.
#[derive(Clone, Copy)]
struct Parts {
    /// `translator::Caller`, named by both call Inputs.
    caller: ContractDigest,
    /// `translator::UserId`, named by both call Outputs.
    user_id: ContractDigest,
    /// `listener_library::JobId`, named by both payload contracts.
    job_id: ContractDigest,
    /// `signal_listener::NoAudio`, named by the ordinary payload alone.
    no_audio: ContractDigest,
    /// `meta_signal_listener::Set`, named by the meta payload alone.
    set: ContractDigest,
}

impl Parts {
    fn released() -> Self {
        Self {
            caller: digest::<shared_translator::Caller>(),
            user_id: digest::<shared_translator::UserId>(),
            job_id: digest::<listener_library::JobId>(),
            no_audio: digest::<signal_listener::NoAudio>(),
            set: digest::<meta_signal_listener::Set>(),
        }
    }

    fn ordinary_input(&self) -> ContractDigest {
        Handshake::composed(
            ORDINARY_INPUT_OWN,
            &[
                digest::<listener_library::Options>(),
                self.job_id,
                self.job_id,
            ],
        )
    }

    fn ordinary_output(&self) -> ContractDigest {
        use listener_library::{JobState, Level, Past, Text, UnknownBackend};
        use signal_listener::{Beginning, Ending, JobChange, NoSuchJob, Retranscription};
        Handshake::composed(
            ORDINARY_OUTPUT_OWN,
            &[
                digest::<Beginning>(),
                digest::<Beginning>(),
                digest::<Ending>(),
                self.job_id,
                digest::<Text>(),
                digest::<Text>(),
                digest::<Retranscription>(),
                digest::<JobState>(),
                digest::<Past>(),
                digest::<JobState>(),
                digest::<JobChange>(),
                digest::<Level>(),
                digest::<Level>(),
                digest::<UnknownBackend>(),
                digest::<NoSuchJob>(),
                self.no_audio,
                digest::<JobState>(),
            ],
        )
    }

    fn meta_input(&self) -> ContractDigest {
        Handshake::composed(
            META_INPUT_OWN,
            &[
                self.set,
                digest::<listener_library::Moment>(),
                digest::<listener_library::Text>(),
            ],
        )
    }

    fn meta_output(&self) -> ContractDigest {
        use listener_library::{Configuration, UnknownBackend};
        Handshake::composed(
            META_OUTPUT_OWN,
            &[
                self.set,
                digest::<Configuration>(),
                self.job_id,
                digest::<Configuration>(),
                self.set,
                digest::<UnknownBackend>(),
            ],
        )
    }

    fn public_input(&self) -> ContractDigest {
        Handshake::composed(PUBLIC_CALL_INPUT_OWN, &[self.caller, self.ordinary_input()])
    }

    fn public_output(&self) -> ContractDigest {
        Handshake::composed(
            PUBLIC_CALL_OUTPUT_OWN,
            &[self.ordinary_output(), self.user_id],
        )
    }

    fn meta_call_input(&self) -> ContractDigest {
        Handshake::composed(META_CALL_INPUT_OWN, &[self.caller, self.meta_input()])
    }

    fn meta_call_output(&self) -> ContractDigest {
        Handshake::composed(META_CALL_OUTPUT_OWN, &[self.meta_output(), self.user_id])
    }

    fn ordinary_greeting(&self) -> ContractDigest {
        Handshake::composed(self.ordinary_input(), &[self.ordinary_output()])
    }

    fn meta_greeting(&self) -> ContractDigest {
        Handshake::composed(self.meta_input(), &[self.meta_output()])
    }

    fn public_greeting(&self) -> ContractDigest {
        Handshake::composed(self.public_input(), &[self.public_output()])
    }

    fn meta_call_greeting(&self) -> ContractDigest {
        Handshake::composed(self.meta_call_input(), &[self.meta_call_output()])
    }
}

#[test]
fn both_socket_greetings_compose_their_whole_import_chain_in_order() {
    let parts = Parts::released();

    // Each type's digest is its own declaration's composed with the digest of
    // every type it names, in order.
    assert_eq!(
        signal_listener::Input::CONTRACT_DIGEST,
        parts.ordinary_input()
    );
    assert_eq!(
        signal_listener::Output::CONTRACT_DIGEST,
        parts.ordinary_output()
    );
    assert_eq!(
        meta_signal_listener::Input::CONTRACT_DIGEST,
        parts.meta_input()
    );
    assert_eq!(
        meta_signal_listener::Output::CONTRACT_DIGEST,
        parts.meta_output()
    );
    assert_eq!(public_call::Input::CONTRACT_DIGEST, parts.public_input());
    assert_eq!(public_call::Output::CONTRACT_DIGEST, parts.public_output());
    assert_eq!(meta_call::Input::CONTRACT_DIGEST, parts.meta_call_input());
    assert_eq!(meta_call::Output::CONTRACT_DIGEST, parts.meta_call_output());

    // The library reaches the Nexus: `Failing` names `Unobserved`.
    assert_eq!(
        listener_library::Failing::CONTRACT_DIGEST,
        Handshake::composed(
            FAILING_OWN,
            &[
                digest::<listener_library::Failure>(),
                digest::<nexus::Unobserved>(),
            ],
        )
    );

    // Each socket greets with its Input's digest composed with its Output's,
    // and those are the values released.
    assert_eq!(
        <signal_listener::Input as Greeting>::GREETING,
        parts.ordinary_greeting()
    );
    assert_eq!(
        <meta_signal_listener::Input as Greeting>::GREETING,
        parts.meta_greeting()
    );
    assert_eq!(
        <public_call::Input as Greeting>::GREETING,
        parts.public_greeting()
    );
    assert_eq!(
        <meta_call::Input as Greeting>::GREETING,
        parts.meta_call_greeting()
    );

    assert_eq!(
        <signal_listener::Input as Greeting>::GREETING,
        RELEASE_SIGNAL_LISTENER
    );
    assert_eq!(
        <meta_signal_listener::Input as Greeting>::GREETING,
        RELEASE_META_SIGNAL_LISTENER
    );
    assert_eq!(<public_call::Input as Greeting>::GREETING, RELEASE_PUBLIC);
    assert_eq!(<meta_call::Input as Greeting>::GREETING, RELEASE_META);
}

#[test]
fn the_order_of_the_imports_is_part_of_each_digest() {
    let parts = Parts::released();
    assert_ne!(
        Handshake::composed(
            PUBLIC_CALL_INPUT_OWN,
            &[parts.ordinary_input(), parts.caller]
        ),
        public_call::Input::CONTRACT_DIGEST
    );
    assert_ne!(
        Handshake::composed(META_CALL_OUTPUT_OWN, &[parts.user_id, parts.meta_output()]),
        meta_call::Output::CONTRACT_DIGEST
    );
    // An import left out moves it too.
    assert_ne!(
        Handshake::composed(META_CALL_INPUT_OWN, &[parts.caller]),
        meta_call::Input::CONTRACT_DIGEST
    );
}

#[test]
fn the_greeting_covers_the_output_as_well_as_the_input() {
    let parts = Parts::released();
    assert_ne!(
        <public_call::Input as Greeting>::GREETING,
        public_call::Input::CONTRACT_DIGEST
    );
    assert_ne!(
        Handshake::composed(parts.public_input(), &[moved(parts.public_output())]),
        public_call::Input::GREETING
    );
    assert_ne!(
        Handshake::composed(parts.meta_call_input(), &[moved(parts.meta_call_output())]),
        meta_call::Input::GREETING
    );
    assert_ne!(
        Handshake::composed(parts.public_input(), &[]),
        public_call::Input::GREETING
    );
}

#[test]
fn changing_one_nested_contract_moves_only_the_greetings_that_reach_it() {
    let released = Parts::released();

    // A type only the ordinary payload names moves the public socket alone.
    let ordinary = Parts {
        no_audio: moved(released.no_audio),
        ..released
    };
    assert_ne!(ordinary.public_greeting(), RELEASE_PUBLIC);
    assert_ne!(ordinary.ordinary_greeting(), RELEASE_SIGNAL_LISTENER);
    assert_eq!(ordinary.meta_call_greeting(), RELEASE_META);
    assert_eq!(ordinary.meta_greeting(), RELEASE_META_SIGNAL_LISTENER);

    // A type only the meta payload names moves the meta socket alone.
    let meta = Parts {
        set: moved(released.set),
        ..released
    };
    assert_eq!(meta.public_greeting(), RELEASE_PUBLIC);
    assert_eq!(meta.ordinary_greeting(), RELEASE_SIGNAL_LISTENER);
    assert_ne!(meta.meta_call_greeting(), RELEASE_META);
    assert_ne!(meta.meta_greeting(), RELEASE_META_SIGNAL_LISTENER);

    // A caller or a user the translator names is named by both sockets.
    for different in [
        Parts {
            caller: moved(released.caller),
            ..released
        },
        Parts {
            user_id: moved(released.user_id),
            ..released
        },
    ] {
        assert_ne!(different.public_greeting(), RELEASE_PUBLIC);
        assert_ne!(different.meta_call_greeting(), RELEASE_META);
        // The payload contracts do not name them.
        assert_eq!(different.ordinary_greeting(), RELEASE_SIGNAL_LISTENER);
        assert_eq!(different.meta_greeting(), RELEASE_META_SIGNAL_LISTENER);
    }

    // listener-library is named by both payload contracts, so one change
    // there reaches both socket roots through their distinct payloads.
    let library = Parts {
        job_id: moved(released.job_id),
        ..released
    };
    assert_ne!(library.public_greeting(), RELEASE_PUBLIC);
    assert_ne!(library.meta_call_greeting(), RELEASE_META);
    assert_ne!(library.ordinary_greeting(), RELEASE_SIGNAL_LISTENER);
    assert_ne!(library.meta_greeting(), RELEASE_META_SIGNAL_LISTENER);
}

#[test]
fn each_socket_accepts_its_greeting_and_refuses_the_predecessor() {
    for (receipt, digest) in [
        (
            public_call::Input::receipt(&public_call::Input::greeting()),
            RELEASE_PUBLIC,
        ),
        (
            meta_call::Input::receipt(&meta_call::Input::greeting()),
            RELEASE_META,
        ),
    ] {
        assert_eq!(receipt, HandshakeReceipt::Greeted(digest));
    }
    assert_eq!(
        public_call::Input::greeting(),
        Handshake {
            contract_digest: RELEASE_PUBLIC
        }
    );
    assert_eq!(
        meta_call::Input::greeting(),
        Handshake {
            contract_digest: RELEASE_META
        }
    );

    // Each Listener that greeted before this one is refused, with the digest
    // this socket expects.
    for previous in [LISTENER_1_5_PUBLIC, LISTENER_1_6_PUBLIC] {
        assert_eq!(
            public_call::Input::receipt(&Handshake {
                contract_digest: previous,
            }),
            HandshakeReceipt::ContractMismatch(RELEASE_PUBLIC)
        );
    }
    for previous in [LISTENER_1_5_META, LISTENER_1_6_META] {
        assert_eq!(
            meta_call::Input::receipt(&Handshake {
                contract_digest: previous,
            }),
            HandshakeReceipt::ContractMismatch(RELEASE_META)
        );
    }
    assert_eq!(
        public_call::Input::receipt(&meta_call::Input::greeting()),
        HandshakeReceipt::ContractMismatch(RELEASE_PUBLIC)
    );
    assert_eq!(
        meta_call::Input::receipt(&public_call::Input::greeting()),
        HandshakeReceipt::ContractMismatch(RELEASE_META)
    );
    // A peer of the contract one level in is refused by its own greeting too.
    assert_eq!(
        public_call::Input::receipt(&signal_listener::Input::greeting()),
        HandshakeReceipt::ContractMismatch(RELEASE_PUBLIC)
    );
    assert_eq!(
        meta_call::Input::receipt(&meta_signal_listener::Input::greeting()),
        HandshakeReceipt::ContractMismatch(RELEASE_META)
    );
}
