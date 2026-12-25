//! The independently assembled greeting of each Listener socket.

use listener_wire::{meta_call, public_call};
use signal::{ContractDigest, Greeting, Handshake, HandshakeReceipt};

const PREVIOUS_PUBLIC: ContractDigest = ContractDigest(6_642_126_839_534_260_771);
const PREVIOUS_META: ContractDigest = ContractDigest(2_099_557_519_810_760_923);
// The own-namespace digests in the released generator output. Keeping them
// apart from their imports makes omission and ordering independently
// observable.
const LIBRARY_OWN: ContractDigest = ContractDigest(348_443_576_810_995_961);
const ORDINARY_OWN: ContractDigest = ContractDigest(-1_661_464_344_893_010_016);
const META_OWN: ContractDigest = ContractDigest(-1_546_155_296_225_462_000);
const PUBLIC_CALL_OWN: ContractDigest = ContractDigest(-6_034_732_279_897_912_506);
const META_CALL_OWN: ContractDigest = ContractDigest(5_948_038_238_601_726_986);
const RELEASE_PUBLIC: ContractDigest = ContractDigest(413_289_054_809_589_939);
const RELEASE_META: ContractDigest = ContractDigest(-424_248_907_407_963_446);

#[test]
fn both_socket_greetings_compose_their_whole_import_chain_in_order() {
    assert_eq!(
        listener_library::DIGEST,
        Handshake::composed(LIBRARY_OWN, &[nexus::DIGEST])
    );
    let ordinary = Handshake::composed(ORDINARY_OWN, &[listener_library::DIGEST]);
    let meta = Handshake::composed(META_OWN, &[listener_library::DIGEST]);
    assert_eq!(signal_listener::DIGEST, ordinary);
    assert_eq!(meta_signal_listener::DIGEST, meta);

    assert_eq!(
        public_call::DIGEST,
        Handshake::composed(PUBLIC_CALL_OWN, &[shared_translator::DIGEST, ordinary],)
    );
    assert_eq!(
        meta_call::DIGEST,
        Handshake::composed(META_CALL_OWN, &[shared_translator::DIGEST, meta],)
    );
    assert_eq!(public_call::DIGEST, RELEASE_PUBLIC);
    assert_eq!(meta_call::DIGEST, RELEASE_META);
}

#[test]
fn changing_one_payload_namespace_changes_only_its_socket_composition() {
    let different_ordinary = ContractDigest(signal_listener::DIGEST.0 ^ 1);
    let changed_public = Handshake::composed(
        PUBLIC_CALL_OWN,
        &[shared_translator::DIGEST, different_ordinary],
    );
    assert_ne!(changed_public, public_call::DIGEST);

    let unchanged_meta = Handshake::composed(
        META_CALL_OWN,
        &[shared_translator::DIGEST, meta_signal_listener::DIGEST],
    );
    assert_eq!(unchanged_meta, meta_call::DIGEST);

    let different_meta = ContractDigest(meta_signal_listener::DIGEST.0 ^ 1);
    assert_ne!(
        Handshake::composed(META_CALL_OWN, &[shared_translator::DIGEST, different_meta]),
        meta_call::DIGEST
    );

    let different_caller = ContractDigest(shared_translator::DIGEST.0 ^ 1);
    assert_ne!(
        Handshake::composed(
            PUBLIC_CALL_OWN,
            &[different_caller, signal_listener::DIGEST]
        ),
        public_call::DIGEST
    );
    assert_ne!(
        Handshake::composed(
            META_CALL_OWN,
            &[different_caller, meta_signal_listener::DIGEST]
        ),
        meta_call::DIGEST
    );

    // listener-library is imported by both payload contracts, so one change
    // there reaches both socket roots through their distinct payloads.
    let different_library = ContractDigest(listener_library::DIGEST.0 ^ 1);
    let different_ordinary = Handshake::composed(ORDINARY_OWN, &[different_library]);
    let different_meta = Handshake::composed(META_OWN, &[different_library]);
    assert_ne!(
        Handshake::composed(
            PUBLIC_CALL_OWN,
            &[shared_translator::DIGEST, different_ordinary]
        ),
        public_call::DIGEST
    );
    assert_ne!(
        Handshake::composed(META_CALL_OWN, &[shared_translator::DIGEST, different_meta]),
        meta_call::DIGEST
    );
}

#[test]
fn each_socket_accepts_its_greeting_and_refuses_the_predecessor() {
    for (receipt, digest) in [
        (
            public_call::Input::receipt(&public_call::Input::greeting()),
            public_call::DIGEST,
        ),
        (
            meta_call::Input::receipt(&meta_call::Input::greeting()),
            meta_call::DIGEST,
        ),
    ] {
        assert_eq!(receipt, HandshakeReceipt::Greeted(digest));
    }

    assert_eq!(
        public_call::Input::receipt(&Handshake {
            contract_digest: PREVIOUS_PUBLIC,
        }),
        HandshakeReceipt::ContractMismatch(public_call::DIGEST)
    );
    assert_eq!(
        meta_call::Input::receipt(&Handshake {
            contract_digest: PREVIOUS_META,
        }),
        HandshakeReceipt::ContractMismatch(meta_call::DIGEST)
    );
    assert_eq!(
        public_call::Input::receipt(&meta_call::Input::greeting()),
        HandshakeReceipt::ContractMismatch(public_call::DIGEST)
    );
    assert_eq!(
        meta_call::Input::receipt(&public_call::Input::greeting()),
        HandshakeReceipt::ContractMismatch(meta_call::DIGEST)
    );
}
