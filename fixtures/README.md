# Fixtures

Store files earlier Listeners wrote, kept as bytes. Each directory holds `listener.memory`, the
name those Listeners gave their store; the tests copy it into a scratch directory and open
`listener.matrix` beside it.

| directory | what it is | made by |
|---|---|---|
| `listener-1.1.0/` | a store Listener 1.1.0 wrote: kernel schema 2, table `listener`, row `state`; jobs `kept` and `imported`, a delivery claim, three tries on `kept` | `writer-1.1.0/` |
| `schema-one/` | a store Listener 1.0.x wrote: kernel schema 1 | `writer/`, `schema-one` |
| `future-schema/` | a store stamped with kernel schema 3, holding no table | `writer/`, `future-schema` |
| `malformed-row/` | a store at kernel schema 2 whose `state` row in `listener` is a string, not a Listener record | `writer/`, `malformed-row` |
| `wording-1.2.datom` | not a store: the words Listener 1.2.0 showed, as a `Wording` datom, the file Listener 1.3.0's upgrade decodes for a store from before the words were kept | copied unchanged from `crates/listener-memory/upgrade/wording-1.2.datom` of the Listener repository (it is also `flows/b2bd26/wording-1.2.datom`); `tests/scenarios.rs` reads it and compares it with the words written out in `tests/support/mod.rs`; since Listener 1.5.0 the Wording ends its failure wording with the nothing-heard phrase, which this 1.2.0 file does not hold, so the test writes `[ Said.«No speech was heard in the audio.» ]` into it, at the end of the failure wording, before decoding (the phrase an upgrade adds from `upgrade/nothing-heard-1.5.datom`) |

`listener-1.1.0/listener.memory` has sha256
`40215520aa5665892f383ec19fecc47b0606f195df589cf381dff8f04f9b8efa`. It is the only copy of that store: Listener's own tests no longer read it.

## writer

`writer/` is a standalone project (its own `[workspace]`, not a dependency of this package) on
the old graph: listener-memory 0.1.0 (listener rev ecd10fb6), listener-library 9233d4df,
translator cb4f6f4e and the `memory` kernel e78519c2. Its signal carries `links = "signal"`, as
the train's does, so it cannot be a dependency here. To make the three files again, from a
directory of your own for the build output:

```sh
cd fixtures/writer
CARGO_TARGET_DIR=<scratch> cargo build
for kind in schema-one future-schema malformed-row; do
  mkdir -p ../$kind && rm -f ../$kind/listener.memory
  <scratch>/debug/listener-store-writer $kind ../$kind/listener.memory
done
```

The three files were made this way once, and are committed; the tests never build the writer.

## writer-1.1.0

`writer-1.1.0/` is a standalone project (its own `[workspace]`, not a dependency of this package;
the package is `listener-1-1-0-store-writer`) on Listener 1.1.0's own graph: listener rev 44d56b9,
listener-library 4b267c0, translator 20de302 and nexus 681a99b. That graph cannot share a lock
with the train. The writer calls 1.1.0's own `MemoryDefinition::create` and `execute`: a turn at
100 (job `kept`), its interrupt at 101, a hearing at 102 (transcript `kept text`, provider
`provider-1`, three tries: `Unanswered`, `Unsubmitted`, `Failure("closed")`) and an import at 103
(job `imported`, text `imported text`, moment 90). To make the file again, from a directory of your
own for the build output:

```sh
cd fixtures/writer-1.1.0
cargo update -p redb --precise 4.3.0    # 1.1.0's lock; any redb 4 reads it
CARGO_TARGET_DIR=<scratch> cargo run -- <scratch>/listener.memory
```

then copy the file to `listener-1.1.0/listener.memory`. The file was made this way once and is
committed; the tests never build the writer. Listener reads the same row with its own frozen copy
of 1.1.0's types (`previous.ethos` of `listener-memory`), so the scenarios here are what proves
that those types and the current ones agree on the stored bytes.
