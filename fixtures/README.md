# Fixtures

Store files earlier Listeners wrote, kept as bytes. Each directory holds `listener.memory`, the
name those Listeners gave their store; the tests copy it into a scratch directory and open
`listener.matrix` beside it.

| directory | what it is | made by |
|---|---|---|
| `listener-1.1.0/` | a store Listener 1.1.0 wrote: kernel schema 2, table `listener`, row `state`; jobs `kept` and `imported`, a delivery claim, three tries on `kept` | `writer-1.1.0` of the Listener repository at ad539dc (Listener 1.2.0), `crates/listener-memory/tests/fixtures/writer-1.1.0`, built on Listener 1.1.0's own graph (listener rev 44d56b9); copied unchanged from `crates/listener-memory/tests/fixtures/listener-1.1.0/listener.memory` at ad539dc |
| `schema-one/` | a store Listener 1.0.x wrote: kernel schema 1 | `writer/`, `schema-one` |
| `future-schema/` | a store stamped with kernel schema 3, holding no table | `writer/`, `future-schema` |
| `malformed-row/` | a store at kernel schema 2 whose `state` row in `listener` is a string, not a Listener record | `writer/`, `malformed-row` |

`listener-1.1.0/listener.memory` has sha256
`40215520aa5665892f383ec19fecc47b0606f195df589cf381dff8f04f9b8efa`. Its writer is not kept here:
it lives with the file's source in the Listener repository, and the file is that source's, byte
for byte.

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
