//! A store whose write the kernel refuses. A binary of its own: its child would hold the lock of a store
//! another test has open.
use listener_library::*;
use listener_memory::{ExecutingMemory, InspectingMemory, OpeningMemory};
use std::{env, fs, path::PathBuf, process::Command};
use tempfile::TempDir;

mod support;
use support::*;

const DIRECTORY: &str = "LISTENER_TESTS_DIRECTORY";
const REFUSED: i32 = 71;

#[test]
#[ignore = "child of the test below, under a limit of the size of a file"]
fn commit_child() {
    let directory = PathBuf::from(env::var_os(DIRECTORY).unwrap());
    let mut memory = store(&directory).open().unwrap();
    let result = memory.execute(import("large", 9, &"x".repeat(16 << 20)));
    std::process::exit(if result.is_ok() { 0 } else { REFUSED });
}

#[test]
fn a_write_the_kernel_refuses_is_an_error_and_leaves_the_store_as_it_was() {
    let directory = TempDir::new().unwrap();
    let mut memory = create(directory.path(), Sequence::AsReady);
    memory.execute(import("kept", 1, "kept text")).unwrap();
    let before = memory.inspect().unwrap();
    drop(memory);
    let file = directory.path().join("listener.matrix");
    let blocks = fs::metadata(file).unwrap().len() / 512 + 16;
    let status = Command::new("/bin/sh")
        .args([
            "-c",
            "trap '' XFSZ; ulimit -f \"$1\" && exec \"$2\" --ignored --exact commit_child",
            "sh",
        ])
        .arg(blocks.to_string())
        .arg(env::current_exe().unwrap())
        .env(DIRECTORY, directory.path())
        .status()
        .unwrap();
    assert_eq!(status.code(), Some(REFUSED), "{status}");
    let mut memory = store(directory.path()).open().unwrap();
    assert_eq!(memory.inspect().unwrap(), before);
    memory.execute(import("after", 3, "after text")).unwrap();
}
