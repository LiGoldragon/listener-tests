# Fixture

`listener-1.6.0/listener.matrix` is a store of format 5 (`listener-state-v5`), kept as bytes; its sha256 is
`f8c004b7bc828fa3a2951cd4007ff616fed53806af6478f6a59746d512ec56f5`.

It was written once by Listener 1.6.0's own memory crate (listener rev 752e60e8), through its `create` and
`execute`: an `Admit` at 100 (job `kept`), its `Interrupt` at 101, a `Record` at 102 that heard its text
after three failed tries (`Unanswered`, `Unsubmitted`, `ServiceStatus(503)`), and an `Import` at 103 (job
`imported`, moment 90). That crate cannot share a lock with the current one, so it is no dependency here.

A store older than format 5 is brought to it by Listener 1.6.1, and is not tested here.
