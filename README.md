# vo-postgres

A PostgreSQL client for [vo](https://github.com/d4n-larsson/volang), written in vo on `std.tcp` and
`std.crypto`. It has the names and shapes of `std.sqlite` (`sql`, `exec`, `query`, `transaction`, the
column readers), TLS with a verified server by default, and SCRAM-SHA-256 sign-in.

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

`VOLANG` names a checkout of volang: the `move` group compares `tests/notes-api` with the SQLite form
of the same service, volang's `examples/notes-api`. Without it that comparison is skipped.

## Releases

A version is a tag `vMAJOR.MINOR.PATCH`. The package is the folder `src/`. The tag 0.1.0 is older
than that and has its files at the top: pin it without `#src`. The package imports only `std`, so it
has no `vo.packages`.
