# vo-postgres

A PostgreSQL client for [vo](https://github.com/d4n-larsson/volang), written in vo on `std.tcp` and
`std.crypto`. It has the names and shapes of `std.sqlite` (`sql`, `exec`, `query`, `transaction`, the
column readers), `atomically` for a transaction whose function gives nothing back, TLS with a verified server by default, and SCRAM-SHA-256 sign-in.

## Add it

```text
vo package main.vo postgres https://github.com/d4n-larsson/vo-postgres#src
```

The package needs `net` (it connects to the server) and `entropy` (the random part of signing in).

## Use it

```text
import postgres.client;

fn main() -> result[void] uses console, net("db.internal:5432"), entropy {
    let db = try client.connect(new client.Options {
        host: "db.internal",
        port: 5432,
        database: "app",
        user: "app",
        password: "...",
        plain_text: false,
        connect_ms: 10000,
        statement_ms: 30000
    });
    ...
}
```

`vo doc postgres.client` lists every item. Statements are `sql("...")` with `?` parameters; every
failure is an `err` whose first word says its kind (`constraint`, `readonly`, `busy`, `error`, `auth`,
`tls`, `timeout`, `connection`, `protocol`).

## Notifications

Listening and notifying are statements: `exec(db, sql("listen notes"), ...)` and
`query(db, sql("select pg_notify('notes', ?)"), [Value.text("42")])`. `wait_notification(db, ms)`
waits for the next one on a connection that listens: `some` with its channel and payload, or `none`
when `ms` passed, after which the connection is as it was. A service that pushes changes to browsers
holds one connection per stream (`std.sse`), as `tests/notify-stream/main.vo` does:

```text
fn follow[D: effects](db: client.Database[uses D], s: sse.EventStream[uses serve]) -> result[void]
    uses serve, D {
    let _ = try client.exec(db, client.sql("listen notes"), new list[client.Value]);
    while true {
        match try client.wait_notification(db, 20000) {
            case some(n) {
                let e = new sse.StreamEvent { name: "note", data: n.payload, id: "" };
                try map_err(sse.send_event(s, e), sse.stream_error_text);
            }
            case none {
                try map_err(sse.keep_alive(s), sse.stream_error_text);
            }
        }
    }
}
```

The keep-alive is how the loop learns that the browser left. Any `err` of the wait but a wrong `ms`
or a call inside `transaction` closes the connection; the stream ends, the browser's `EventSource`
connects again, and the service connects and listens again.

What to know:

- Each open stream holds one worker and one database connection. Keep the stream route's `max_open`
  (at most 63) under the worker count and under the server's `max_connections`.
- The server keeps nothing for a connection that was not listening: send the current state when a
  stream opens, then the notifications.
- A notification sent inside a transaction arrives when it commits, and never when it rolls back;
  equal ones of one transaction arrive once. A connection also hears its own.
- Give the listening connection nothing else to do. Notifications that come while it runs a statement
  are kept for the next waits, up to 1,000; with one more the connection is closed, and every call on
  it says `connection: closed: more than 1000 notifications were not read (call wait_notification)`.
- A notice or a setting change from the server starts the wait's time limit again.

## Tests

```text
VO=/path/to/vo python3 tests/postgres.py
```

`VO` names the vo binary (default: `vo` on `PATH`). These groups need no database: they run the
package's own tests and talk to a scripted peer, `tests/postgres_server.py`. With `--server` the script
also runs against a real PostgreSQL named by `VO_PG_TEST=host:port:database:user:password` (default
`127.0.0.1:54329:vo:vo:secret`):

```text
docker run -d -e POSTGRES_PASSWORD=secret -e POSTGRES_USER=vo -e POSTGRES_DB=vo -p 127.0.0.1:54329:5432 postgres:17
VO=/path/to/vo VOLANG=/path/to/volang python3 tests/postgres.py --server
```

The `notify` group (scripted peer) and the `listen` group (real server) cover notifications; `listen`
also runs `tests/notify-stream` and takes about four minutes (1,000 waits of 200 ms).

The `move` group runs `tests/notes-api`, which connects to `127.0.0.1:54329` whatever `VO_PG_TEST`
says, ends the user's other connections there and drops the table `notes`: run it only against a
database made for these tests.

`VOLANG` names a checkout of volang: the `move` group compares `tests/notes-api` with the SQLite form
of the same service, volang's `examples/notes-api`. Without it that comparison is skipped.

## Migrations

A program keeps its schema as numbered SQL files in `migrations/SET/` beside its entry file, as with
`std.sqlite`, and brings the database up to date with the same four functions:

```text
import postgres.client;
import std.migrations;

let applied = try client.migrate(db, migrations.named("store"));
```

`migrate` applies each file the database lacks, in number order, each in a transaction of its own
together with its row in the table `vo_migrations` (the set, number, name, SHA-256, `run` or
`taken_over`, and when). Each transaction first takes the advisory lock `pg_advisory_xact_lock(7623198501)`,
waiting up to 60 s (`lock_timeout`), so instances starting together apply each file once. A file is sent
as one simple query, so it may hold many statements, `$$` bodies and triggers. A file that fails leaves
nothing of itself: `failed: NAME line N: error: 42601 ...` (the line when the server names a position).
`migrate_to(db, set, n)` stops after file `n`; `migration_status(db, set)` names the missing files and
changes nothing; `take_over(db, set, n)` notes files 1 to `n` as applied without running them.

A database whose tables a script made (kvitter's `db/migrate.sh`): move the files to
`migrations/kvitter/` beside the entry file, unchanged, and call `take_over(db, migrations.named("kvitter"), 31)`
once (a command of the program's own); from then on `migrate` applies the files after 31. The script's
`schema_migrations` is not touched: kvitter's `kvitter migrate` (`store.migrate`) takes over a
database that still has it, at its row count, and its file 0032 drops it.

The `migrations` group (`--server`) covers the four functions and 8 processes migrating at once; the
`kvitter` group replays kvitter's move on a throwaway `postgres:17.12` container: its first 31 files
by its old script, taken over at 31, then `migrate`, against all of them by `migrate` on a second
database, and compares their schema dumps (needs docker and `KVITTER`, a kvitter checkout).

## Releases

A version is a tag `vMAJOR.MINOR.PATCH`. The package is the folder `src/`. The tag 0.1.0 is older
than that and has its files at the top: pin it without `#src`. The package imports only `std`, so it
has no `vo.packages`.

- **0.6.1** (needs vo 0.17.0): a statement costs less to send, long ones most. Nothing else changes.
- **0.6.0** (needs vo 0.17.0, for `std.migrations`): `migrate`, `migrate_to`, `migration_status` and
  `take_over`, as in `std.sqlite`.
- **0.5.0** (needs vo 0.12.0): `atomically(db, f)` is `transaction` for an `f` that returns
  `result[void]`, which vo 0.13.0 refuses as `transaction`'s `T` (E0301).
- **0.4.0** (needs vo 0.12.0, for `std.json`'s `from_row`):
  - `query_as` and `row_as` give rows as records, a field per column, as in `std.sqlite`:
    `let found: list[Invite] = try query_as(db, sql("select ..."), [])`. A `bool` field takes a
    boolean column, an `option.Option[V]` field one that can be NULL.
  - `int_list` and `text_list` make one parameter of a list, for an array column or
    `where id = any(?)`.
- **0.3.0**: `wait_notification` and `Notification` (LISTEN/NOTIFY). `Database` has a new field: a
  program that builds one with `new` adds `waiting: new list[Notification]`.
