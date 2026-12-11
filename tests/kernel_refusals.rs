use listener_library::*;
use listener_memory::{
    CreatingMemory, Error, ExecutingMemory, InspectingMemory, OpeningMemory, operations::*,
};
use tempfile::TempDir;

mod support;
use support::*;

// The creation crash fixture. A child process runs one creator under a file-size limit, so
// the system kills it with SIGXFSZ, or refuses its write, wherever the store's file outgrows
// the limit; the limit doubles from 512 bytes until a creation completes. The fixture's
// configuration carries about three mebibytes of terms, so the record's commit must grow the
// file well past the file the engine's open stamped, and some limit ends the child after the
// stamp and before the record commits (the test below asserts that the run reaches it). The
// "producer" creator is CreatingMemory::create; the "direct" creator is a deliberately wrong
// one that opens the engine at the final path and commits the record after it, as the
// pre-repair open did. A crash after the record commits and before publication grows no file
// and is out of this fixture's reach.
const CREATION_PATH: &str = "LISTENER_TESTS_CREATION_PATH";
const CREATOR: &str = "LISTENER_TESTS_CREATOR";
const SIGXFSZ: i32 = 25;
const REFUSED_WRITE: i32 = 70;
fn crash_configuration() -> Configuration {
    Configuration {
        term_vector: (0..48)
            .map(|index| Term(format!("{index:02}{}", "t".repeat(65_536))))
            .collect(),
        ..configuration(Sequence::AsReady)
    }
}
// What a Matrix file holds, read without the Listener's open.
#[derive(Debug, PartialEq)]
enum Stage {
    Unstamped,
    StampedOnly,
    Recorded,
    Damaged,
}
fn stage(path: &std::path::Path) -> Stage {
    if std::fs::metadata(path).unwrap().len() == 0 {
        return Stage::Unstamped;
    }
    let Ok((engine, table)) = forged_engine(path, KERNEL_SCHEMA) else {
        return Stage::Damaged;
    };
    match engine_record(&engine, table) {
        Ok(Some(_)) => Stage::Recorded,
        Ok(None) => Stage::StampedOnly,
        Err(_) => Stage::Damaged,
    }
}
#[derive(Debug, PartialEq)]
enum FinalPath {
    Absent,
    Complete,
    Incomplete(Stage),
}
fn final_path(path: &std::path::Path) -> FinalPath {
    match std::fs::symlink_metadata(path) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => FinalPath::Absent,
        Err(error) => panic!("final path unreadable: {error}"),
        Ok(_) => match stage(path) {
            Stage::Recorded => match definition_at(path).open() {
                Ok(memory) if settings(&memory) == crash_configuration() => FinalPath::Complete,
                _ => FinalPath::Incomplete(Stage::Recorded),
            },
            other => FinalPath::Incomplete(other),
        },
    }
}
#[derive(Debug, PartialEq)]
enum Ending {
    Completed,
    Killed,
    RefusedWrite,
}
#[derive(Debug)]
struct CreationRun {
    blocks: u64,
    ending: Ending,
    final_path: FinalPath,
    staged: Vec<Stage>,
    parent: TempDir,
}
fn creation_runs(creator: &str) -> Vec<CreationRun> {
    use std::os::unix::process::ExitStatusExt;
    let executable = std::env::current_exe().unwrap();
    let mut runs = Vec::new();
    for exponent in 0..=20 {
        let blocks = 1_u64 << exponent;
        let parent = TempDir::new().unwrap();
        let path = parent.path().join("state.matrix");
        let status = std::process::Command::new("/bin/sh")
            .args([
                "-c",
                "ulimit -c 0; ulimit -f \"$1\" && exec \"$2\" --ignored --exact creation_child --test-threads 1",
                "sh",
            ])
            .arg(blocks.to_string())
            .arg(&executable)
            .env(CREATION_PATH, &path)
            .env(CREATOR, creator)
            .current_dir(parent.path())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status()
            .unwrap();
        // Any other ending (a panic among them) is the fixture failing, not a crash window.
        let ending = match (status.code(), status.signal()) {
            (Some(0), _) => Ending::Completed,
            (Some(REFUSED_WRITE), _) => Ending::RefusedWrite,
            (None, Some(SIGXFSZ)) => Ending::Killed,
            _ => panic!("creation child ended otherwise at {blocks} blocks: {status}"),
        };
        let staged = std::fs::read_dir(parent.path())
            .unwrap()
            .map(|entry| entry.unwrap().path().join("state.matrix"))
            .filter(|staged| staged.is_file())
            .map(|staged| stage(&staged))
            .collect();
        let completed = ending == Ending::Completed;
        runs.push(CreationRun {
            blocks,
            ending,
            final_path: final_path(&path),
            staged,
            parent,
        });
        if completed {
            return runs;
        }
    }
    panic!("no creation completed under any file-size limit: {runs:?}")
}
#[test]
#[ignore = "child process of the creation crash fixture; its parent names the creator"]
fn creation_child() {
    let path = std::path::PathBuf::from(std::env::var_os(CREATION_PATH).unwrap());
    let created = match std::env::var(CREATOR).unwrap().as_str() {
        "producer" => definition_at(&path).create(crash_configuration()).is_ok(),
        "direct" => {
            let record = listener_memory::state::Record {
                job_vector: Vec::new(),
                configuration: crash_configuration(),
                delivery_claim: listener_memory::state::DeliveryClaim(None),
            };
            forged_engine(&path, KERNEL_SCHEMA)
                .and_then(|(engine, table)| {
                    engine.commit_atomic(engine.begin_atomic_commit().assert(table, record))
                })
                .is_ok()
        }
        creator => panic!("unknown creator {creator}"),
    };
    std::process::exit(if created { 0 } else { REFUSED_WRITE });
}

// RC1: an abrupt end during first creation leaves no final file, whether it comes before the
// schema stamp or after it and before the record commits; a retry then creates a complete
// store. Catches a creation that stamps the kernel schema or commits the record at the final
// path (a crash leaves a stamped-only or empty file there, which every later open refuses),
// one that publishes before the record is durable, and one whose interrupted staging blocks
// a later creation.
#[test]
fn an_interrupted_creation_leaves_no_final_file_and_a_retry_creates_a_complete_store() {
    let runs = creation_runs("producer");
    for window in [Stage::Unstamped, Stage::StampedOnly] {
        assert!(
            runs.iter().any(|run| run.ending != Ending::Completed
                && matches!(run.staged.as_slice(), [only] if *only == window)),
            "the fixture did not interrupt staging at this window: {runs:?}"
        );
    }
    for run in &runs {
        let path = run.parent.path().join("state.matrix");
        if run.ending == Ending::Completed {
            assert_eq!(run.final_path, FinalPath::Complete, "{run:?}");
            continue;
        }
        assert_eq!(run.final_path, FinalPath::Absent, "{run:?}");
        assert!(
            matches!(definition_at(&path).open(), Err(Error::MissingStore)),
            "after the run at {} blocks",
            run.blocks
        );
        assert_eq!(final_path(&path), FinalPath::Absent);
        let retried = definition_at(&path)
            .create(configuration(Sequence::AsRecorded))
            .unwrap();
        start(&retried, "after", 1);
        let state = retried.inspect().unwrap();
        drop(retried);
        let reopened = definition_at(&path).open().unwrap();
        assert_eq!(reopened.inspect().unwrap(), state);
        assert_eq!(settings(&reopened), configuration(Sequence::AsRecorded));
    }
}

// The crash fixture's own discrimination: the same limits applied to the deliberately wrong
// direct creator leave an empty and a stamped-only final file (the pre-repair failure shape),
// so the fixture reaches the windows that matter and the test above cannot pass vacuously.
#[test]
fn the_creation_crash_fixture_catches_a_creator_that_writes_the_final_path() {
    let runs = creation_runs("direct");
    for window in [Stage::Unstamped, Stage::StampedOnly] {
        let shape = FinalPath::Incomplete(window);
        assert!(
            runs.iter()
                .any(|run| run.ending != Ending::Completed && run.final_path == shape),
            "{runs:?}"
        );
    }
}

// The failed-commit fixture. A child process opens an existing store under a file-size limit
// near its size, with SIGXFSZ ignored, and imports a text far larger than the limit, so the
// kernel's commit fails with EFBIG. The child answers whether execute reported the commit.
const COMMIT_PATH: &str = "LISTENER_TESTS_COMMIT_PATH";
const FAILED_COMMIT: i32 = 71;
#[test]
#[ignore = "child process of the failed-commit fixture; its parent names the store"]
fn commit_child() {
    let path = std::path::PathBuf::from(std::env::var_os(COMMIT_PATH).unwrap());
    let memory = definition_at(&path).open().unwrap();
    let result = memory.execute(request(
        Input::Import(Import_Data {
            moment: Moment(9),
            text: Text("x".repeat(16 << 20)),
        }),
        9,
        Some("large"),
    ));
    std::process::exit(if result.is_ok() { 0 } else { FAILED_COMMIT });
}

// A commit the kernel refuses escapes as an error and changes nothing: execute returns no
// Committed (so no change reaches a subscriber) and the store reopens exactly as it was, still
// committing. Catches an execute that ignores the kernel's write result and reports the
// changes anyway, and a failed commit that leaves the store damaged or partly written.
#[test]
fn a_commit_the_kernel_refuses_reports_nothing_and_leaves_the_store_as_it_was() {
    let directory = TempDir::new().unwrap();
    let path = directory.path().join("state.matrix");
    let memory = definition_at(&path)
        .create(configuration(Sequence::AsReady))
        .unwrap();
    capture(&memory, "kept", 1, "kept text");
    start(&memory, "active", 2);
    let state = memory.inspect().unwrap();
    drop(memory);
    let blocks = std::fs::metadata(&path).unwrap().len() / 512 + 16;
    let status = std::process::Command::new("/bin/sh")
        .args([
            "-c",
            "ulimit -c 0; trap '' XFSZ; ulimit -f \"$1\" && exec \"$2\" --ignored --exact commit_child --test-threads 1",
            "sh",
        ])
        .arg(blocks.to_string())
        .arg(std::env::current_exe().unwrap())
        .env(COMMIT_PATH, &path)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()
        .unwrap();
    assert_eq!(status.code(), Some(FAILED_COMMIT), "{status}");
    let memory = definition_at(&path).open().unwrap();
    assert_eq!(memory.inspect().unwrap(), state);
    assert_eq!(
        standing(&memory),
        JobView::from([("active".to_string(), State::Recording)])
    );
    import(&memory, "after", 3, "after text");
}

// The publication crash fixture: the creation child runs under strace, which kills it with
// SIGKILL on entry to the chosen invocation of one system call, so the call never runs. The
// sweep kills at every linkat (publication is a hard link), every fsync (the staged file's
// sync, then the parent directory's after the link) and every fdatasync (the kernel's
// commits), until a run completes.
#[derive(Debug)]
struct InjectedRun {
    syscall: &'static str,
    invocation: u32,
    ending: Ending,
    final_path: FinalPath,
    staged: Vec<Stage>,
    parent: TempDir,
}
fn injected_runs(creator: &str, syscall: &'static str) -> Vec<InjectedRun> {
    use std::os::unix::process::ExitStatusExt;
    let executable = std::env::current_exe().unwrap();
    let mut runs = Vec::new();
    for invocation in 1..=64 {
        let parent = TempDir::new().unwrap();
        let path = parent.path().join("state.matrix");
        let status = std::process::Command::new("strace")
            .args(["-f", "-qq", "-o", "/dev/null"])
            .arg(format!("--trace={syscall}"))
            .arg(format!("--inject={syscall}:signal=KILL:when={invocation}"))
            .arg(&executable)
            .args([
                "--ignored",
                "--exact",
                "creation_child",
                "--test-threads",
                "1",
            ])
            .env(CREATION_PATH, &path)
            .env(CREATOR, creator)
            .current_dir(parent.path())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null())
            .status()
            .unwrap();
        let ending = match (status.code(), status.signal()) {
            (Some(0), _) => Ending::Completed,
            (None, Some(9)) | (Some(137), _) => Ending::Killed,
            _ => panic!(
                "creation child under strace ended otherwise at {syscall} {invocation}: {status}"
            ),
        };
        let staged = std::fs::read_dir(parent.path())
            .unwrap()
            .map(|entry| entry.unwrap().path().join("state.matrix"))
            .filter(|staged| staged.is_file())
            .map(|staged| stage(&staged))
            .collect();
        let completed = ending == Ending::Completed;
        let final_path = final_path(&path);
        // The sweep's own record, shown by the check that runs it with --nocapture.
        eprintln!(
            "{creator} {syscall} {invocation}: {ending:?}, final {final_path:?}, staged {staged:?}"
        );
        runs.push(InjectedRun {
            syscall,
            invocation,
            ending,
            final_path,
            staged,
            parent,
        });
        if completed {
            return runs;
        }
    }
    panic!("no creation completed under {syscall} injection: {runs:?}")
}

// RC1, the window a file-size limit cannot reach: a process killed after the record commits
// and before publication, or after publication and before the directory sync (the executor's
// own seam for it, store.rs's exit_after_initial_commit, is a private unit test and is not
// reachable from here; strace kills the real create at the system call instead). Every killed
// creation leaves the final path absent (open answers MissingStore and a retry creates a
// complete store) or complete (it opens with the created configuration and commits); never
// stamped-only, empty or damaged. The sweep must show both windows: a kill at linkat with the
// staged file Recorded and the final path absent, and a kill after the link with the final path
// complete. Catches a creation that links or renames before the record commits, one that
// publishes an incomplete file, and one whose interrupted staging blocks a later creation.
// Needs strace, so it is ignored here and run by the flake's publication-crash check.
#[test]
#[ignore = "needs strace; run by checks.publication-crash"]
fn a_crash_after_the_record_commits_and_before_publication_leaves_the_final_path_absent_or_complete()
 {
    let runs: Vec<InjectedRun> = ["linkat", "fsync", "fdatasync"]
        .into_iter()
        .flat_map(|syscall| injected_runs("producer", syscall))
        .collect();
    assert!(
        runs.iter().any(|run| run.syscall == "linkat"
            && run.ending == Ending::Killed
            && run.final_path == FinalPath::Absent
            && run.staged == [Stage::Recorded]),
        "no kill between the record's commit and publication: {runs:?}"
    );
    assert!(
        runs.iter()
            .any(|run| run.ending == Ending::Killed && run.final_path == FinalPath::Complete),
        "no kill after publication: {runs:?}"
    );
    for run in &runs {
        let path = run.parent.path().join("state.matrix");
        match run.final_path {
            FinalPath::Absent => {
                assert_ne!(
                    run.ending,
                    Ending::Completed,
                    "{} {} completed without publishing",
                    run.syscall,
                    run.invocation
                );
                assert!(
                    matches!(definition_at(&path).open(), Err(Error::MissingStore)),
                    "{run:?}"
                );
                let retried = definition_at(&path)
                    .create(configuration(Sequence::AsRecorded))
                    .unwrap();
                start(&retried, "after", 1);
                let state = retried.inspect().unwrap();
                drop(retried);
                assert_eq!(
                    definition_at(&path).open().unwrap().inspect().unwrap(),
                    state
                );
            }
            FinalPath::Complete => {
                let memory = definition_at(&path).open().unwrap();
                import(&memory, "after", 1, "after text");
                let state = memory.inspect().unwrap();
                drop(memory);
                assert_eq!(
                    definition_at(&path).open().unwrap().inspect().unwrap(),
                    state
                );
            }
            FinalPath::Incomplete(_) => panic!("an incomplete final path: {run:?}"),
        }
    }
    // The fixture's own discrimination: the deliberately wrong direct creator, killed at its
    // kernel commits, leaves an incomplete final path, so the sweep reaches a window that
    // matters and the assertions above cannot pass vacuously.
    assert!(
        injected_runs("direct", "fdatasync")
            .iter()
            .any(|run| run.ending == Ending::Killed
                && matches!(run.final_path, FinalPath::Incomplete(_))),
        "the sweep never caught the direct creator"
    );
}
