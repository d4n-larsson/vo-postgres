#!/usr/bin/env python3
"""The tests of the postgres package.

  postgres.py                 the groups that need no database (part of `make test`):
                              unit, connect, auth, failures, fuzz, replay, parity, docs, notify
  postgres.py --server        also query, types, tx, hostile, move, listen, records against a real PostgreSQL:
                              VO_PG_TEST=host:port:database:user:password
                              (default 127.0.0.1:54329:vo:vo:secret, `docker run -d -e POSTGRES_PASSWORD=secret
                              -e POSTGRES_USER=vo -e POSTGRES_DB=vo -p 127.0.0.1:54329:5432 postgres:17`)
  postgres.py --group NAME    one group (kvitter: kvitter's migrations on a throwaway postgres:17.12 container,
                              needs docker and KVITTER, a kvitter checkout)
  postgres.py --full          fuzz with 10,000 seeds instead of 300 (SC-006)
  postgres.py --server --time SC-007: connect, 100,000 rows read, 10,000 rows inserted (timing)

Each case writes a small vo program into a temporary project that has the package pinned, runs it
with the vo binary named by VO (default: `vo` on PATH) and compares what it prints. The groups without a
database talk to tests/postgres_server.py, a scripted peer. The move group also compares
tests/notes-api with the SQLite form of the same service, examples/notes-api of a volang checkout
named by VOLANG; without VOLANG that comparison is skipped.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from module_form import text_migrate  # noqa: E402  the programs below are written per item, then put in the module form

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VO = os.environ.get("VO", "vo")
VOLANG = os.environ.get("VOLANG")  # a volang checkout, for the move group's comparison
SLOW = 20 if any(a in VO + os.environ.get("VO_BIN", "") for a in ("aarch64", "riscv64")) else 1  # under qemu
CA = os.path.join(ROOT, "tests", "tls", "certs", "test-ca.pem")
SERVER = os.path.join(ROOT, "tests", "postgres_server.py")
PACKAGE = os.path.join(ROOT, "src")
MODULES = ["statement", "wire", "values", "scram", "link", "signin", "exchange", "client"]
failures = []
cases = 0

ITEMS = ["Changes", "Database", "Notification", "Options", "Row", "Statement", "Value", "atomically", "bytes_column", "close", "connect",
         "exec", "float_column", "int_column", "int_list", "is_null", "migrate", "migrate_to", "migration_status", "parse_sql", "query", "query_as", "row_as", "sql", "take_over", "text_column", "text_list", "time_column",
         "transaction", "value_column", "wait_notification"]
PRELUDE = "".join(f"import postgres.client.{n};\n" for n in ITEMS) + """import std.bytes;

fn options(port: int, password: str, plain: bool, ms: int) -> Options {
    return new Options {
        host: "{HOST}",
        port: port,
        database: "{DB}",
        user: "{USER}",
        password: password,
        plain_text: plain,
        connect_ms: ms,
        statement_ms: ms
    };
}

fn shown(v: Value) -> str {
    match v {
        case integer(i) {
            return "integer " + str(i);
        }
        case real(f) {
            return "real " + str(f);
        }
        case text(s) {
            return "text " + s;
        }
        case blob(b) {
            return "blob " + bytes.to_hex(b);
        }
        case null {
            return "null";
        }
    }
}

fn did(r: result[Changes]) -> str {
    match r {
        case ok(c) {
            return "changed " + str(c.changed) + " last_id " + str(c.last_id);
        }
        case err(e) {
            return e;
        }
    }
}

fn rows(r: result[list[Row]]) -> str {
    match r {
        case ok(rs) {
            var lines = new list[str];
            for row in rs {
                var cells = new list[str];
                for i in 0..len(row.columns) {
                    push(cells, row.columns[i] + "=" + shown(row.values[i]));
                }
                push(lines, join(cells, ", "));
            }
            return str(len(rs)) + " rows: " + join(lines, " | ");
        }
        case err(e) {
            return e;
        }
    }
}

fn none() -> list[Value] {
    return new list[Value];
}
"""

# A program: `work` runs on an open connection; `main` connects with OPTIONS.
PROGRAM = PRELUDE + """
{EXTRA}
fn work[D: effects](db: Database[D]) uses console, D {
{BODY}
}

fn main() uses console, net("{HOST}:{P}"), entropy {
    match connect({OPTIONS}) {
        case ok(db) {
            print("connected");
            work(db);
            close(db);
        }
        case err(e) {
            print(e);
        }
    }
}
"""


def case(name, ok, detail=""):
    global cases
    cases += 1
    if not ok:
        failures.append(name)
        print(f"FAIL {name}: {detail}")


def lines(name, got, want):
    case(name, got == want, f"\n  got:  {got}\n  want: {want}")


class Peer:
    """tests/postgres_server.py with a script, on a free port."""

    def __init__(self, script, *args):
        self.p = subprocess.Popen([sys.executable, SERVER, script] + list(args), stdout=subprocess.PIPE, text=True)
        self.port = int(self.p.stdout.readline().split()[1])

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.stop()

    def stop(self):
        if self.p.poll() is None:
            self.p.kill()
        self.p.wait()
        self.p.stdout.close()


class Target:
    """Where programs connect: the scripted peer on 127.0.0.1, or the real server of VO_PG_TEST."""

    def __init__(self, host="127.0.0.1", port=0, db="vo", user="vo", password="secret"):
        self.host, self.port, self.db, self.user, self.password = host, port, db, user, password


def real():
    host, port, db, user, password = os.environ.get("VO_PG_TEST", "127.0.0.1:54329:vo:vo:secret").split(":", 4)
    return Target(host, int(port), db, user, password)


def program(body, t, options=None, extra="", ms=5000, plain=True, password=None, template=PROGRAM):
    password = t.password if password is None else password
    options = options or f'options({t.port}, "{password}", {"true" if plain else "false"}, {ms * SLOW})'
    src = template.replace("{EXTRA}", extra).replace("{BODY}", body).replace("{OPTIONS}", options)
    return src.replace("{HOST}", t.host).replace("{P}", str(t.port)).replace("{DB}", t.db).replace("{USER}", t.user)


def vo(d, words, timeout=120):
    r = subprocess.run([VO] + words, cwd=d, capture_output=True, text=True, timeout=timeout * SLOW)
    return r.returncode, r.stdout.splitlines(), r.stderr


def run(d, src, name="p.vo", extra=(), timeout=120):
    with open(os.path.join(d, name), "w") as f:
        f.write(text_migrate(src)[0])
    return vo(d, ["run", "--timeout", str(max(60, timeout - 60) * SLOW)] + list(extra) + [name], timeout)


def project():
    """A temporary project with the package pinned as `postgres` (in pkg/postgres)."""
    d = tempfile.mkdtemp(prefix="vo-postgres-")
    os.makedirs(os.path.join(d, "pkg", "postgres"))
    for m in MODULES:
        shutil.copy(os.path.join(PACKAGE, m + ".vo"), os.path.join(d, "pkg", "postgres"))
    with open(os.path.join(d, "main.vo"), "w") as f:
        f.write("fn main() {\n}\n")
    code, out, err = vo(d, ["package", "main.vo", "postgres", "pkg/postgres"])
    if code != 0:
        print("FAIL cannot pin the package:", out, err)
        sys.exit(1)
    return d


# ---------------------------------------------------------------- unit: the package's own test items

def group_unit(d):
    for m in MODULES:
        code, out, err = vo(d, ["test", f"pkg/postgres/{m}.vo"])
        last = out[-1] if out else ""
        case(f"unit/{m}", code == 0 and re.fullmatch(r"\d+ passed, 0 failed", last) is not None,
             f"{code} {last} {[l for l in out if l.startswith('FAIL')]} {err[-300:]}")
    code, out, err = vo(d, ["fmt", "--check"] + [f"pkg/postgres/{m}.vo" for m in MODULES])
    case("unit/formatted", code == 0, " ".join(out))
    code, out, err = vo(d, ["check", "pkg/postgres/client.vo"])
    warnings = [l for l in out if "warning[" in l and "W0504" not in l]
    case("unit/no warnings", code == 0 and not warnings, f"{code} {warnings}")


# ---------------------------------------------------------------- query, types (a real server)

QUERY = """    print(did(exec(db, sql("drop table if exists vo_notes"), none())));
    print(did(exec(db, sql("create table vo_notes (id serial primary key, body text not null unique, done boolean)"), none())));
    print(did(exec(db, sql("insert into vo_notes (body, done) values (?, ?), (?, ?), (?, ?)"),
        [Value.text("one"), Value.integer(0), Value.text("it's; -- ? $1"), Value.integer(1), Value.text("three"), Value.null])));
    print(rows(query(db, sql("select id, body, done from vo_notes where id >= ? order by id"), [Value.integer(2)])));
    print(did(exec(db, sql("update vo_notes set done = ? where id < ?"), [Value.integer(1), Value.integer(10)])));
    print(rows(query(db, sql("insert into vo_notes (body) values (?), (?) returning id"), [Value.text("a"), Value.text("b")])));
    print(did(exec(db, sql("insert into vo_notes (body) values (?)"), [Value.text("one")])));
    print(rows(query(db, sql("select count(*) as n from vo_notes"), none())));
    print(rows(query(db, sql("select 1 as x where false"), none())));
    print(rows(query(db, sql("select nope from vo_notes"), none())));
    print(did(exec(db, sql("select ?, ?"), [Value.integer(1)])));
    print(did(exec(db, sql("select 1; select 2"), none())));
    print(did(exec(db, sql("select $1"), none())));
    print(rows(query(db, sql("select ?::text as a, 'x ?? y' as b, '?' as c"), [Value.text("p")])));
    match query(db, sql("select id, body, done, null::int as missing from vo_notes where id = ?"), [Value.integer(1)]) {
        case ok(rs) {
            print(str(int_column(rs[0], "id") == ok(1)) + " " + str(text_column(rs[0], "body") == ok("one")));
            print(str(int_column(rs[0], "body") == err("body is text, not integer")));
            print(str(text_column(rs[0], "id") == err("id is integer, not text")));
            print(str(is_null(rs[0], "missing") == ok(true)) + " " + str(is_null(rs[0], "id") == ok(false)));
            print(str(int_column(rs[0], "missing") == err("missing is null, not integer")));
            print(str(int_column(rs[0], "nope") == err("no column `nope`")));
        }
        case err(e) {
            print(e);
        }
    }
    print(did(exec(db, sql("drop table vo_notes"), none())));"""
QUERY_OUT = [
    "connected",
    "changed 0 last_id 0",
    "changed 0 last_id 0",
    "changed 3 last_id 0",
    "2 rows: id=integer 2, body=text it's; -- ? $1, done=integer 1 | id=integer 3, body=text three, done=null",
    "changed 3 last_id 0",
    "2 rows: id=integer 4 | id=integer 5",
    'constraint: 23505 duplicate key value violates unique constraint "vo_notes_body_key"',
    "1 rows: n=integer 5",
    "0 rows: ",
    'error: 42703 column "nope" does not exist (at position 8)',
    "error: the statement has 2 parameters, and 1 values were given",
    "error: one statement per sql",
    "error: write parameters as ?, not $1",
    "1 rows: a=text p, b=text x ?? y, c=text ?",  # (inside a string `??` is two characters)
    "true true", "true", "true", "true true", "true", "true",
    "changed 0 last_id 0",
]

TYPES = """    print(rows(query(db, sql("select 1::smallint as a, 2::integer as b, 9007199254740993::bigint as c, true as d, false as e"), none())));
    print(rows(query(db, sql("select 1.5::real as a, 0.1::double precision as b, 1e300::double precision as c, 'NaN'::double precision as d, '-Infinity'::real as e"), none())));
    print(rows(query(db, sql("select 'héllo'::text as a, 'v'::varchar(5) as b, 'c'::char(3) as c, ''::text as d"), none())));
    print(rows(query(db, sql("select '\\\\x00ff10'::bytea as a, ''::bytea as b"), none())));
    print(rows(query(db, sql("select 12345678901234567890.123456789::numeric as a, 0.10::numeric(10,2) as b"), none())));
    print(rows(query(db, sql("select '2026-11-23 10:00:00.123456+02'::timestamptz as a, '2026-11-23 10:00:00'::timestamp as b, '2026-11-23'::date as c, '10:00:00'::time as d"), none())));
    print(rows(query(db, sql("select 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'::uuid as a, '{\\"k\\": [1, 2]}'::jsonb as b, array[1, 2, 3] as c, '1 day 02:00:00'::interval as d"), none())));
    print(rows(query(db, sql("select null as a, null::int as b, null::text as c"), none())));
    print(rows(query(db, sql("select ?::bigint as a, ?::double precision as b, ?::text as c, ?::bytea as d, ?::int as e, ?::boolean as f, ?::numeric as g"),
        [Value.integer(-42), Value.real(2.5), Value.text("téxt"), Value.blob(bytes.from_ints([0, 255, 39, 92])), Value.null, Value.integer(1), Value.text("1.10")])));
    print(rows(query(db, sql("select ?::timestamptz as a, ?::int as b"), [Value.text("2026-11-23T10:00:00.500Z"), Value.text("12")])));
    print(rows(query(db, sql("select ?::int as a"), [Value.text("abc")])));
    print(rows(query(db, sql("select ?::text as a"), [Value.text("a" + chr(0) + "b")])));
    match query(db, sql("select '2026-11-23 10:00:00.123456+00'::timestamptz as a, '1970-01-02'::date as b, now() as c, 1.5::double precision as d"), none()) {
        case ok(rs) {
            print(str(time_column(rs[0], "a") == ok(1795428000123)) + " " + str(time_column(rs[0], "b") == ok(86400000)));
            match time_column(rs[0], "c") {
                case ok(ms) {
                    print(str(ms > 1700000000000));
                }
                case err(e) {
                    print(e);
                }
            }
            print(str(float_column(rs[0], "d") == ok(1.5)) + " " + str(time_column(rs[0], "d") == err("d is real, not a date or time")));
        }
        case err(e) {
            print(e);
        }
    }"""
TYPES_OUT = [
    "connected",
    "1 rows: a=integer 1, b=integer 2, c=integer 9007199254740993, d=integer 1, e=integer 0",
    "1 rows: a=real 1.5, b=real 0.1, c=real 1" + "0" * 300 + ".0, d=text NaN, e=text -Infinity",
    "1 rows: a=text héllo, b=text v, c=text c  , d=text ",
    "1 rows: a=blob 00ff10, b=blob ",
    "1 rows: a=text 12345678901234567890.123456789, b=text 0.10",
    "1 rows: a=text 2026-11-23 08:00:00.123456+00, b=text 2026-11-23 10:00:00, c=text 2026-11-23, d=text 10:00:00",
    '1 rows: a=text a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11, b=text {"k": [1, 2]}, c=text {1,2,3}, d=text 1 day 02:00:00',
    "1 rows: a=null, b=null, c=null",
    "1 rows: a=integer -42, b=real 2.5, c=text téxt, d=blob 00ff275c, e=null, f=integer 1, g=text 1.10",
    "1 rows: a=text 2026-11-23 10:00:00.5+00, b=integer 12",
    'error: 22P02 invalid input syntax for type integer: "abc"',
    "error: text with a zero byte cannot be stored: pass it as a blob",
    "true true", "true", "true true",
]


def group_query(d):
    t = real()
    code, out, err = run(d, program(QUERY, t))
    lines("query/store and read", (code, out), (0, QUERY_OUT))


def group_types(d):
    t = real()
    code, out, err = run(d, program(TYPES, t))
    lines("types/every kind in and out", (code, out), (0, TYPES_OUT))


# ---------------------------------------------------------------- rows as records, lists as parameters (a real server)

RECORDS_EXTRA = """import std.option;

record Note {
    id: int;
    body: str;
    done: option.Option[bool];
    score: float;
    data: bytes;
}
"""

RECORDS = """    print(did(exec(db, sql("drop table if exists vo_recs"), none())));
    print(did(exec(db, sql("create table vo_recs (id serial primary key, body text not null, done boolean, score double precision not null, data bytea not null, tags text[] not null)"), none())));
    print(did(exec(db, sql("insert into vo_recs (body, done, score, data, tags) values (?, ?, ?, ?, ?), (?, ?, ?, ?, ?)"),
        [Value.text("one"), Value.integer(1), Value.real(1.5), Value.blob(bytes.from_ints([0, 255])), text_list(["a,b", "say \\"hi\\"", "NULL", "back\\\\slash", "{x}", ""]),
            Value.text("two"), Value.null, Value.integer(2), Value.blob(bytes.from_ints(new list[int])), text_list(new list[str])])));
    let found: result[list[Note]] = query_as(db, sql("select id, body, done, score, data from vo_recs order by id"), none());
    match found {
        case ok(notes) {
            for n in notes {
                print(str(n.id) + " " + n.body + " " + str(option.is_some(n.done)) + " " + str(n.done == option.Option.some(true)) + " " + str(n.score) + " " + bytes.to_hex(n.data));
            }
        }
        case err(e) {
            print(e);
        }
    }
    let bad: result[list[Note]] = query_as(db, sql("select id, body, 5 as extra, 'x' as score from vo_recs where id = 1"), none());
    match bad {
        case ok(_) {
            print("no problem?");
        }
        case err(e) {
            print(e);
        }
    }
    print(rows(query(db, sql("select id from vo_recs where id = any(?) order by id"), [int_list([2, 1, 7])])));
    print(rows(query(db, sql("select body from vo_recs where body = any(?)"), [text_list(["two", "x"])])));
    print(rows(query(db, sql("select tags[1] as a, tags[2] as b, tags[3] is null as c, tags[4] as d, tags[5] as e, tags[6] as f, cardinality(tags) as n from vo_recs order by id"), none())));
    print(rows(query(db, sql("select cardinality(?::int[]) as n"), [int_list(new list[int])])));
"""

RECORDS_OUT = [
    "connected",
    "changed 0 last_id 0",
    "changed 0 last_id 0",
    "changed 2 last_id 0",
    "1 one true true 1.5 00ff",
    "2 two false false 2.0 ",
    "extra: unknown field; score: expected number, got string; data: missing",  # (done, an Option, is none: vo 0.19.0)
    "2 rows: id=integer 1 | id=integer 2",
    "1 rows: body=text two",
    '2 rows: a=text a,b, b=text say "hi", c=integer 0, d=text back\\slash, e=text {x}, f=text , n=integer 6 | '
    "a=null, b=null, c=integer 1, d=null, e=null, f=null, n=integer 0",
    "1 rows: n=integer 0",
]


def group_records(d):
    t = real()
    code, out, err = run(d, program(RECORDS, t, extra=RECORDS_EXTRA))
    lines("records/rows as records, lists as parameters", (code, out), (0, RECORDS_OUT))


# ---------------------------------------------------------------- hostile parameters (a real server)

HOSTILE = """    print(did(exec(db, sql("drop table if exists vo_hostile"), none())));
    print(did(exec(db, sql("create table vo_hostile (n int primary key, s text)"), none())));
    let parts = ["'", "''", "\\"", ";", "--", "/*", "*/", "$$", "$1", "?", "??", "\\\\", "drop table vo_hostile", "\\n", "\\t",
        "é", "\\u{1F600}", "%", "_", "E'", "\\\\'", ")", "(", ", ", " or 1=1 ", "\\\\x", "null", "\\r"];
    var bad = 0;
    for n in 0..200 {
        var s = "";
        for k in 0..(1 + n % 5) {
            set s = s + parts[(n * 7 + k * 13 + n / 5) % len(parts)];
        }
        match exec(db, sql("insert into vo_hostile (n, s) values (?, ?)"), [Value.integer(n), Value.text(s)]) {
            case ok(_) {
            }
            case err(e) {
                print(e);
            }
        }
        match query(db, sql("select s from vo_hostile where n = ? and s = ?"), [Value.integer(n), Value.text(s)]) {
            case ok(rs) {
                if len(rs) != 1 or text_column(rs[0], "s") != ok(s) {
                    set bad = bad + 1;
                }
            }
            case err(e) {
                print(e);
            }
        }
    }
    print("mismatches " + str(bad));
    print(rows(query(db, sql("select count(*) as n from vo_hostile"), none())));
    print(did(exec(db, sql("drop table vo_hostile"), none())));"""


def group_hostile(d):
    t = real()
    code, out, err = run(d, program(HOSTILE, t))
    lines("hostile/200 strings as parameters come back byte for byte (SC-004)", (code, out),
          (0, ["connected", "changed 0 last_id 0", "changed 0 last_id 0", "mismatches 0", "1 rows: n=integer 200",
               "changed 0 last_id 0"]))
    code, out, err = run(d, program('    print("in");', t, password="wrong"))
    case("hostile/the real server refuses a wrong password", code == 0 and len(out) == 1 and out[0].startswith("auth: 28P01 "),
         f"{code} {out}")
    case("hostile/the wrong password is not in the error", "wrong" not in " ".join(out), str(out))


# ---------------------------------------------------------------- transactions (a real server)

TX_EXTRA = """
fn both[D: effects](db: Database[D], fail: bool) -> result[int] uses D {
    let _ = try exec(db, sql("update vo_stock set n = n - 1 where place = ?"), [Value.text("a")]);
    if fail {
        return err("out of stock");
    }
    let _ = try exec(db, sql("update vo_stock set n = n + 1 where place = ?"), [Value.text("b")]);
    return ok(7);
}

fn shown_int(r: result[int]) -> str {
    match r {
        case ok(n) {
            return "ok " + str(n);
        }
        case err(e) {
            return e;
        }
    }
}

fn shown_void(r: result[void]) -> str {
    match r {
        case ok() {
            return "ok";
        }
        case err(e) {
            return e;
        }
    }
}

fn stock[D: effects](db: Database[D]) -> str uses D {
    return rows(query(db, sql("select place, n from vo_stock order by place"), none()));
}
"""
TX = """    print(did(exec(db, sql("drop table if exists vo_stock"), none())));
    print(did(exec(db, sql("create table vo_stock (place text primary key, n int)"), none())));
    print(did(exec(db, sql("insert into vo_stock values ('a', 5), ('b', 5)"), none())));
    match connect({OPTIONS}) {
        case ok(other) {
            print(shown_int(transaction(db, fn() {
                let r = try both(db, false);
                print("inside, the other connection sees: " + stock(other));
                return ok(r);
            })));
            print("after: " + stock(other));
            print(shown_int(transaction(db, fn() => both(db, true))));
            print("after an err: " + stock(other));
            print(shown_int(transaction(db, fn() => transaction(db, fn() => ok(1)))));
            print(shown_int(transaction(db, fn() {
                print(did(exec(db, sql("insert into vo_stock values ('a', 1)"), none())));
                print(did(exec(db, sql("update vo_stock set n = 0"), none())));
                return ok(2);
            })));
            print("after a failed statement: " + stock(other));
            print(shown_void(atomically(db, fn() {
                let _ = try both(db, false);
                return ok();
            })));
            print(shown_void(atomically(db, fn() {
                let _ = try both(db, true);
                return ok();
            })));
            print(shown_void(atomically(db, fn() => atomically(db, fn() => ok()))));
            print("after atomically: " + stock(other));
            print(did(exec(db, sql("update vo_stock set n = 9 where place = 'a'"), none())));
            close(other);
        }
        case err(e) {
            print(e);
        }
    }
    print(did(exec(db, sql("drop table vo_stock"), none())));"""
TX_OUT = [
    "connected",
    "changed 0 last_id 0", "changed 0 last_id 0", "changed 2 last_id 0",
    "inside, the other connection sees: 2 rows: place=text a, n=integer 5 | place=text b, n=integer 5",
    "ok 7",
    "after: 2 rows: place=text a, n=integer 4 | place=text b, n=integer 6",
    "out of stock",
    "after an err: 2 rows: place=text a, n=integer 4 | place=text b, n=integer 6",
    "error: a transaction is already open",
    'constraint: 23505 duplicate key value violates unique constraint "vo_stock_pkey"',
    "error: 25P02 current transaction is aborted, commands ignored until end of transaction block",
    "error: a statement in the transaction failed",
    "after a failed statement: 2 rows: place=text a, n=integer 4 | place=text b, n=integer 6",
    "ok",
    "out of stock",
    "error: a transaction is already open",
    "after atomically: 2 rows: place=text a, n=integer 3 | place=text b, n=integer 7",
    "changed 1 last_id 0",
    "changed 0 last_id 0",
]
TX_STOP = """    print(did(exec(db, sql("drop table if exists vo_stop"), none())));
    print(did(exec(db, sql("create table vo_stop (n int)"), none())));
    let xs = new list[int];
    let r: result[int] = transaction(db, fn() {
        let _ = try exec(db, sql("insert into vo_stop values (1)"), none());
        return ok(xs[3]);
    });
    print("not reached");"""
TX_AFTER = """    print(rows(query(db, sql("select count(*) as n from vo_stop"), none())));
    print(did(exec(db, sql("drop table vo_stop"), none())));"""


def group_tx(d):
    t = real()
    src = program(TX, t, extra=TX_EXTRA).replace("uses console, D {", "uses console, net, entropy, D {")  # a second connection
    code, out, err = run(d, src)
    lines("tx/commit, rollback, nesting, a failed statement, and atomically for an f that gives nothing back", (code, out), (0, TX_OUT))
    code, out, err = run(d, program(TX_STOP, t))
    case("tx/a runtime error midway stops the program", code == 70 and "R0003" in err and out[-1] == "changed 0 last_id 0",
         f"{code} {out} {err[:200]}")
    code, out, err = run(d, program(TX_AFTER, t))
    lines("tx/and leaves no change", (code, out), (0, ["connected", "1 rows: n=integer 0", "changed 0 last_id 0"]))


# ---------------------------------------------------------------- connect, auth (the scripted peer)

ONE = '    print(rows(query(db, sql("select 1 as x"), none())));'
ONE_OUT = ["connected", "1 rows: x=integer 1"]


def group_connect(d):
    ca = ["--ca-file", CA]
    with Peer("tls-ok") as p:
        code, out, err = run(d, program(ONE, Target(port=p.port), plain=False), extra=ca)
        lines("connect/TLS by default, verified", (code, out), (0, ONE_OUT))
        code, out, err = run(d, program(ONE, Target(port=p.port), plain=False))
        case("connect/an unknown authority is refused", code == 0 and len(out) == 1 and out[0].startswith("tls: "), f"{code} {out}")
    capture = os.path.join(d, "capture.bin")
    with Peer("plain-ok", "--capture", capture) as p:
        code, out, err = run(d, program(ONE, Target(port=p.port), plain=False), extra=ca)
        lines("connect/a server without TLS is refused", (code, out), (0, ["tls: the server does not offer TLS"]))
        time.sleep(0.2)
        sent = open(capture, "rb").read()
        case("connect/and nothing but the TLS request was sent", sent == bytes([0, 0, 0, 8, 4, 210, 22, 47]), sent.hex())
        code, out, err = run(d, program(ONE, Target(port=p.port), plain=True))
        lines("connect/plain_text, set in the options", (code, out), (0, ONE_OUT))
    with Peer("tls-bad-name") as p:
        code, out, err = run(d, program(ONE, Target(port=p.port), plain=False), extra=ca)
        case("connect/a certificate for another name is refused", code == 0 and len(out) == 1 and out[0].startswith("tls: "),
             f"{code} {out}")
    with Peer("plain-ok") as p:
        src = program(ONE, Target(port=p.port)).replace(f'net("127.0.0.1:{p.port}")', 'net("127.0.0.1:1")')
        code, out, err = run(d, src)
        case("connect/a host outside the grant is R0010 (spec 050)", code == 70 and "R0010" in err and f"127.0.0.1:{p.port}" in err,
             f"{code} {out} {err[:300]}")
        src = program(ONE, Target(port=p.port)).replace("fn work[D: effects](db: Database[D]) uses console, D {",
                                                        "fn work(db: Database[uses net]) uses console {")
        with open(os.path.join(d, "e.vo"), "w") as f:
            f.write(text_migrate(src)[0])
        code, out, err = vo(d, ["check", "e.vo"])
        case("connect/using a database needs its effect (E0501)", code == 65 and any("E0501" in l and "net" in l for l in out),
             f"{code} {out[:3]}")
    src = program(ONE, Target(port=1), options='options(0, "x", true, 1000)')
    code, out, err = run(d, src)
    lines("connect/a port out of range", (code, out), (0, ["error: the port must be 1 to 65535"]))


def group_auth(d):
    secret = "s3cret-Pass-W0RD"
    capture = os.path.join(d, "auth.bin")
    with Peer("scram-ok", "--password", secret, "--capture", capture) as p:
        t = Target(port=p.port, password=secret)
        code, out, err = run(d, program(ONE, t))
        lines("auth/SCRAM-SHA-256", (code, out), (0, ONE_OUT))
        time.sleep(0.2)
        sent = open(capture, "rb").read()
        case("auth/the password is in no byte sent (SC-004)", secret.encode() not in sent and len(sent) > 100, f"{len(sent)} bytes")
        code, out, err = run(d, program(ONE, t, password="another"))
        lines("auth/a wrong password", (code, out), (0, ['auth: 28P01 password authentication failed for user "vo"']))
    with Peer("scram-wrong-password", "--password", secret) as p:
        code, out, err = run(d, program(ONE, Target(port=p.port, password=secret)))
        case("auth/the password is not in the error", code == 0 and out and out[0].startswith("auth: 28P01") and secret not in out[0],
             f"{code} {out}")
    with Peer("scram-bad-signature", "--password", secret) as p:
        code, out, err = run(d, program(ONE, Target(port=p.port, password=secret)))
        lines("auth/a server that cannot prove it knows the password", (code, out),
              (0, ["auth: the server did not prove that it knows the password"]))
    with Peer("no-proof", "--password", secret) as p:
        code, out, err = run(d, program(ONE, Target(port=p.port, password=secret)))
        lines("auth/a server that skips its proof", (code, out), (0, ["auth: the server did not prove that it knows the password"]))
    with Peer("asks-md5") as p:
        code, out, err = run(d, program(ONE, Target(port=p.port)))
        lines("auth/MD5 is not supported", (code, out),
              (0, ["auth: the server asked for an MD5 password; only SCRAM-SHA-256 is supported"]))
    with Peer("asks-cleartext") as p:
        code, out, err = run(d, program(ONE, Target(port=p.port)))
        lines("auth/a clear-text password is never sent", (code, out),
              (0, ["auth: the server asked for a clear-text password; only SCRAM-SHA-256 is supported"]))


# ---------------------------------------------------------------- failures, fuzz (the scripted peer)

AGAIN = ONE + "\n" + ONE


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def group_failures(d):
    code, out, err = run(d, program(ONE, Target(port=free_port())))
    lines("failures/no server", (code, out), (0, ["connection: the connection was refused"]))
    with Peer("stalls-connect") as p:
        t0 = time.time()
        code, out, err = run(d, program(ONE, Target(port=p.port), ms=300))
        took = time.time() - t0
        lines("failures/a server that says nothing", (code, out), (0, ["timeout: the server did not answer within the time limit"]))
        case("failures/within the connect limit", took < 5 * SLOW, f"{took:.1f} s")
    with Peer("stalls-query") as p:
        t0 = time.time()
        code, out, err = run(d, program(AGAIN, Target(port=p.port), ms=300))
        took = time.time() - t0
        lines("failures/a statement over its limit closes the connection", (code, out),
              (0, ["connected", "timeout: the server did not answer within the time limit", "connection: closed"]))
        case("failures/within the statement limit", took < 5 * SLOW, f"{took:.1f} s")
    with Peer("closes-in-query") as p:
        code, out, err = run(d, program(AGAIN, Target(port=p.port)))
        case("failures/the server closes in a statement",
             code == 0 and len(out) == 3 and out[1].startswith("connection: ") and out[2] == "connection: closed", f"{code} {out}")
    with Peer("closes-in-commit") as p:
        body = """    let r: result[int] = transaction(db, fn() => ok(1));
    match r {
        case ok(_) {
            print("committed");
        }
        case err(e) {
            print(e);
        }
    }"""
        code, out, err = run(d, program(body, Target(port=p.port)))
        case("failures/the server closes in a commit",
             code == 0 and len(out) == 2 and out[1].startswith("connection: ")
             and out[1].endswith("; whether the transaction was committed is not known"), f"{code} {out}")
    with Peer("server-error") as p:
        code, out, err = run(d, program('    print(rows(query(db, sql("select ?, nope"), [Value.integer(1)])));\n' + ONE, Target(port=p.port)))
        lines("failures/a server error: name, SQLSTATE, message, position; the connection stays usable", (code, out),
              (0, ["connected", 'error: 42703 column "nope" does not exist (at position 8)',
                   'error: 42703 column "nope" does not exist (at position 8)']))


def group_fuzz(d, full=False):
    n = 10000 if full else 300
    bad = 0
    kinds = {}
    src_for = lambda port: program(AGAIN, Target(port=port), ms=400)
    for seed in range(1, n + 1):
        with Peer("garbage", "--seed", str(seed)) as p:
            t0 = time.time()
            code, out, err = run(d, src_for(p.port))
            took = time.time() - t0
        ok = code == 0 and len(out) == 3 and out[0] == "connected" and took < 10 * SLOW
        first = out[1].split(":")[0] if len(out) > 1 else "?"
        kinds[first] = kinds.get(first, 0) + 1
        # every malformed answer is an err value; none is a row, a runtime error or a hang
        ok = ok and first in ("protocol", "connection", "timeout", "error") and "rows:" not in out[1]
        if not ok:
            bad += 1
            if bad <= 5:
                print(f"FAIL fuzz/seed {seed}: {code} {out} {err[:200]} {took:.1f} s")
    case(f"fuzz/{n} malformed answers are err values within the time limit (SC-006)", bad == 0, f"{bad} failures; {kinds}")
    print(f"postgres: fuzz {n} seeds: {kinds}")


# ---------------------------------------------------------------- replay (the scripted peer)

def group_replay(d):
    secret = "r3play-Pass-W0RD"
    p = Peer("scram-ok", "--password", secret)
    src = program(ONE, Target(port=p.port, password=secret))
    code, out, err = run(d, src, "r.vo", extra=["--record", "r.rec"])
    lines("replay/the recorded run", (code, out), (0, ONE_OUT))
    p.stop()
    code, out, err = vo(d, ["replay", "r.rec"])
    lines("replay/the same output with the server stopped (SC-005)", (code, out), (0, ONE_OUT))
    text = open(os.path.join(d, "r.rec"), errors="replace").read()
    case("replay/the recording holds no password", secret not in text, "found")
    q = Peer("plain-ok")
    test = PRELUDE.replace("{HOST}", "127.0.0.1").replace("{DB}", "vo").replace("{USER}", "vo") + f"""
fn main() {{
}}

test "a query against the test server" uses net("127.0.0.1:{q.port}"), entropy {{
    match connect(options({q.port}, "", true, 2000)) {{
        case ok(db) {{
            expect_eq(rows(query(db, sql("select 1 as x"), none())), "1 rows: x=integer 1");
            close(db);
        }}
        case err(e) {{
            expect_eq(e, "");
        }}
    }}
}}
"""
    with open(os.path.join(d, "t.vo"), "w") as f:
        f.write(text_migrate(test)[0])
    code, out, err = vo(d, ["test", "t.vo"])
    case("replay/vo test against a server", code == 0 and "PASS a query against the test server" in " ".join(out)
         and out[-1].endswith(" 0 failed"), f"{code} {out[-3:]} {err[:200]}")
    q.stop()
    code, out, err = vo(d, ["test", "t.vo"])
    case("replay/vo test with no server fails with the reason", code != 0 and any("connection: " in l for l in out),
         f"{code} {out}")


# ---------------------------------------------------------------- parity with std.sqlite (SC-003), docs

SHARED = ["Statement", "Value", "Row", "Changes", "sql", "parse_sql", "exec", "query", "query_as", "row_as", "transaction", "value_column", "int_column",
          "float_column", "text_column", "bytes_column", "is_null"]


# ---------------------------------------------------------------- notify (the scripted peer), listen (a real server)

HEARD = """
fn heard[D: effects](db: Database[D], ms: int) -> str uses D {
    match wait_notification(db, ms) {
        case ok(o) {
            match o {
                case some(n) {
                    return n.channel + "|" + n.payload;
                }
                case none {
                    return "none";
                }
            }
        }
        case err(e) {
            return e;
        }
    }
}

fn inside[D: effects](db: Database[D]) -> result[int] uses D {
    let _ = try wait_notification(db, 100);
    return ok(1);
}

fn shown_int(r: result[int]) -> str {
    match r {
        case ok(n) {
            return "ok " + str(n);
        }
        case err(e) {
            return e;
        }
    }
}
"""
ROW = "1 rows: x=integer 1"
NOT_READ = "connection: closed: more than 1000 notifications were not read (call wait_notification)"
UNEXPECTED = "protocol: an unexpected message while waiting for a notification"
NO_TX = "error: a transaction cannot wait for notifications: the server sends none until it ends"
RANGE = "error: the time limit must be 1 to 600000 milliseconds"


def hear(ms, times=1):
    return "\n".join([f"    print(heard(db, {ms}));"] * times)


def group_notify(d):
    def peer_run(script, body, *args, ms=5000):
        with Peer(script, *args) as p:
            t0 = time.time()
            code, out, err = run(d, program(body, Target(port=p.port), extra=HEARD, ms=ms))
            return code, out, time.time() - t0, err

    code, out, _, err = peer_run("notify-idle", ONE + "\n" + hear(5000, 2))
    lines("notify/a notice and a setting change are skipped, notifications returned in order", (code, out),
          (0, ["connected", ROW, "a|1", "b|"]))
    code, out, _, err = peer_run("notify-slow-head", "\n".join([ONE, hear(200), hear(2000), ONE]))
    lines("notify/a head that comes late is read whole by the next wait", (code, out),
          (0, ["connected", ROW, "none", "a|slow", ROW]))
    code, out, took, err = peer_run("notify-stalls-body", "\n".join([ONE, hear(5000), hear(100)]), ms=300)
    lines("notify/a message that does not finish closes the connection", (code, out),
          (0, ["connected", ROW, "timeout: the server did not answer within the time limit", "connection: closed"]))
    case("notify/within the statement limit", took < 5 * SLOW, f"{took:.1f} s")
    code, out, _, err = peer_run("plain-ok", "\n".join([hear(0), hear(-1), hear(600001), ONE]))
    lines("notify/the time limit's range", (code, out), (0, ["connected", RANGE, RANGE, RANGE, ROW]))
    sizes = []
    for n, body in enumerate([ONE, ONE + "\n" + hear(50, 10)]):
        capture = os.path.join(d, f"idle{n}.bin")
        code, out, _, err = peer_run("plain-ok", body, "--capture", capture)
        time.sleep(0.2)
        sizes.append((code, len(out), os.path.getsize(capture)))
    case("notify/ten waits send the server nothing (SC-005)",
         sizes[0][0] == 0 and sizes[1][:2] == (0, 12) and sizes[0][2] == sizes[1][2] > 50, f"{sizes}")
    code, out, _, err = peer_run("notify-in-answer", "\n".join([ONE, hear(50, 4), ONE, ONE, hear(50, 7)]))
    three = ["c|1", "c|2", "c|3"]
    lines("notify/notifications in an answer are kept, in order", (code, out),
          (0, ["connected", ROW] + three + ["none", ROW, ROW] + three + three + ["none"]))
    code, out, _, err = peer_run("notify-flood", "\n".join([ONE, hear(50), ONE]))
    lines("notify/1,001 unread close the connection; the statement keeps its result", (code, out),
          (0, ["connected", ROW, NOT_READ, NOT_READ]))
    counted = """    var good = 0;
    for i in 0..1000 {
        if heard(db, 50) == "c|" + str(i + 1) {
            set good = good + 1;
        }
    }
    print(str(good));"""
    code, out, _, err = peer_run("notify-flood", "\n".join([ONE, counted, hear(50), ONE]), "--seed", "1000")
    lines("notify/1,000 are kept and the connection stays open", (code, out), (0, ["connected", ROW, "1000", "none", ROW]))
    body = '    print(shown_int(transaction(db, fn() => inside(db))));\n' + ONE
    code, out, _, err = peer_run("plain-ok", body)
    lines("notify/a transaction cannot wait", (code, out), (0, ["connected", NO_TX, ROW]))
    for script, want in (("closes-idle", "connection: "), ("error-idle", "error: 57P01 terminating connection due to administrator command"),
                         ("row-idle", UNEXPECTED)):
        code, out, took, err = peer_run(script, "\n".join([ONE, hear(10000), hear(100)]))
        case(f"notify/{script} ends the wait at once and closes",
             code == 0 and len(out) == 4 and out[2].startswith(want) and out[3] == "connection: closed" and took < 5 * SLOW,
             f"{code} {out} {took:.1f} s {err[-200:]}")
    code, out, _, err = peer_run("plain-ok", "    close(db);\n" + hear(100))
    lines("notify/a closed connection", (code, out), (0, ["connected", "connection: closed"]))


    work = stream_project(d, "notify-check")
    code, out, err = vo(work, ["check", "main.vo"])
    case("notify/the example service compiles", code == 0 and not [l for l in out if "warning[" in l and "W0504" not in l],
         f"{code} {out[:6]}")


def stream_project(d, name):
    """tests/notify-stream copied into the project, with the package pinned."""
    work = os.path.join(d, name)
    shutil.copytree(os.path.join(ROOT, "tests", "notify-stream"), work)
    code, out, err = vo(work, ["package", "main.vo", "postgres", "../pkg/postgres"])
    if code != 0:
        case("the example pins the package", False, f"{code} {out} {err}")
    return work


def more(stream):
    data = stream.recv(4096)
    if not data:
        raise OSError("the service closed the stream")
    return data


def stream_case(d, t):
    """The example end to end: one request holds the stream, a second notifies, the first gets the event."""
    import signal
    import socket
    work = stream_project(d, "notify-run")
    port = free_port()
    path = os.path.join(work, "main.vo")
    src = open(path).read().replace("127.0.0.1", t.host).replace("54329", str(t.port)).replace("18433", str(port))
    with open(path, "w") as f:
        f.write(src)
    p = subprocess.Popen([VO, "run", "main.vo"], cwd=work, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
    got, took = b"", -1.0
    try:
        for _ in range(100 * SLOW):
            try:
                stream = socket.create_connection(("127.0.0.1", port), timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise OSError("the service did not start")
        stream.settimeout(5 * SLOW)
        stream.sendall(b"GET /events HTTP/1.1\r\nHost: x\r\nAccept: text/event-stream\r\n\r\n")
        while b"\r\n\r\n" not in got:
            got += more(stream)
        time.sleep(0.5 * SLOW)  # the handler connects and listens
        t0 = time.time()
        post = socket.create_connection(("127.0.0.1", port), timeout=5 * SLOW)
        post.sendall(b"POST /notes HTTP/1.1\r\nHost: x\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello")
        while b"data: hello" not in got:
            got += more(stream)
        took = time.time() - t0
        answer = post.recv(4096)
        post.close()
        stream.close()
        case("listen/the example: the notifying request is answered 204", answer.startswith(b"HTTP/1.1 204"), answer[:60])
    except OSError as e:
        got += b" | " + str(e).encode()
    finally:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=30)
        p.stderr.close()
    case("listen/the example: a stream gets the event another request notified, within 1 s (SC-001)",
         b"event: note" in got and b"data: hello" in got and 0 <= took < 1 * SLOW, f"{took:.2f} s {got[-300:]}")


LISTEN_EXTRA = HEARD + """
fn tell[D: effects](db: Database[D], channel: str, payload: str) uses D, console {
    match query(db, sql("select pg_notify(?, ?)"), [Value.text(channel), Value.text(payload)]) {
        case ok(_) {
        }
        case err(e) {
            print(e);
        }
    }
}

fn done(r: result[list[Row]]) uses console {
    match r {
        case ok(_) {
        }
        case err(e) {
            print(e);
        }
    }
}

fn number(r: result[list[Row]]) -> int {
    match r {
        case ok(rs) {
            match int_column(rs[0], "n") {
                case ok(n) {
                    return n;
                }
                case err(_) {
                    return -1;
                }
            }
        }
        case err(_) {
            return -1;
        }
    }
}
"""
LISTEN = """    match connect({OPTIONS}) {
        case ok(b) {
            print(did(exec(db, sql("listen replies"), none())));
            tell(b, "replies", "42");
            print(heard(db, 2000));
            print(did(exec(db, sql("listen other"), none())));
            tell(b, "other", "x");
            tell(b, "replies", "y");
            print(heard(db, 2000));
            print(heard(db, 2000));
            print(heard(b, 200));
            var good = 0;
            for batch in 0..20 {
                let from = batch * 500;
                done(query(b, sql("select pg_notify('replies', g::text) from generate_series(?::int, ?::int) g"),
                    [Value.integer(from), Value.integer(from + 499)]));
                for i in 0..500 {
                    if heard(db, 2000) == "replies|" + str(from + i) {
                        set good = good + 1;
                    }
                }
            }
            print("in order: " + str(good));
            print(heard(db, 100));
            var long = "";
            for _ in 0..2666 {
                set long = long + "aå";
            }
            set long = long + "z";
            tell(b, "replies", long);
            print(str(heard(db, 2000) == "replies|" + long));
            tell(b, "replies", "before a statement");
            print(rows(query(db, sql("select 1 as x"), none())));
            print(heard(db, 100));
            for i in 0..1000 {
                tell(b, "replies", str(i));
            }
            print(rows(query(db, sql("select 1 as x"), none())));
            set good = 0;
            for i in 0..1000 {
                if heard(db, 100) == "replies|" + str(i) {
                    set good = good + 1;
                }
            }
            print("kept: " + str(good));
            print(shown_int(transaction(db, fn() => inside(db))));
            print(rows(query(db, sql("select 1 as x"), none())));
            print(did(exec(b, sql("listen own"), none())));
            tell(b, "own", "mine");
            print(heard(b, 2000));
            let pid = number(query(db, sql("select pg_backend_pid() as n"), none()));
            done(query(b, sql("select pg_terminate_backend(?)"), [Value.integer(pid)]));
            print(str(text.starts_with(heard(db, 10000), "error: 57P01")));
            print(heard(db, 100));
            close(b);
        }
        case err(e) {
            print(e);
        }
    }"""
LISTEN_OUT = ["connected", "changed 0 last_id 0", "replies|42", "changed 0 last_id 0", "other|x", "replies|y", "none",
              "in order: 10000", "none", "true", ROW, "replies|before a statement", ROW, "kept: 1000", NO_TX, ROW,
              "changed 0 last_id 0", "own|mine", "true", "connection: closed"]
QUIET = """    print(did(exec(db, sql("listen quiet"), none())));
    var worst = 0;
    var early = 0;
    var all_none = true;
    for _ in 0..{N} {
        let t0 = now_ms();
        if heard(db, 200) != "none" {
            set all_none = false;
        }
        let late = now_ms() - t0 - 200;
        if late > worst {
            set worst = late;
        }
        if late < early {
            set early = late;
        }
    }
    print(str(all_none));
    print(str(worst) + " " + str(early));
    print(rows(query(db, sql("select 1 as x"), none())));
    match connect({OPTIONS}) {
        case ok(b) {
            var slowest = 0;
            for i in 0..100 {
                let t0 = now_ms();
                tell(b, "quiet", str(i));
                if heard(db, 2000) != "quiet|" + str(i) {
                    set slowest = 9999;
                }
                let took = now_ms() - t0;
                if took > slowest {
                    set slowest = took;
                }
            }
            print(str(slowest));
            close(b);
        }
        case err(e) {
            print(e);
        }
    }"""


def group_listen(d):
    t = real()
    second = lambda src: src.replace("uses console, D {", "uses console, net, entropy, D {")  # a second connection
    src = second(program(LISTEN, t, extra=LISTEN_EXTRA)).replace("import std.bytes;", "import std.bytes;\nimport std.text;")
    code, out, err = run(d, src, timeout=300)
    lines("listen/hear, order, 10,000, a long payload, kept with a statement, a transaction, one's own, a terminated connection",
          (code, out), (0, LISTEN_OUT))
    n = 1000 if SLOW == 1 else 20
    src = second(program(QUIET.replace("{N}", str(n)), t, extra=LISTEN_EXTRA))
    src = src.replace("uses console, net,", "uses console, clock, net,")
    src = src.replace("fn main() uses console,", "fn main() uses console, clock,")
    code, out, err = run(d, src, timeout=600)
    ok = code == 0 and len(out) == 6 and out[2] == "true" and out[4] == ROW
    case(f"listen/{n} waits of 200 ms each return none, and a statement then works", ok, f"{code} {out} {err[-300:]}")
    if ok:
        late, early = (int(x) for x in out[3].split())
        case("listen/each within 50 ms of its limit (SC-004)", late <= 50 * SLOW and early >= -5, f"{late} ms late, {early} ms early")
        case("listen/a notification arrives in under 50 ms (SC-002)", int(out[5]) < 50 * SLOW, f"slowest of 100: {out[5]} ms")
        print(f"postgres: a 200 ms wait is at most {late} ms late, {-early} ms early; a notification takes at most {out[5]} ms (100 sent)")
    stream_case(d, t)


def signatures(d, module):
    """The signature line of each item `vo doc MODULE` prints."""
    code, out, err = vo(d, ["doc", module])
    found = {}
    for line in out:
        m = re.match(r"(?:fn|record|variant) (\w+)", line)
        if m:
            found[m.group(1)] = re.sub(r"\s+", " ", line.strip())
    return found


def group_parity(d):
    ours, theirs = signatures(d, "postgres.client"), signatures(d, "std.sqlite")
    for name in SHARED:
        a, b = ours.get(name), theirs.get(name)
        if name == "Value":  # the same cases; the comments name each database's types
            a, b = re.sub(r"#.*", "", a or ""), re.sub(r"#.*", "", b or "")
        case(f"parity/{name}", a is not None and a == b, f"\n  postgres.client: {a}\n  std.sqlite:      {b}")
    close = ours.get("close", "")
    case("parity/close differs only by its effect", close.replace(" uses E", "") == theirs.get("close"), f"{close} | {theirs.get('close')}")
    case("parity/Database has an effect parameter", ours.get("Database", "").startswith("record Database[E: effects]"), ours.get("Database"))


def top_level(text):
    """text split at each `; ` outside brackets, braces and strings."""
    parts, depth, quoted, start, i = [], 0, False, 0, 0
    while i < len(text):
        c = text[i]
        if c == '"' and (i == 0 or text[i - 1] != "\\"):
            quoted = not quoted
        elif not quoted and c in "([{":
            depth += 1
        elif not quoted and c in ")]}":
            depth -= 1
        elif not quoted and depth == 0 and text.startswith("; ", i):
            parts.append(text[start:i])
            start = i + 2
        i += 1
    return parts + [text[start:]]


def group_docs(d):
    code, out, err = vo(d, ["doc", "--json", "postgres.client"])
    missing = []
    examples = []
    import json
    seen = 0
    for line in out:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if item.get("kind") != "doc":
            continue
        seen += 1
        if not item.get("description") or not item.get("example"):
            missing.append(item.get("name"))
        else:
            examples.append((item["name"], item["example"]))
    case("docs/every exported item has a comment and an example", seen >= len(ITEMS) and not missing, f"{seen} items, missing: {missing}")
    # each example, `[STATEMENTS; ]EXPR is VALUE`, becomes a test that checks EXPR == VALUE
    tests = []
    for name, ex in examples:
        parts = top_level(ex)
        expr, _, value = parts[-1].rpartition(" is ")
        body = "".join(f"    {st};\n" for st in parts[:-1])
        grant = " uses net, entropy" if name == "connect" else ""  # (it fails before connecting)
        tests.append(f'test "example of {name}"{grant} {{\n{body}    expect_eq({expr}, {value});\n}}\n')
    imports = "".join(f"import postgres.client.{n};\n" for n in ITEMS) + "import std.tcp.Conn;\nimport std.migrations;\n"
    with open(os.path.join(d, "examples.vo"), "w") as f:
        f.write(text_migrate(imports + "\nfn main() {\n}\n\n" + "\n".join(tests))[0])
    code, out, err = vo(d, ["test", "examples.vo"])
    failed = [l for l in out if l.startswith("FAIL") and "example of" in l]
    passed = [l for l in out if l.startswith("PASS") and "example of" in l]
    case("docs/every example holds as written", code == 0 and len(passed) == len(examples) and not failed,
         f"{code} {len(passed)}/{len(examples)} {failed} {err[-400:]}")


# ---------------------------------------------------------------- the move (SC-002, a real server)

OPENING = {"open_notes", "memory", "fresh"}  # the functions that open the database (the service's, the tests')


def allowed(line, function):
    """Whether a line may differ between the SQLite and the PostgreSQL form of a program (spec US2)."""
    t = line.strip()
    return (t == "" or t.startswith("#") or t.startswith("import ") or function in OPENING
            or "uses " in t or t.startswith("effects ") or t.startswith("export effects ")
            or "sql(" in t or t.startswith('"'))  # SQL, also a statement on lines of its own


def without_effects(line):
    """The line without its `uses` clause and effect arguments, the module written as the package's."""
    line = re.sub(r"\[uses [^\]]*\]", "", line).replace("sqlite.", "client.")
    return re.sub(r" uses [^{]*\{$", " {", line)


def configuration(lines, fns):
    """Lines of constants that only the opening functions and effect sets use (where the database is)."""
    ok = set()
    for i, line in enumerate(lines):
        m = re.match(r"(?:export )?const (\w+)", line)
        if not m:
            continue
        uses = [k for k, other in enumerate(lines) if k != i and re.search(r"\b%s\b" % m.group(1), other)]
        if all(fns[k] in OPENING or "effects " in lines[k] for k in uses):
            ok.add(i)
    return ok


def functions(lines):
    """For each line, the top-level function it is in ("" outside one)."""
    out, current = [], ""
    for line in lines:
        m = re.match(r"(?:export )?fn (\w+)", line)
        if m:
            current = m.group(1)
        out.append(current)
        if line.startswith("}"):
            current = ""
    return out


def group_move(d):
    import difflib
    sqlite_dir = os.path.join(VOLANG, "examples", "notes-api", "src") if VOLANG else None
    pg_dir = os.path.join(ROOT, "tests", "notes-api")
    if not sqlite_dir:
        print("postgres: skip the comparison with the SQLite form (VOLANG names no volang checkout)")
    for name in ("main.vo", "api.vo", "notes.vo") if sqlite_dir else ():
        # (a `uses` clause the formatter moved to a line of its own belongs to the line before)
        a = re.sub(r"\n    (?=uses )", " ", open(os.path.join(sqlite_dir, name)).read()).splitlines()
        b = re.sub(r"\n    (?=uses )", " ", open(os.path.join(pg_dir, name)).read()).splitlines()
        fa, fb = functions(a), functions(b)
        bad = []
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag == "equal":
                continue
            if tag == "replace" and i2 - i1 == j2 - j1 and all(
                    without_effects(a[i1 + k]) == without_effects(b[j1 + k]) for k in range(i2 - i1)):
                continue  # only the `uses` clauses or effect arguments differ
            a_ok = configuration(a, fa)
            b_ok = configuration(b, fb)
            bad += [f"sqlite {name}:{i + 1}: {a[i]}" for i in range(i1, i2) if not allowed(a[i], fa[i]) and i not in a_ok]
            bad += [f"postgres {name}:{j + 1}: {b[j]}" for j in range(j1, j2) if not allowed(b[j], fb[j]) and j not in b_ok]
            continue
            bad += [f"sqlite {name}:{i + 1}: {a[i]}" for i in range(i1, i2) if not allowed(a[i], fa[i])]
            bad += [f"postgres {name}:{j + 1}: {b[j]}" for j in range(j1, j2) if not allowed(b[j], fb[j])]
        case(f"move/{name} differs only in imports, opening, effects and SQL (SC-002)", not bad, "\n  " + "\n  ".join(bad))
    work = os.path.join(d, "notes-api")
    shutil.copytree(pg_dir, work)
    code, out, err = vo(work, ["package", "main.vo", "postgres", "../pkg/postgres"])
    case("move/the package pins", code == 0, f"{code} {out} {err}")
    code, out, err = vo(work, ["test", "main.vo"], timeout=300)
    case("move/the PostgreSQL form passes the example's tests", code == 0 and out and out[-1].endswith(" 0 failed"),
         f"{code} {[l for l in out if l.startswith('FAIL')]} {out[-1:]} {err[-300:]}")
    if sqlite_dir:
        code, out, err = vo(os.path.join(VOLANG, "examples", "notes-api"), ["test", "src/main.vo"])
        case("move/the SQLite form still passes them", code == 0, f"{code} {out[-1:]}")


TIMING = """import postgres.client;

fn main() -> result[void] uses console, clock, net("{HOST}:{P}"), entropy {
    let o = new client.Options { host: "{HOST}", port: {P}, database: "{DB}", user: "{USER}", password: "{PW}", plain_text: true, connect_ms: 10000, statement_ms: 120000 };
    let t0 = now_ms();
    let db = try client.connect(o);
    let t1 = now_ms();
    let none = new list[client.Value];
    let _ = try client.exec(db, client.sql("drop table if exists vo_speed"), none);
    let _ = try client.exec(db, client.sql("create table vo_speed (a int, b text, c double precision, d bigint, e text)"), none);
    let t2 = now_ms();
    let filled: result[int] = client.transaction(db, fn() {
        for i in 0..10000 {
            let _ = try client.exec(db, client.sql("insert into vo_speed values (?, ?, ?, ?, ?)"),
                [client.Value.integer(i), client.Value.text("row " + str(i)), client.Value.real(1.5), client.Value.integer(i * 1000), client.Value.null]);
        }
        return ok(0);
    });
    let _ = try filled;
    let t3 = now_ms();
    let rows = try client.query(db, client.sql("select i as a, 'row ' || i as b, 1.5::double precision as c, i * 1000 as d, null::text as e from generate_series(1, 100000) as i"), none);
    let t4 = now_ms();
    let _ = try client.exec(db, client.sql("drop table vo_speed"), none);
    client.close(db);
    print(str(t1 - t0) + " " + str(t3 - t2) + " " + str(t4 - t3) + " " + str(len(rows)));
    return ok();
}
"""


def timing(d):
    t = real()
    src = TIMING.replace("{HOST}", t.host).replace("{P}", str(t.port)).replace("{DB}", t.db).replace("{USER}", t.user)
    src = src.replace("{PW}", t.password)
    results = []
    for _ in range(3):
        code, out, err = run(d, src, "speed.vo", extra=["--max-memory", "1024"], timeout=600)
        if code != 0 or len(out) != 1:
            print(f"FAIL timing: {code} {out} {err[-400:]}")
            return 1
        results.append([int(x) for x in out[0].split()])
    connect, insert, read = (sorted(r[k] for r in results)[1] for k in range(3))
    print(f"postgres: connect and sign in {connect} ms (SC-007: under 1000); 10,000 rows inserted in one transaction "
          f"{insert} ms (under 5000); 100,000 rows of five columns read {read} ms (under 3000); median of 3")
    return 0 if connect < 1000 and insert < 5000 and read < 3000 else 1



# ---------------------------------------------------------------- migrations (spec 074 of vo): a real server

MIG = """import postgres.client;
import std.migrations;

fn show(r: result[list[str]]) uses console {
    match r {
        case ok(names) {
            print("ok [" + join(names, ", ") + "]");
        }
        case err(e) {
            print("err " + e);
        }
    }
}

fn did(r: result[client.Changes]) uses console {
    match r {
        case ok(_) {
            print("ok");
        }
        case err(e) {
            print("err " + e);
        }
    }
}

fn main() uses console, net("{HOST}:{P}"), entropy {
    let a = args();
    match client.connect(new client.Options { host: "{HOST}", port: {P}, database: "{DB}", user: "{USER}", password: "{PW}", plain_text: true, connect_ms: 10000, statement_ms: 70000 }) {
        case ok(db) {
            let s = migrations.named("{SET}");
            if a[0] == "reset" {
                did(client.exec(db, client.sql("drop schema public cascade"), new list[client.Value]));
                did(client.exec(db, client.sql("create schema public"), new list[client.Value]));
            } else if a[0] == "status" {
                show(client.migration_status(db, s));
            } else if a[0] == "to" {
                show(client.migrate_to(db, s, 1));
            } else if a[0] == "take" {
                match client.take_over(db, s, len(s.files)) {
                    case ok() {
                        print("ok");
                    }
                    case err(e) {
                        print("err " + e);
                    }
                }
            } else {
                show(client.migrate(db, s));
            }
            client.close(db);
        }
        case err(e) {
            print(e);
        }
    }
}
"""

MIG_FILES = {
    "0001_notes.sql": "create table notes (id bigserial primary key, body text not null);\n"
                      "create function notes_notify() returns trigger language plpgsql as $$\nbegin\n"
                      "    perform pg_notify('notes', new.id::text);\n    return new;\nend;\n$$;\n"
                      "create trigger notes_after after insert on notes for each row execute function notes_notify();\n",
    "0002_tags.sql": "alter table notes add column tag text;\ncreate index notes_tag on notes (tag);\n",
}


def mig_program(d, t, set_name, files, name="m.vo"):
    os.makedirs(os.path.join(d, "migrations", set_name), exist_ok=True)
    for f in os.listdir(os.path.join(d, "migrations", set_name)):
        os.remove(os.path.join(d, "migrations", set_name, f))
    for n, text_value in files.items():
        with open(os.path.join(d, "migrations", set_name, n), "w") as f:
            f.write(text_value)
    src = MIG.replace("{HOST}", t.host).replace("{P}", str(t.port)).replace("{DB}", t.db).replace("{USER}", t.user)
    with open(os.path.join(d, name), "w") as f:
        f.write(src.replace("{PW}", t.password).replace("{SET}", set_name))
    return name


def mig(d, name, *words):
    code, out, err = vo(d, ["run", "--timeout", "0", name, "--"] + list(words))
    return out[-1] if out else err[-300:]


def group_migrations(d):
    t = real()
    m = mig_program(d, t, "store", MIG_FILES)
    mig(d, m, "reset")
    lines("migrations/status before", mig(d, m, "status"), "ok [0001_notes.sql, 0002_tags.sql]")
    lines("migrations/migrate_to 1", mig(d, m, "to"), "ok [0001_notes.sql]")
    lines("migrations/the rest", mig(d, m, "migrate"), "ok [0002_tags.sql]")
    lines("migrations/none left", mig(d, m, "migrate"), "ok []")
    lines("migrations/status after", mig(d, m, "status"), "ok []")
    lines("migrations/takeover refused", mig(d, m, "take"), "err refused: store already has applied migrations")
    mig_program(d, t, "store", dict(MIG_FILES, **{"0002_tags.sql": MIG_FILES["0002_tags.sql"] + "-- edited\n"}))
    lines("migrations/changed", mig(d, m, "migrate"), "err changed: 0002_tags.sql was edited after it was applied")
    mig_program(d, t, "store", {"0001_notes.sql": MIG_FILES["0001_notes.sql"]})
    lines("migrations/newer", mig(d, m, "migrate"), "err newer: the database has 0002_tags.sql, which this program does not")
    bad = dict(MIG_FILES, **{"0003_bad.sql": "create table a3 (x int);\n\n-- next\ncreat table b3 (y int);\n"})
    mig_program(d, t, "store", bad)
    lines("migrations/a failing file names its line", mig(d, m, "migrate"),
          'err failed: 0003_bad.sql line 4: error: 42601 syntax error at or near "creat"')
    mig_program(d, t, "store", dict(MIG_FILES, **{"0003_bad.sql": "create table a3 (x int);\ninsert into notes (body) values (null);\n"}))
    out = mig(d, m, "migrate")
    case("migrations/a statement failing as it runs", out.startswith("err failed: 0003_bad.sql constraint: 23502"), out)
    mig_program(d, t, "store", MIG_FILES)
    lines("migrations/nothing of the failed file stayed", mig(d, m, "status"), "ok []")
    # takeover of tables made another way
    mig(d, m, "reset")
    mig_program(d, t, "store", {"0001_notes.sql": "create table notes (id bigserial primary key, body text not null);\n"})
    with open(os.path.join(d, "mk.vo"), "w") as f:
        f.write(open(os.path.join(d, m)).read().replace('show(client.migrate(db, s));',
                'did(client.exec(db, client.sql("create table notes (id bigserial primary key, body text not null)"), new list[client.Value]));'))
    vo(d, ["run", "mk.vo", "--", "make"])
    lines("migrations/takeover", mig(d, m, "take"), "ok")
    lines("migrations/then nothing", mig(d, m, "migrate"), "ok []")
    # SC-003: 8 processes at once, each file once
    files = {f"{i:04d}_t{i}.sql": f"create table t{i} (x int);\ninsert into t{i} values ({i});\n" for i in range(1, 7)}
    mig_program(d, t, "many", files, "many.vo")
    reps = int(os.environ.get("VO_PG_REPS", "10"))
    bad_runs = 0
    for _ in range(reps):
        mig(d, "many.vo", "reset")
        ps = [subprocess.Popen([VO, "run", "--timeout", "0", "many.vo", "--", "migrate"], cwd=d, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True) for _ in range(8)]
        outs = [p.communicate(timeout=120 * SLOW)[0].strip().splitlines() for p in ps]
        applied = []
        for o in outs:
            if not o or not o[-1].startswith("ok ["):
                bad_runs += 1
                print(o)
                continue
            applied += [n for n in o[-1][4:-1].split(", ") if n]
        if sorted(applied) != sorted(files):
            bad_runs += 1
            print(applied)
    case(f"migrations/8 processes x {reps}: each file once, every call ok", bad_runs == 0, f"{bad_runs} bad")


# ---------------------------------------------------------------- kvitter's files (SC-001, SC-002 of vo's spec 074)

def group_kvitter(d):
    """kvitter's files, as its move from db/migrate.sh went: the first 31 applied by the script's loop
    (psql) to one database of a throwaway postgres:17.12 container, taken over at 31, then migrate
    applies the rest (0032 drops the script's table), and all of them by migrate to another give the
    same schema dump; then nothing, and one more file once. Needs docker and KVITTER (a kvitter
    checkout)."""
    src = os.path.join(os.environ.get("KVITTER", os.path.expanduser("~/dev/priv/kvitter")), "src", "migrations", "kvitter")
    if not shutil.which("docker") or not os.path.isdir(src):
        print("postgres: skip kvitter (needs docker and a kvitter checkout: KVITTER)")
        return
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    name = f"vo-postgres-kvitter-{port}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=secret", "-e", "POSTGRES_USER=vo",
                    "-e", "POSTGRES_DB=vo", "-p", f"127.0.0.1:{port}:5432", "postgres:17.12"], check=True, capture_output=True)
    try:
        def psql(db, *a, **kw):
            return subprocess.run(["docker", "exec", "-e", "PGUSER=vo", "-e", f"PGDATABASE={db}", name] + list(a),
                                  capture_output=True, text=True, **kw)
        for _ in range(120):
            if psql("vo", "pg_isready", "-h", "127.0.0.1").returncode == 0:
                break
            time.sleep(0.5)
        time.sleep(1)
        psql("vo", "psql", "-q", "-c", "create database k1", "-c", "create database k2", "-c", "create role kvitter login password 'x'")
        subprocess.run(["docker", "exec", name, "mkdir", "-p", "/migrations"], check=True)
        subprocess.run(["docker", "cp", src + "/.", f"{name}:/migrations/"], check=True, capture_output=True)
        loop = ("psql -q -c 'create table schema_migrations (name text primary key, applied_at timestamptz not null default now())' && "
                "for f in $(ls /migrations/*.sql | head -31); do n=$(basename $f); echo \"insert into schema_migrations (name) values ('$n')\" | "
                "psql -q -1 -v ON_ERROR_STOP=1 -f $f -f - || exit 1; done")
        r = psql("k2", "sh", "-c", loop)
        case("kvitter/migrate.sh's loop applies the first 31 files", r.returncode == 0, r.stderr[-300:])
        files = {f: open(os.path.join(src, f)).read() for f in sorted(os.listdir(src)) if f.endswith(".sql")}
        script = dict(list(files.items())[:31])
        mig_program(d, Target("127.0.0.1", port, "k2", "vo", "secret"), "kvitter", script, "k2.vo")
        lines("kvitter/taken over at 31", mig(d, "k2.vo", "take"), "ok")
        for db in ("k1", "k2"):
            mig_program(d, Target("127.0.0.1", port, db, "vo", "secret"), "kvitter", files, db + ".vo")
        lines("kvitter/then the files after 31", mig(d, "k2.vo", "migrate"), "ok [" + ", ".join(list(files)[31:]) + "]")
        out = mig(d, "k1.vo", "migrate")
        case(f"kvitter/migrate applies the {len(files)} files", out == "ok [" + ", ".join(files) + "]", out[:300])
        dumps = [psql(db, "pg_dump", "--schema-only", "-T", "vo_migrations").stdout for db in ("k1", "k2")]
        dumps = ["\n".join(x for x in dump.splitlines() if not x.startswith(("\\restrict", "\\unrestrict"))) for dump in dumps]
        case("kvitter/the same schema dump (SC-001)", dumps[0] == dumps[1] and len(dumps[0]) > 1000, "the dumps differ")
        lines("kvitter/then nothing (SC-002)", mig(d, "k2.vo", "migrate"), "ok []")
        more = f"{len(files) + 1:04d}_more.sql"
        files[more] = "create table more_things (x int);\n"
        mig_program(d, Target("127.0.0.1", port, "k2", "vo", "secret"), "kvitter", files, "k2.vo")
        lines("kvitter/one more file once", mig(d, "k2.vo", "migrate"), f"ok [{more}]")
        lines("kvitter/and not again", mig(d, "k2.vo", "migrate"), "ok []")
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


GROUPS = {"unit": group_unit, "connect": group_connect, "auth": group_auth, "failures": group_failures,
          "fuzz": group_fuzz, "replay": group_replay, "parity": group_parity, "docs": group_docs, "notify": group_notify}
SERVER_GROUPS = {"query": group_query, "types": group_types, "hostile": group_hostile, "tx": group_tx, "move": group_move,
                 "listen": group_listen, "records": group_records, "migrations": group_migrations}
OWN_SERVER_GROUPS = {"kvitter": group_kvitter}  # start their own throwaway server (docker)


def main():
    args = sys.argv[1:]
    server = "--server" in args
    wanted = [args[args.index("--group") + 1]] if "--group" in args else None
    names = wanted or (list(GROUPS) + (list(SERVER_GROUPS) if server else []))
    d = project()
    if "--time" in args:
        try:
            return timing(d)
        finally:
            shutil.rmtree(d, ignore_errors=True)
    try:
        ran = 0
        for name in names:
            if name in SERVER_GROUPS and not server:
                print(f"postgres: skip {name} (needs a PostgreSQL server: --server)")
                continue
            fn = GROUPS.get(name) or SERVER_GROUPS.get(name) or OWN_SERVER_GROUPS.get(name)
            if not fn:
                print(f"unknown group {name} (known: {', '.join(list(GROUPS) + list(SERVER_GROUPS))})")
                return 2
            if name == "fuzz":
                fn(d, "--full" in args)
            else:
                fn(d)
            ran += 1
        if not server and not wanted:
            print("postgres: skip query, types, hostile, tx, move, listen, records, migrations (need a PostgreSQL server: --server)")
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print(f"postgres: {ran} groups, {cases} cases, {len(failures)} failures")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
