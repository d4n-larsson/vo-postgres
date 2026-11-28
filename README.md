# vo-postgres

A PostgreSQL client for [vo](https://github.com/d4n-larsson/volang), written in vo on `std.tcp` and
`std.crypto`. It has the names and shapes of `std.sqlite` (`sql`, `exec`, `query`, `transaction`, the
column readers), TLS with a verified server by default, and SCRAM-SHA-256 sign-in.

## Add it

```text
vo package main.vo postgres https://github.com/d4n-larsson/vo-postgres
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

## Releases

A version is a tag `vMAJOR.MINOR.PATCH`. The package imports only `std`, so it has no `vo.packages`.
