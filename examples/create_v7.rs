//! Write a format-7 fixture with the pinned 5.0.4 memory, for the runtime rig.
use datom_codec::{Actualizing, Budget, Potential};
use listener_library::{Configuration, JobId, Moment, Text};
use listener_memory::{CreatingMemory, ExecutingMemory, MemoryDefinition, operations};
use std::io::{self, Read};
use std::path::PathBuf;

fn main() {
    let mut input = String::new();
    io::stdin().read_to_string(&mut input).unwrap();
    let configuration = Potential::<Configuration>::from(input.trim())
        .actualize(&mut Budget {
            remaining: input.len().try_into().unwrap(),
            reader: input.len().try_into().unwrap(),
            depth: 0,
            maximum_depth: 64,
        })
        .expect("typed fixture configuration");
    let mut memory = MemoryDefinition {
        path: PathBuf::from("listener.matrix"),
    }
    .create(configuration)
    .expect("create format 7 store");
    memory
        .execute(operations::Execution {
            input: operations::Input::Import(operations::Import_Data {
                moment: Moment(100),
                text: Text("format seven text".into()),
            }),
            moment: Moment(101),
            job_id_option: Some(JobId("00000000000000000000000000000001".into())),
        })
        .expect("seed format 7 history");
}
