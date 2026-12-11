//! `listener-store-writer <schema-one|future-schema|malformed-row> <path>` writes one store
//! file at `<path>`; the committed fixtures are the files it wrote.
fn main() {
    let mut arguments = std::env::args().skip(1);
    let kind = arguments.next().expect("a kind");
    let path = std::path::PathBuf::from(arguments.next().expect("a path"));
    match kind.as_str() {
        "schema-one" => listener_store_writer::write_store(&path, "listener", "state"),
        "future-schema" => listener_store_writer::write_future_store(&path, 3),
        "malformed-row" => listener_store_writer::write_malformed_store(&path),
        other => panic!("unknown kind {other}"),
    }
}
