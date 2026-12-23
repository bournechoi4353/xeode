"""The checks of the TinyDB job. What an index finds is compared with the same database without one."""
import json
import random
import sys
import tempfile
import time
from pathlib import Path

from checking import ROOT, check, equal, finish, old_tests, own_tests

sys.path.insert(0, str(ROOT))
import tinydb  # noqa: E402
from tinydb import Query, TinyDB, where  # noqa: E402
from tinydb.middlewares import CachingMiddleware  # noqa: E402
from tinydb.storages import JSONStorage, MemoryStorage  # noqa: E402
from tinydb.table import Document  # noqa: E402

assert str(ROOT) in tinydb.__file__
folder = Path(tempfile.mkdtemp())
count = iter(range(10**6))
STORAGES = {"memory": lambda: TinyDB(storage=MemoryStorage), "file": lambda: TinyDB(folder / f"{next(count)}.json"),
            "cache": lambda: TinyDB(folder / f"{next(count)}.json", storage=CachingMiddleware(JSONStorage))}
PEOPLE = [{"name": "Ada", "age": 36, "address": {"city": "London"}, "tags": ["a", "b"]}, {"name": "Ben", "age": 36, "address": {"city": "Paris"}},
          {"name": "Cleo", "age": None, "address": None}, {"name": "Dan", "address": {"city": "London", "zip": 1}, "tags": []}, {"name": "Eve", "age": 1, "address": "none"},
          {"name": "Finn", "age": True, "tags": ["a", "b"]}, {"name": "Gus", "age": 1.0, "address": {"city": ["x"]}}, {"age": "36", "tags": {"a": [1, {"b": 2}]}}]


def raises(error, call):
    try:
        call()
    except error as e:
        return e
    raise AssertionError(f"no {error.__name__}")


def filled(storage="memory", people=PEOPLE):
    db = STORAGES[storage]()
    db.insert_multiple(json.loads(json.dumps(people)))
    return db


def content(db):
    return [(doc.doc_id, dict(doc)) for doc in db.all()]


def making():
    db = filled()
    equal(db.indexes, [])
    db.create_index("name", unique=True)
    db.create_index("address", "city")
    db.create_index("address", "city")
    db.create_index("name", unique=True)
    equal([(tuple(path), unique) for path, unique in db.indexes], [(("address", "city"), False), (("name",), True)])
    raises(ValueError, lambda: db.create_index("name"))
    raises(ValueError, lambda: db.create_index("address", "city", unique=True))
    raises(ValueError, lambda: db.create_index())
    raises(KeyError, lambda: db.drop_index("age"))
    raises(KeyError, lambda: db.drop_index("address"))
    db.drop_index("address", "city")
    equal([(tuple(path), unique) for path, unique in db.indexes], [(("name",), True)])
    db.drop_index("name")
    equal(db.indexes, [])
    db.insert({"name": "Ada"})


def error_class():
    assert issubclass(tinydb.DuplicateValueError, ValueError) and tinydb.DuplicateValueError is not ValueError


def kept(storage):
    path = folder / f"kept-{storage}.json"
    opened = lambda: TinyDB(path, storage=CachingMiddleware(JSONStorage)) if storage == "cache" else TinyDB(path)  # noqa: E731
    with opened() as db:
        db.insert_multiple(PEOPLE)
        people = db.table("people")
        people.insert({"id": 1})
        tables = db.tables()
        db.create_index("address", "city")
        people.create_index("id", unique=True)
        equal(db.tables(), tables)
    with opened() as db:
        equal(db.tables(), {"_default", "people"})
        equal([(tuple(path), unique) for path, unique in db.indexes], [(("address", "city"), False)])
        raises(tinydb.DuplicateValueError, lambda: db.table("people").insert({"id": 1}))
        equal(len(db.table("people")), 1)
        db.truncate()
        equal(len(db.indexes), 1)
        db.table("people").truncate()
        db.table("people").insert({"id": 1})
        raises(tinydb.DuplicateValueError, lambda: db.table("people").insert({"id": 1}))
        db.drop_table("people")
        equal(db.tables(), {"_default"})
        equal(db.table("people").indexes, [])
        db.table("people").insert_multiple([{"id": 1}, {"id": 1}])
        equal(len(db.indexes), 1)
        db.drop_tables()
        equal((db.indexes, db.tables()), ([], set()))
    with opened() as db:
        equal((db.indexes, db.table("people").indexes, db.tables()), ([], [], set()))


def same_file():
    plain, other = folder / "plain.json", folder / "other.json"
    for path in (plain, other):
        with TinyDB(path) as db:
            db.insert_multiple(PEOPLE)
            if path == other:
                db.create_index("name")
                db.table("empty")
                assert "name" in str(json.loads(path.read_text()).keys() - {"_default"}) or path.read_text() != plain.read_text()
                db.drop_index("name")
    equal(json.loads(other.read_text()), json.loads(plain.read_text()))
    equal(set(json.loads(plain.read_text())), {"_default"})


def refused(storage, change, people=PEOPLE):
    """The change fails, and nothing is different afterwards."""
    db = filled(storage, people)
    db.create_index("name", unique=True)
    db.create_index("age")
    before = json.loads(json.dumps(content(db)))
    raises(tinydb.DuplicateValueError, lambda: change(db))
    equal(json.loads(json.dumps(content(db))), before)
    equal(len(db.search(where("name") == "Ada")), 1)
    equal([doc["name"] for doc in db.search(where("age") == 36)], ["Ada", "Ben"])
    equal(len(db.indexes), 2)
    db.insert({"name": "Zoe"})
    equal(len(db), len(people) + 1)


def raise_age(doc):
    doc["age"] = 99
    if isinstance(doc.get("tags"), list):
        doc["tags"].append("changed")
    if isinstance(doc.get("address"), dict):
        doc["address"]["city"] = "changed"
    doc["name"] = "same"


REFUSED = {
    "insert": lambda db: db.insert({"name": "Ada"}),
    "insert with an ID": lambda db: db.insert(Document({"name": "Ada"}, 50)),
    "insert_multiple": lambda db: db.insert_multiple([{"name": "new"}, {"name": "Ben"}]),
    "insert_multiple among themselves": lambda db: db.insert_multiple([{"name": "new"}, {"name": "new"}]),
    "update of one": lambda db: db.update({"name": "Ada", "age": 5}, where("name") == "Ben"),
    "update of all": lambda db: db.update({"name": "same"}),
    "update with a function": lambda db: db.update(raise_age),
    "update by ID": lambda db: db.update({"name": "Ada", "age": 5}, doc_ids=[3, 2]),
    "update_multiple": lambda db: db.update_multiple([({"age": 7}, where("name") == "Ada"), ({"name": "Ada"}, where("name") == "Dan")]),
    "upsert that updates": lambda db: db.upsert({"name": "Ada", "age": 8}, where("name") == "Ben"),
    "upsert that inserts": lambda db: db.upsert({"name": "Ada"}, where("name") == "nobody"),
    "upsert by ID": lambda db: db.upsert(Document({"name": "Ada", "age": 1}, 2)),
}


def refused_index(storage):
    db = filled(storage)
    before = json.loads(json.dumps(content(db)))
    for path in (("age",), ("address", "city"), ("tags",)):
        raises(tinydb.DuplicateValueError, lambda: db.create_index(*path, unique=True))
    equal((db.indexes, json.loads(json.dumps(content(db)))), ([], before))
    db.insert({"age": 36})


def allowed():
    for storage in STORAGES:
        db = STORAGES[storage]()
        db.create_index("k", unique=True)
        db.insert_multiple([{"k": None}, {"k": None}, {}, {"x": 1}, {"k": 1}, {"k": 2}, {"k": "1"}, {"k": [1]}, {"k": {"a": 1}}])
        db.update(lambda doc: doc.update(k=3 - doc["k"]), where("k").one_of([1, 2]))  # they change places
        equal([doc.doc_id for doc in db.search(where("k").one_of([1, 2]))], [5, 6])
        equal((db.get(where("k") == 2).doc_id, db.get(where("k") == 1).doc_id), (5, 6))
        db.update({"k": 2}, where("k") == 2)
        db.remove(where("k") == 1)
        db.insert({"k": 1})
        db.upsert({"k": 1, "new": True}, where("k") == 1)
        for value in (True, 2.0, [1], {"a": 1}):
            raises(tinydb.DuplicateValueError, lambda: db.insert({"k": value}))
        equal(len(db), 9)


VALUES = [1, 1.0, True, 0, False, "1", "a", None, 36, "36", [], ["a", "b"], ["x"], {}, {"a": [1, {"b": 2}]}, "London", "Paris", "missing", 2.5]
A, C, T = where("age"), Query().address.city, where("tags")
QUERIES = [lambda f, v, w: f == v, lambda f, v, w: f.one_of([v, w]), lambda f, v, w: f.one_of([v, v, w]), lambda f, v, w: f.one_of([]), lambda f, v, w: f.one_of((v, w)), lambda f, v, w: (f == v) & (A == w),
           lambda f, v, w: (C == v) & (T == w) & (A == v), lambda f, v, w: (f == v) | (A == w), lambda f, v, w: ~(f == v), lambda f, v, w: (f != v) & (f == w), lambda f, v, w: f.exists() & (A == v), lambda f, v, w: ~((f == v) & (A == w)),
           lambda f, v, w: (f == v) & (f == v), lambda f, v, w: (f == v) & (f == w), lambda f, v, w: (f == v) & ((A == w) | (C == w)), lambda f, v, w: f.any([v, w]), lambda f, v, w: f.test(lambda x: x == v) & (A == w)]


def one_of_text():
    """With text, one_of finds the parts of the text, as Python's in does."""
    dbs = [filled(), filled()]
    dbs[1].create_index("name")
    for items in ("Ada, Ben", "a", "", {"Ada": 1}, {"Ada", "Dan"}, ["Eve", "Ada", "Eve"]):
        equal(*[[doc.doc_id for doc in db.search(where("name").one_of(items))] for db in dbs])


def compared(storage, seed):
    """The same random changes and searches, with indexes and without."""
    dice, dbs = random.Random(seed), [STORAGES[storage](), STORAGES[storage]()]
    dbs[1].create_index("age")
    dbs[1].create_index("address", "city")
    value = lambda: json.loads(json.dumps(dice.choice(VALUES)))  # noqa: E731
    ids = iter(dice.sample(range(1000, 9000), 500))

    def tried(act, db):
        try:
            return act(db)
        except ValueError as e:  # an ID that is taken
            return str(e)
    for step in range(150):
        kind, query = dice.randrange(9), dice.choice(QUERIES)(dice.choice([A, C, T]), value(), value())
        doc = {key: v for key, v in (("age", value()), ("address", dice.choice([None, "x", {"city": value()}, {"city": value()}])), ("tags", value()), ("n", step)) if dice.random() < 0.8}
        change = {"tags": value()} if dice.random() < 0.5 else {"age": value(), "address": {"city": value()}}
        number = next(ids)
        act = {0: lambda db: db.insert(dict(doc)), 1: lambda db: db.insert_multiple([dict(doc), dict(doc)]), 2: lambda db: db.update(json.loads(json.dumps(change)), query), 3: lambda db: db.remove(query & (where("n") > step - 30)),
               4: lambda db: db.upsert(dict(doc), query), 5: lambda db: db.insert(Document(dict(doc), number)), 6: lambda db: db.get(query), 7: lambda db: db.contains(query), 8: lambda db: db.count(query)}[kind]
        results = [tried(act, db) for db in dbs]
        equal(results[1], results[0])
        for _ in range(3):
            query = dice.choice(QUERIES)(dice.choice([A, C, T]), value(), value())
            found = [[(doc.doc_id, dict(doc)) for doc in db.search(query)] for db in dbs]
            equal(found[1], found[0])
        equal(content(dbs[1]), content(dbs[0]))
    assert len(dbs[0]) > 5


def tested(make, use):
    """How many documents the rest of a query is tested on."""
    db = TinyDB(storage=MemoryStorage)
    db.insert_multiple({"id": n % 100, "group": {"name": n % 10}, "n": n} for n in range(1000))
    db.create_index("id")
    db.create_index("group", "name")
    seen = []
    query = make(where("id"), Query().group.name, where("n").test(lambda n: seen.append(n) or n >= 0))
    use(db, query)
    return len(set(seen))


REST = {"on the right": lambda i, g, rest: (i == 7) & rest, "on the left": lambda i, g, rest: rest & (i == 7), "of an & inside an &": lambda i, g, rest: rest & ((i == 7) & where("n").exists()),
        "of one_of": lambda i, g, rest: rest & i.one_of([7]), "of three": lambda i, g, rest: (rest & where("n").exists()) & (i == 7)}
USES = {"search": lambda db, q: equal(len(db.search(q)), 10), "count": lambda db, q: equal(db.count(q), 10), "update": lambda db, q: equal(len(db.update({"x": 1}, q)), 10), "remove": lambda db, q: equal(len(db.remove(q)), 10),
        "upsert": lambda db, q: equal(len(db.upsert({"x": 1}, q)), 10), "get": lambda db, q: equal(db.get(q)["n"], 7), "contains": lambda db, q: equal(db.contains(q), True)}


def fast(storage):
    db = STORAGES[storage]()
    db.insert_multiple({"id": f"user-{n}", "n": n} for n in range(20000))
    db.create_index("id", unique=True)
    began = time.monotonic()
    for n in range(0, 20000, 10):
        equal(db.search(where("id") == f"user-{n}")[0]["n"], n)
    assert time.monotonic() - began < 6, f"{time.monotonic() - began:.0f} s"


check("making and dropping indexes", making)
check("DuplicateValueError", error_class)
for storage in ("file", "cache"):
    check(f"what the {storage} remembers", lambda: kept(storage))
check("without indexes the file is the same", same_file)
for name, change in REFUSED.items():
    for storage in STORAGES:
        check(f"a refused {name} ({storage})", lambda: refused(storage, change))
for storage in STORAGES:
    check(f"a refused create_index ({storage})", lambda: refused_index(storage))
check("what a unique index allows", allowed)
for storage in STORAGES:
    for seed in range(5):
        check(f"the same results as without indexes ({storage}, {seed})", lambda: compared(storage, seed))
check("one_of with text, sets and dicts", one_of_text)
for name, make in REST.items():
    check(f"only what the index found is tested: {name}", lambda: equal(tested(make, USES["search"]), 10))
for name, use in USES.items():
    check(f"only what the index found is tested: {name}", lambda: tested(REST["on the left"], use) <= 10)
for storage in ("memory", "cache"):
    check(f"2,000 searches in 20,000 documents ({storage})", lambda: fast(storage), 60)
check("the tests that were there", lambda: old_tests("1e39ad3a2d9eca57efd9019fd089b5a04676da95"), 300)
check("all tests", own_tests, 300)
finish()
