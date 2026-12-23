"""The checks of the SQL job. The expected rows come from the SQLite inside Python, at the time of the check."""
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from checking import ROOT, check, equal, finish, own_tests, run, uses

SETUP = """
CREATE TABLE staff (id INTEGER PRIMARY KEY, name TEXT NOT NULL, dept TEXT, boss INTEGER, salary REAL, started TEXT);
INSERT INTO staff VALUES (1, 'Ada', 'R&D', NULL, 9000, '2019-03-01'), (2, 'Ben', 'R&D', 1, 6500.5, '2020-07-15'),
  (3, 'Cleo', 'Sales', 1, 5200, '2018-01-10'), (4, 'Dan', 'Sales', 3, NULL, '2021-11-30'), (5, 'Eve', NULL, 1, 7100.25, '2022-02-02'),
  (6, 'Finn', 'Ops', 3, 4100, '2017-05-20'), (7, 'Gus', 'Ops', 6, 4100, '2023-09-09');
CREATE TABLE dept (name TEXT PRIMARY KEY, floor INTEGER, budget REAL DEFAULT 1000);
INSERT INTO dept (name, floor) VALUES ('R&D', 3), ('Sales', 1), ('Legal', 2);
INSERT INTO dept VALUES ('Ops', NULL, 250.75);
CREATE TABLE sale (id INTEGER PRIMARY KEY, who INTEGER, item TEXT, qty INTEGER, price REAL);
INSERT INTO sale (who, item, qty, price) VALUES (3, 'desk', 2, 150), (3, 'lamp', 5, 20.5), (4, 'desk', 1, 149.5), (4, 'Chair', 4, 80),
  (4, 'lamp', NULL, 19), (9, 'sofa', 1, 700), (3, 'desk', 1, 150);
"""
SAME = {  # both print the same rows; in the same order where the last query asks for one
    "where": "SELECT * FROM staff WHERE salary > 5000 ORDER BY id;",
    "calculated columns": "SELECT name, salary * 12 AS yearly FROM staff WHERE dept = 'R&D' ORDER BY yearly DESC;",
    "unknown is not true": "SELECT name FROM staff WHERE NOT (salary > 5000) ORDER BY name; SELECT name FROM staff WHERE salary > 5000 OR salary <= 5000 ORDER BY 1;",
    "NULL in logic": "SELECT NULL AND 0, NULL AND 1, NULL OR 1, NULL OR 0, NOT NULL, NULL = NULL, NULL IS NULL, 1 IS NOT NULL, NULL <> 1;",
    "arithmetic": "SELECT 7 / 2, -7 / 2, 7 % 3, -7 % 3, 7 / 2.0, 1 / 0, 5 % 0, 2 + '3', 1 || 2, 'a' || NULL, 1.5 + 1.5, 2 * 3;",
    "order of operators": "SELECT 1 + 2 * 3 - -4, (1 + 2) * 3, NOT 1 = 2, 1 < 2 = 1, 'a' || 'b' = 'ab', 2 * 3 % 4, 1 OR 0 AND 0, 10 - 4 - 3, 2 * '1' || '2';",
    "numbers": "SELECT 1e3, .5, 10 / 4.0, 1.0 * 3, 100000000000 * 10, 3.0, -0.25, 0.1;",
    "comparisons": "SELECT 1 < 2, 1 = 1.0, 'a' < 'B', 'abc' = 'ABC', '10' < 9, 1 < 'a', 2 != 3, 2 <> 2, 'b' >= 'a', 1 == 1;",
    "LIKE": "SELECT 'Hello' LIKE 'h%', 'Hello' LIKE '_ello', 'Hello' LIKE 'ello', 'x' LIKE '', 'Hello' NOT LIKE '%z%', NULL LIKE 'a', 'a.c' LIKE 'a_c', 'abc' LIKE 'a.c', 'a\nb' LIKE 'a%b';",
    "IN with NULL": "SELECT 1 IN (1, NULL), 2 IN (1, NULL), 2 NOT IN (1, NULL), 1 NOT IN (2, 3), NULL IN (1), 3 IN (SELECT id FROM staff), 3 NOT IN (SELECT boss FROM staff);",
    "BETWEEN": "SELECT name FROM staff WHERE started BETWEEN '2018-01-01' AND '2020-12-31' ORDER BY started; SELECT name FROM staff WHERE salary NOT BETWEEN 5000 AND 8000 AND id > 1 ORDER BY 1;",
    "CASE": "SELECT name, CASE WHEN salary >= 7000 THEN 'high' WHEN salary >= 5000 THEN 'mid' WHEN salary IS NULL THEN '?' ELSE 'low' END, CASE dept WHEN 'Ops' THEN 1 WHEN 'Sales' THEN 2 END FROM staff ORDER BY id;",
    "CAST": "SELECT CAST('12abc' AS INTEGER), CAST(3.99 AS INTEGER), CAST(-3.99 AS INTEGER), CAST('1.5' AS REAL), CAST(7 AS TEXT) || 'x', CAST('x' AS INTEGER), CAST(NULL AS TEXT), CAST(2 AS REAL);",
    "functions": "SELECT abs(-5), abs(-2.5), round(2.567, 2), round(7.5), length('h\u00e9llo'), upper('abc'), lower('ABC'), coalesce(NULL, NULL, 3), ifnull(NULL, 'x'), nullif(1, 1), nullif(1, 2), length(NULL);",
    "substr": "SELECT substr('abcdef', 2, 3), substr('abcdef', -3), substr('abcdef', 3), substr('abcdef', -4, 2), substr('abcdef', 5, 10), '[' || substr('abc', 9) || ']';",
    "aggregates": "SELECT count(*), count(salary), count(DISTINCT dept), sum(salary), avg(salary), min(name), max(started) FROM staff;",
    "aggregates of nothing": "SELECT count(*), count(id), sum(salary), avg(salary), max(id), min(name) FROM staff WHERE id > 100;",
    "whole and real sums": "SELECT sum(qty), avg(qty), sum(DISTINCT qty), count(DISTINCT item), sum(qty * price), max(salary) - min(salary) FROM sale LEFT JOIN staff ON staff.id = sale.who;",
    "GROUP BY": "SELECT dept, count(*), max(salary) FROM staff GROUP BY dept ORDER BY dept;",
    "GROUP BY nothing": "SELECT dept, count(*) FROM staff WHERE id > 100 GROUP BY dept; SELECT count(*) FROM staff WHERE id > 100;",
    "GROUP BY an alias": "SELECT substr(started, 1, 4) < '2020' AS old, count(*) FROM staff GROUP BY old ORDER BY old;",
    "GROUP BY two": "SELECT who, item, sum(qty) FROM sale GROUP BY who, item ORDER BY who, item;",
    "HAVING": "SELECT item, sum(qty) AS n FROM sale GROUP BY item HAVING count(*) > 1 AND sum(qty) > 3 ORDER BY n DESC; SELECT dept FROM staff GROUP BY dept HAVING max(salary) > (SELECT avg(salary) FROM staff) ORDER BY 1;",
    "ORDER BY an aggregate": "SELECT dept FROM staff GROUP BY dept ORDER BY count(*) DESC, dept;",
    "JOIN": "SELECT s.name, d.floor FROM staff s JOIN dept d ON s.dept = d.name ORDER BY s.id;",
    "LEFT JOIN": "SELECT s.name, d.floor, d.name FROM staff AS s LEFT JOIN dept AS d ON d.name = s.dept ORDER BY s.id; SELECT s.name FROM staff s LEFT JOIN dept d ON d.name = s.dept WHERE d.name IS NULL;",
    "a condition in LEFT JOIN": "SELECT s.name, x.item FROM staff s LEFT JOIN sale x ON x.who = s.id AND x.qty > 1 ORDER BY s.id, x.item;",
    "three tables": "SELECT d.name, count(x.id), sum(x.qty * x.price) FROM dept d LEFT JOIN staff s ON s.dept = d.name LEFT JOIN sale x ON x.who = s.id GROUP BY d.name ORDER BY d.name;",
    "a table with itself": "SELECT a.name, b.name FROM staff a, staff b WHERE a.boss = b.id ORDER BY a.id;",
    "table.*": "SELECT d.*, s.id FROM staff s JOIN dept d ON s.dept = d.name ORDER BY s.id; SELECT * FROM dept, sale WHERE floor = qty ORDER BY sale.id;",
    "every pair": "SELECT count(*) FROM staff, dept, sale;",
    "a subquery in FROM": "SELECT t.dept, t.n FROM (SELECT dept, count(*) AS n FROM staff GROUP BY dept) AS t WHERE t.n > 1 ORDER BY t.dept; SELECT s.name, m.top FROM staff s JOIN (SELECT dept, max(salary) AS top FROM staff GROUP BY dept) m ON m.dept = s.dept ORDER BY s.id;",
    "a subquery as a value": "SELECT name, (SELECT count(*) FROM sale WHERE sale.who = staff.id), (SELECT floor FROM dept WHERE name = staff.dept) FROM staff ORDER BY id;",
    "EXISTS": "SELECT name FROM dept d WHERE NOT EXISTS (SELECT 1 FROM staff WHERE dept = d.name); SELECT name FROM staff s WHERE EXISTS (SELECT * FROM sale WHERE who = s.id AND qty > 3) ORDER BY 1;",
    "the best of each": "SELECT name FROM staff s WHERE salary = (SELECT max(salary) FROM staff WHERE dept = s.dept) ORDER BY name;",
    "two levels out": "SELECT name FROM staff a WHERE EXISTS (SELECT 1 FROM staff b WHERE b.boss = a.id AND EXISTS (SELECT 1 FROM sale WHERE who = b.id AND price > a.id)) ORDER BY 1;",
    "WITH": "WITH top AS (SELECT * FROM staff WHERE boss = 1), named(n) AS (SELECT name FROM top) SELECT n FROM named ORDER BY n DESC; WITH a AS (SELECT 1 AS x) SELECT p.x + q.x FROM a p, a q;",
    "UNION": "SELECT dept FROM staff UNION SELECT name FROM dept ORDER BY 1; SELECT 1 UNION ALL SELECT 1 UNION SELECT 2 ORDER BY 1; SELECT 1 UNION SELECT 1 UNION ALL SELECT 1;",
    "INTERSECT and EXCEPT": "SELECT dept FROM staff INTERSECT SELECT name FROM dept ORDER BY 1; SELECT item FROM sale EXCEPT SELECT 'desk' ORDER BY item DESC;",
    "ORDER BY": "SELECT name, salary FROM staff ORDER BY salary DESC, name DESC; SELECT name, dept FROM staff ORDER BY 2, length(name), 1 DESC; SELECT name AS id FROM staff ORDER BY id DESC;",
    "LIMIT": "SELECT name FROM staff ORDER BY id LIMIT 2 OFFSET 3; SELECT name FROM staff ORDER BY id LIMIT 0; SELECT name FROM staff ORDER BY id LIMIT 3 OFFSET 6; SELECT name FROM staff WHERE id < 4 ORDER BY id LIMIT -1;",
    "DISTINCT": "SELECT DISTINCT dept, boss IS NULL FROM staff ORDER BY 1, 2; SELECT count(*) FROM (SELECT DISTINCT boss FROM staff);",
    "UPDATE": "UPDATE staff SET salary = salary * 2, name = name || '!' WHERE dept = 'Ops'; UPDATE staff SET salary = (SELECT max(budget) FROM dept) WHERE salary IS NULL; UPDATE sale SET qty = who, who = qty; SELECT * FROM staff ORDER BY id; SELECT * FROM sale ORDER BY id;",
    "DELETE": "DELETE FROM sale WHERE who NOT IN (SELECT id FROM staff); SELECT * FROM sale ORDER BY id; DELETE FROM sale; SELECT count(*) FROM sale;",
    "INSERT from SELECT": "CREATE TABLE copy (n TEXT, s REAL); INSERT INTO copy SELECT name, salary FROM staff WHERE id < 5; INSERT INTO copy (s) SELECT max(s) FROM copy; SELECT * FROM copy ORDER BY s, n;",
    "numbering": "CREATE TABLE a (id INTEGER PRIMARY KEY, x TEXT); INSERT INTO a (x) VALUES ('p'); INSERT INTO a VALUES (10, 'q'); INSERT INTO a (x) VALUES ('r'), ('s'); INSERT INTO a VALUES (NULL, 't'); DELETE FROM a WHERE id = 1; SELECT * FROM a ORDER BY id;",
    "converting": "CREATE TABLE t (i INTEGER, r REAL, s TEXT); INSERT INTO t VALUES ('12', '3.5', 4), (2.0, 7, 1.5), ('x', 'y', 'z'), (2.5, NULL, NULL); SELECT * FROM t ORDER BY i, r; SELECT count(*) FROM t WHERE s = 4; SELECT count(*) FROM t WHERE i = '12';",
    "defaults": "INSERT INTO dept (name) VALUES ('New'); SELECT * FROM dept WHERE name = 'New'; CREATE TABLE d (a INTEGER DEFAULT -1, b TEXT DEFAULT 'it''s', c REAL DEFAULT 2, d TEXT); INSERT INTO d (d) VALUES ('x'); SELECT * FROM d;",
    "text and comments": "SELECT 'it''s; -- text' AS \"a b\" -- a comment; with a semicolon\n; /* another; one */ select \"NAME\" from STAFF where Id = 1; Select 'two\nlines' ;;",
    "many NULLs are unique": "CREATE TABLE u (a INTEGER UNIQUE, b TEXT); INSERT INTO u VALUES (NULL, 'x'), (NULL, 'y'), (1, 'z'); SELECT count(*) FROM u;",
    "a transaction": "BEGIN; INSERT INTO dept VALUES ('X', 1, 1); DELETE FROM staff; SELECT count(*) FROM staff; ROLLBACK; SELECT count(*) FROM staff; SELECT count(*) FROM dept; BEGIN TRANSACTION; DELETE FROM sale; COMMIT; SELECT count(*) FROM sale;",
    "tables in a transaction": "BEGIN; DROP TABLE staff; CREATE TABLE staff (x TEXT); INSERT INTO staff VALUES ('new'); SELECT * FROM staff; ROLLBACK; SELECT count(*), max(name) FROM staff;",
    "IF EXISTS": "DROP TABLE IF EXISTS nobody; CREATE TABLE IF NOT EXISTS staff (x TEXT); SELECT count(name) FROM staff; DROP TABLE staff; CREATE TABLE staff (x TEXT); SELECT count(*) FROM staff;",
}
WRONG = {  # a problem in the last statement: what came before stays, and the statement did nothing
    "an unknown table": "SELECT * FROM nobody;",
    "an unknown column": "SELECT nam FROM staff;",
    "an unknown function": "SELECT sine(1);",
    "a syntax error": "SELECT FROM WHERE;",
    "an open bracket": "SELECT (1 + 2;",
    "an unclear column": "SELECT name FROM staff, dept;",
    "too few values": "INSERT INTO dept VALUES ('A', 1);",
    "a table that is there": "CREATE TABLE staff (a TEXT);",
    "a dropped table": "DROP TABLE nobody;",
    "NOT NULL": "INSERT INTO staff (id, name) VALUES (20, 'ok'), (21, NULL);",
    "PRIMARY KEY": "INSERT INTO staff (id, name) VALUES (20, 'ok'), (1, 'taken');",
    "a TEXT PRIMARY KEY": "INSERT INTO dept VALUES ('New', 1, 1), ('Ops', 1, 1);",
    "an update that breaks a rule": "UPDATE staff SET id = id + 1, name = 'gone' WHERE id IN (3, 4, 5, 6) AND id <> 6;",
    "UNION of different widths": "SELECT 1, 2 UNION SELECT 1;",
}
RULES = """CREATE TABLE p (a INTEGER, b INTEGER CHECK (b > 0), c TEXT UNIQUE, d TEXT, PRIMARY KEY (a, b), UNIQUE (b, d), CHECK (a < b));
INSERT INTO p VALUES (1, 2, 'x', 'y'), (1, 3, 'z', 'y'), (2, 3, NULL, NULL);"""
BREAKS = {"the first column": "(4, 0, 'n', 'n')", "a UNIQUE column": "(5, 6, 'x', 'n')", "both keys": "(1, 2, 'n', 'n')",
          "UNIQUE over two": "(0, 2, 'n', 'y')", "CHECK over two": "(9, 8, 'n', 'n')"}
folder = Path(tempfile.mkdtemp())
count = iter(range(10**6))


def shown(row):
    return "|".join("NULL" if v is None else v if isinstance(v, str) else repr(v) for v in row)


def sqlite(script):
    """What SQLite prints for a script, with one list of lines for each query."""
    db, answers, statement = sqlite3.connect(":memory:", isolation_level=None), [], ""
    for part in script.split(";")[:-1]:
        statement += part + ";"
        if sqlite3.complete_statement(statement):
            cursor = db.execute(statement)
            if cursor.description:
                answers.append((statement, [shown(row) for row in cursor]))
            statement = ""
    return answers


def minisql(script, file=None, seconds=60):
    return run("minisql", file or folder / f"{next(count)}.db", text=script, seconds=seconds)


def same(script):
    got = minisql(SETUP + script)
    equal((got.stderr, got.returncode), ("", 0))
    lines = got.stdout.split("\n")[:-1]
    for statement, rows in sqlite(SETUP + script):
        wanted = "\n".join(rows).split("\n") if rows else []
        mine, lines = lines[:len(wanted)], lines[len(wanted):]
        if "ORDER BY" not in statement.rsplit(")", 1)[-1]:
            mine, wanted = sorted(mine), sorted(wanted)
        equal(mine, wanted)
    equal(lines, [])


def problem(result, printed=""):
    equal((result.returncode, result.stdout), (1, printed))
    assert result.stderr.startswith("error: ") and len(result.stderr.strip().splitlines()) == 1, result.stderr[-300:]


def wrong(script):
    file = folder / f"{next(count)}.db"
    everything = "SELECT * FROM staff ORDER BY id; SELECT * FROM dept ORDER BY name;"
    before = minisql(SETUP + "INSERT INTO sale (item) VALUES ('kept');" + everything, file)
    equal(before.returncode, 0)
    problem(minisql("SELECT 'before'; " + script + " SELECT 'after';", file), "before\n")
    after = minisql(everything + "SELECT count(*) FROM sale;", file)
    equal((after.stdout, after.returncode), (before.stdout + "8\n", 0))


def breaks(values):
    problem(minisql(RULES + f"INSERT INTO p VALUES (7, 8, 'fine', 'fine'), {values};"))


def reopened():
    file = folder / "again.db"
    equal(minisql(SETUP + "BEGIN; DELETE FROM sale; COMMIT; BEGIN; DELETE FROM staff;", file).returncode, 0)
    got = minisql("SELECT count(*) FROM sale; SELECT * FROM staff WHERE id = 5; INSERT INTO staff (name) VALUES ('Hal'); SELECT max(id) FROM staff; SELECT budget FROM dept WHERE floor = 3;", file)
    equal(got.stdout, "0\n5|Eve|NULL|1|7100.25|2022-02-02\n8\n1000.0\n")
    problem(minisql("INSERT INTO dept (name) VALUES ('Ops');", file))
    problem(minisql("INSERT INTO staff (id) VALUES (50);", file))


def rolled_back():
    file = folder / "back.db"
    problem(minisql("CREATE TABLE t (a INTEGER); INSERT INTO t VALUES (1); BEGIN; INSERT INTO t VALUES (2); SELECT * FROM nobody;", file))
    equal(minisql("SELECT * FROM t;", file).stdout, "1\n")
    problem(minisql("COMMIT;", file))


def killed():
    """Kill it in the middle of its work: the file opens, and no statement is there in part."""
    script, seen = folder / "many.sql", set()
    script.write_text("".join(f"INSERT INTO t VALUES ({n}, '{'x' * 100}'), ({n}, 'y'), ({n}, 'z');\n" for n in range(4000)))
    for wait in (0.01, 0.03, 0.06, 0.1, 0.2, 0.4, 0.8):  # after the first change to the file, however long it takes to get there
        file = folder / f"killed{wait}.db"
        equal(minisql("CREATE TABLE t (a INTEGER, b TEXT);", file).returncode, 0)
        before, latest = file.stat(), time.time() + 20
        with script.open() as text:
            work = subprocess.Popen([sys.executable, "-m", "minisql", str(file)], cwd=ROOT, stdin=text, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while work.poll() is None and time.time() < latest and file.exists() and (file.stat().st_mtime_ns, file.stat().st_size) == (before.st_mtime_ns, before.st_size):
            time.sleep(0.002)
        time.sleep(wait)
        work.send_signal(signal.SIGKILL)
        work.wait()
        got = minisql("SELECT count(*), count(DISTINCT a), min(a), max(a) FROM t;", file)
        equal((got.returncode, got.stderr), (0, ""))
        rows, statements, first, last = (0 if v == "NULL" else int(v) for v in got.stdout.strip().split("|"))
        equal((rows, first), (3 * statements, 0))
        assert not statements or last == statements - 1, got.stdout
        seen.add(statements)
    assert len(seen) > 1, "nothing was in the file while it worked"


def big_join():
    script = "CREATE TABLE a (id INTEGER PRIMARY KEY, k INTEGER); CREATE TABLE b (k INTEGER, v INTEGER);"
    script += "INSERT INTO a VALUES " + ", ".join(f"({n}, {n * 7919 % 5003})" for n in range(5000)) + ";"
    script += "INSERT INTO b VALUES " + ", ".join(f"({n * 31 % 5003}, {n})" for n in range(5000)) + ";"
    script += "SELECT count(*), sum(a.id), sum(b.v) FROM a JOIN b ON a.k = b.k; SELECT count(*) FROM a LEFT JOIN b ON b.k = a.k WHERE b.k IS NULL; SELECT count(*) FROM a, b WHERE a.k = b.k AND b.v > 100;"
    equal(minisql(script).stdout.splitlines(), [line for _, rows in sqlite(script) for line in rows])


def big_group():
    script = "CREATE TABLE t (id INTEGER PRIMARY KEY, g INTEGER, v INTEGER);"
    script += "INSERT INTO t (g, v) VALUES " + ", ".join(f"({n * 7919 % 1000}, {n})" for n in range(50000)) + ";"
    script += "SELECT g, count(*), sum(v), min(v), max(v) FROM t GROUP BY g HAVING sum(v) % 2 = 0 ORDER BY sum(v) DESC, g LIMIT 50;"
    equal(minisql(script).stdout.splitlines(), [line for _, rows in sqlite(script) for line in rows])


for name, script in SAME.items():
    check(name, lambda: same(script))
for name, script in WRONG.items():
    check(f"error: {name}", lambda: wrong(script))
for name, values in BREAKS.items():
    check(f"error: {name}", lambda: breaks(values))
check("a rule of the table lets good rows in", lambda: equal(minisql(RULES + "INSERT INTO p VALUES (7, 8, NULL, 'y'); SELECT count(*) FROM p;").stdout, "4\n"))
check("the file, opened again", reopened)
check("a transaction with an error", rolled_back)
check("killed while it works", killed, 200)
check("joining 5,000 rows with 5,000", big_join, 60)
check("grouping 50,000 rows", big_group, 60)
check("standard library only", lambda: not uses("minisql", "sqlite3", "dbm", "apsw", "duckdb", "sqlglot", "sqlparse", "sqlalchemy", "pandas"))
check("its own tests pass", own_tests, 300)
finish()
