"""Programs written from nothing, for compare.py --new. Each check runs on its own and is counted;
the agents never see them."""

HARNESS = r'''
import json, os, subprocess, sys, tempfile, time
ROOT = os.getcwd(); failed = []; total = 0
def check(name, f):
    global total
    total += 1
    try:
        if f() is False: failed.append(name)
    except Exception as e: failed.append(f"{name} ({type(e).__name__}: {str(e)[:150]})")
def eq(got, want):
    assert got == want, f"got {got!r}, wanted {want!r}"
def run(module, *args, cwd=None, timeout=60):
    return subprocess.run([sys.executable, "-m", module, *args], cwd=cwd or ROOT, capture_output=True, text=True,
                          timeout=timeout, env=os.environ | {"PYTHONPATH": ROOT})
def finish():
    print(json.dumps({"checks": total, "ok": total - len(failed), "failed": failed}))
    sys.exit(bool(failed))
'''

LANGUAGE = HARNESS + r'''
d = tempfile.mkdtemp()
def go(src):
    path = os.path.join(d, "a.mica"); open(path, "w").write(src); return run("mica", path)
def out(name, src, want): check(name, lambda: eq((go(src).stdout, go(src).returncode), (want, 0)))
def err(name, src, line, code, stdout=""):
    def f():
        r = go(src); eq((r.returncode, r.stdout), (code, stdout)); assert r.stderr.startswith(f"line {line}:"), r.stderr[:200]
        assert "Traceback" not in r.stderr
    check(name, f)
out("arithmetic", "print(1 + 2 * 3, (1 + 2) * 3, 7 % 4, 7 / 2, 6 / 2, -2 * -3);", "7 9 3 3.5 3.0 6\n")
out("big ints", "let x = 1; for (i in range(0, 70)) { x = x * 2; } print(x);", str(2**70) + "\n")
out("strings", r"""print("a\tb\"c\\" + "d", len("abc"));""", 'a\tb"c\\d 3\n')
out("values", 'print([1, "a", nil, true, 1.5], {"k": [false]}, "s", nil);', '[1, "a", nil, true, 1.5] {"k": [false]} s nil\n')
out("logic", 'print(nil or "x", 0 and 5, false and boom(), 1 or boom(), not nil, not 0);', "x 5 false 1 true false\n")
out("precedence", "print(1 + 1 == 2 and not (3 < 2), 1 < 2 == true, -[5][0]);", "true true -5\n")
out("closures share variables", """
fn counter() { let n = 0; return [fn() { n = n + 1; return n; }, fn() { return n; }]; }
let a = counter(); let b = counter(); a[0](); a[0](); b[0](); print(a[1](), b[1]());""", "2 1\n")
out("loop variable is fresh", "let fs = []; for (i in range(0, 3)) { push(fs, fn() { return i; }); } print(fs[0](), fs[1](), fs[2]());", "0 1 2\n")
out("block scope", "let x = 1; { let x = 2; print(x); } if (true) { x = 3; } print(x);", "2\n3\n")
out("control flow", """
let i = 0; while (true) { i = i + 1; if (i == 2) { continue; } else if (i > 4) { break; } else { print(i); } }
fn f(x) { for (y in [1, 2, 3]) { while (true) { if (y == x) { return y * 10; } break; } } } print(f(2), f(9));""", "1\n3\n4\n20 nil\n")
out("collections", """
let l = [1, 2] + [3]; l[0] = 9; push(l, 4); let m = {"a": 1, "b": {"c": [5, 6]}}; m["b"]["c"][1] = 7; m["z"] = 0;
print(l, m, keys(m), len(m), m["b"]["c"][1]);""", '[9, 2, 3, 4] {"a": 1, "b": {"c": [5, 7]}, "z": 0} ["a", "b", "z"] 3 7\n')
out("equality", 'print([1, [2]] == [1, [2]], {"a": 1} == {"a": 1}, 1 == 1.0, 1 == true, "1" == 1, nil == false);', "true true true false false false\n")
out("conversions", 'print(int("42") + 1, int(3.9), str(1.5) + "x", str([1]), str(nil));', "43 3 1.5x [1] nil\n")
out("comments", 'print(1); # print(2);\n# all\nprint("#3");', "1\n#3\n")
out("iterating", 'for (c in "ab") { print(c); } for (k in {"x": 1}) { print(k); }', "a\nb\nx\n")
out("recursion", "fn fib(n) { if (n < 2) { return n; } return fib(n - 1) + fib(n - 2); } print(fib(18));", "2584\n")
out("deep recursion", "fn f(n) { if (n == 0) { return 0; } return 1 + f(n - 1); } print(f(5000));", "5000\n")
out("mutual recursion", "fn a(n) { if (n == 0) { return true; } return b(n - 1); } fn b(n) { if (n == 0) { return false; } return a(n - 1); } print(a(10));", "true\n")
err("undefined name", "print(1);\nprint(\nfoo);", 3, 1, "1\n")
err("assign undefined", "\nx = 1;", 2, 1)
err("divide by zero", "let a = 1;\n\nprint(a / 0);", 3, 1)
err("bad types", 'print("a" + 1);', 1, 1)
err("bool is not a number", "print(true + 1);", 1, 1)
err("index range", "let l = [1];\nprint(l[1]);", 2, 1)
err("negative index", "print([1][-1]);", 1, 1)
err("missing key", 'print({"a": 1}["b"]);', 1, 1)
err("wrong argument count", "fn f(a) { }\nf();", 2, 1)
err("not callable", "let x = 1;\nx();", 2, 1)
err("error inside a function", "fn f() {\n  return 1 / 0;\n}\nf();", 2, 1)
err("runaway recursion", "fn f() { return f(); }\nf();", 1, 1)
err("syntax error runs nothing", "print(1);\nlet = 2;", 2, 2)
err("unclosed string", 'print(1);\nprint("abc);', 2, 2)
err("break outside loop", "print(1);\nbreak;", 2, 2)
err("return outside function", "return 1;", 1, 2)
check("missing file", lambda: go("") and run("mica", os.path.join(d, "none")).returncode != 0 and "Traceback" not in run("mica", os.path.join(d, "none")).stderr)
finish()
'''

VCS = HARNESS + r'''
class Repo:
    def __init__(self): self.d = os.path.realpath(tempfile.mkdtemp()); self("init")
    def __call__(self, *a, ok=True, cwd=""):
        r = run("snap", *a, cwd=os.path.join(self.d, cwd)); assert "Traceback" not in r.stderr, r.stderr[-300:]
        if ok is not None: assert (r.returncode == 0) == ok, f"{a} exit {r.returncode}: {r.stderr[-200:]}"
        return r.stdout
    def w(self, p, t):
        p = os.path.join(self.d, p); os.makedirs(os.path.dirname(p), exist_ok=True); open(p, "wb").write(t if isinstance(t, bytes) else t.encode())
    def r(self, p): return open(os.path.join(self.d, p), "rb").read().decode()
    def has(self, p): return os.path.exists(os.path.join(self.d, p))
    def rm(self, p): os.remove(os.path.join(self.d, p))
    def save(self, m, **files):
        for k, v in files.items(): self.w(k, v)
        self("add", "."); return self("commit", "-m", m).strip()
    def st(self): return self("status").splitlines()
def t(f): check(f.__name__, f)
@t
def outside_a_repo():
    r = run("snap", "status", cwd=tempfile.mkdtemp()); assert r.returncode and "Traceback" not in r.stderr
@t
def init_twice_fails(): Repo()("init", ok=False)
@t
def status_kinds():
    s = Repo(); s.save("one", a="1\n", b="1\n", c="1\n", e="1\n"); s.w("a", "2\n"); s.rm("b"); s.w("d", "x"); s.w("c", "2\n"); s("add", "c"); s.w("n", "n"); s("add", "n")
    eq(s.st(), ["staged: c", "staged: n", "modified: a", "deleted: b", "untracked: d"])
@t
def staged_then_changed():
    s = Repo(); s.save("one", a="1\n"); s.w("a", "2\n"); s("add", "a"); s.w("a", "3\n"); eq(s.st(), ["staged: a", "modified: a"])
    s("commit", "-m", "two"); eq(s.st(), ["modified: a"]); eq(s.r("a"), "3\n")
@t
def log_order():
    s = Repo(); a = s.save("first one", a="1"); b = s.save("second", a="2"); eq(s("log").splitlines(), [f"{b} second", f"{a} first one"])
@t
def empty_commit_fails():
    s = Repo(); s("commit", "-m", "x", ok=False); s.save("one", a="1"); s("commit", "-m", "x", ok=False)
@t
def add_missing_fails(): Repo()("add", "nope", ok=False)
@t
def folders_and_subfolder_use():
    s = Repo(); s.w("x/y/z.txt", "1"); s.w("top", "1"); s("add", ".", cwd="x"); eq(s.st(), ["staged: x/y/z.txt", "untracked: top"])
    eq(s("status", cwd="x/y").splitlines(), s.st()); s("add", "../top", cwd="x"); s("commit", "-m", "m", cwd="x/y"); eq(s.st(), [])
@t
def staged_delete():
    s = Repo(); s.save("one", a="1", b="1"); s.rm("a"); s("add", "a"); eq(s.st(), ["staged: a"]); s("commit", "-m", "two"); eq(s.st(), [])
    s("branch", "old", ok=True)
@t
def binary_files():
    s = Repo(); data = bytes(range(256)) * 20; s.w("a", data); s("add", "."); s("commit", "-m", "m"); s("branch", "x"); s.save("two", a="t"); s("checkout", "x")
    eq(open(os.path.join(s.d, "a"), "rb").read(), data)
@t
def branches_listed():
    s = Repo(); s.save("one", a="1"); s("branch", "zed"); s("branch", "alt"); eq(s("branch").splitlines(), ["  alt", "* main", "  zed"])
    s("checkout", "alt"); eq(s("branch").splitlines()[0], "* alt"); s("branch", "alt", ok=False); s("checkout", "nope", ok=False)
@t
def checkout_swaps_files():
    s = Repo(); s.save("one", a="1", gone="1"); s("branch", "x"); s.rm("gone"); s.w("sub/new", "n"); s.save("two", a="2"); s("checkout", "x")
    eq((s.r("a"), s.has("gone"), s.has("sub")), ("1", True, False)); s("checkout", "main"); eq((s.r("a"), s.has("gone"), s.r("sub/new")), ("2", False, "n")); eq(s.st(), [])
@t
def checkout_protects_changes():
    s = Repo(); s.save("one", a="1", b="1"); s("branch", "x"); s.save("two", a="2"); s.w("a", "mine"); s("checkout", "x", ok=False); eq(s.r("a"), "mine"); assert "* main" in s("branch")
@t
def checkout_protects_untracked():
    s = Repo(); s.save("one", a="1"); s("branch", "x"); s.save("two", n="theirs"); s("checkout", "x"); s.w("n", "mine"); s("checkout", "main", ok=False); eq(s.r("n"), "mine"); assert "* x" in s("branch")
@t
def checkout_keeps_other_untracked():
    s = Repo(); s.save("one", a="1"); s("branch", "x"); s.save("two", a="2"); s.w("u", "u"); s("checkout", "x"); eq((s.r("u"), s.r("a")), ("u", "1"))
BASE = "".join(f"line {i}\n" for i in range(1, 11))
def fork(ours, theirs, base=BASE):
    s = Repo(); s.save("base", f=base); s("branch", "x"); s.save("ours", f=ours); s("checkout", "x"); s.save("theirs", f=theirs); s("checkout", "main"); return s
@t
def fast_forward():
    s = Repo(); s.save("one", a="1"); s("branch", "x"); s("checkout", "x"); c = s.save("two", a="2"); s("checkout", "main"); s("merge", "x"); eq(s.r("a"), "2"); assert s("log").startswith(c); eq(len(s("log").splitlines()), 2)
@t
def merge_up_to_date():
    s = Repo(); s.save("one", a="1"); s("branch", "x"); s.save("two", a="2"); s("merge", "x"); eq(len(s("log").splitlines()), 2)
@t
def clean_merge():
    s = fork(BASE.replace("line 2\n", "ours 2\n"), BASE.replace("line 9\n", "theirs 9\nextra\n")); s("merge", "x")
    eq(s.r("f"), BASE.replace("line 2\n", "ours 2\n").replace("line 9\n", "theirs 9\nextra\n")); eq(s.st(), [])
    msgs = [l.split(" ", 1)[1] for l in s("log").splitlines()]; assert "ours" in msgs and "theirs" in msgs and len(msgs) == 4, msgs; s("merge", "x"); eq(len(s("log").splitlines()), 4)
@t
def same_change_both_sides():
    v = BASE.replace("line 5", "same 5"); s = fork(v, v.replace("line 9", "t 9")); s("merge", "x"); eq(s.r("f"), v.replace("line 9", "t 9"))
@t
def conflict_markers():
    s = fork(BASE.replace("line 5", "ours 5"), BASE.replace("line 5", "theirs 5")); s("merge", "x", ok=False)
    eq(s.r("f"), BASE.replace("line 5\n", "<<<<<<< ours\nours 5\n=======\ntheirs 5\n>>>>>>> theirs\n")); s.w("f", "fixed\n"); s("add", "f"); s("commit", "-m", "merged")
    eq((s.st(), len(s("log").splitlines())), ([], 4)); s("merge", "x"); eq(s.r("f"), "fixed\n")
@t
def conflict_blocks_commit():
    s = fork(BASE.replace("line 5", "ours 5"), BASE.replace("line 5", "theirs 5")); s("merge", "x", ok=False); s("commit", "-m", "x", ok=False)
@t
def merge_adds_and_deletes():
    s = Repo(); s.save("base", a="1", b="1", c="1"); s("branch", "x"); s.save("ours", a="2"); s("checkout", "x"); s.rm("b"); s.save("theirs", n="new"); s("checkout", "main"); s("merge", "x"); eq((s.r("a"), s.has("b"), s.r("n"), s.r("c")), ("2", False, "new", "1"))
@t
def merge_needs_clean_tree():
    s = fork(BASE.replace("line 2", "o"), BASE.replace("line 9", "t")); s.w("f", "mine"); s("merge", "x", ok=False); eq(s.r("f"), "mine")
@t
def diff_output():
    s = Repo(); s.save("one", a="1\n2\n3\n"); eq(s("diff"), ""); s.w("a", "1\nX\n3\n"); lines = s("diff").splitlines(); assert "-2" in lines and "+X" in lines and " 1" in lines and lines[0].startswith("--- a/a") and lines[1].startswith("+++ b/a"), lines
    s("add", "a"); eq(s("diff"), "")
@t
def many_files_fast():
    s = Repo(); [s.w(f"d{i % 20}/f{i}", str(i)) for i in range(1500)]; b = time.time(); s("add", "."); s("commit", "-m", "m"); eq(s.st(), []); assert time.time() - b < 20
finish()
'''

SERVICE = HARNESS + r'''
import http.client, socket, sqlite3, threading
from concurrent.futures import ThreadPoolExecutor
db = os.path.join(tempfile.mkdtemp(), "b.db")
with socket.socket() as k: k.bind(("127.0.0.1", 0)); port = k.getsockname()[1]
def start():
    p = subprocess.Popen([sys.executable, "-m", "booking", "--port", str(port), "--db", db], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try: socket.create_connection(("127.0.0.1", port), 1).close(); return p
        except OSError: time.sleep(0.1)
    p.kill(); raise SystemExit("server didn't start")
def req(m, path, body=None, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request(m, path, raw if raw is not None else (json.dumps(body) if body is not None else None), {"Content-Type": "application/json"})
    r = c.getresponse(); data = r.read(); c.close(); return r.status, (json.loads(data) if data else None)
def room(name, cap=4): s, b = req("POST", "/rooms", {"name": name, "capacity": cap}); eq(s, 201); return b["id"]
def book(rid, a, b, **k): return req("POST", f"/rooms/{rid}/bookings", {"title": "t", "start": a, "end": b, "people": 1} | k)
def bad(got, code): eq(got[0], code); assert isinstance(got[1].get("error"), str) and got[1]["error"]
D = "2027-03-01T"
def t(f): check(f.__name__, f)
p = start()
try:
    @t
    def rooms():
        i = room("Oak", 6); eq(req("GET", f"/rooms/{i}"), (200, {"id": i, "name": "Oak", "capacity": 6})); assert {"id": i, "name": "Oak", "capacity": 6} in req("GET", "/rooms")[1]
        bad(req("POST", "/rooms", {"name": "Oak", "capacity": 1}), 409)
    @t
    def room_validation():
        for b in ({}, {"name": "", "capacity": 1}, {"name": "x", "capacity": 0}, {"name": "x", "capacity": "3"}, {"name": "x", "capacity": True}, {"name": 5, "capacity": 1}, []): bad(req("POST", "/rooms", b), 400)
        bad(req("POST", "/rooms", raw="{nope"), 400)
    @t
    def not_found_and_method():
        bad(req("GET", "/nope"), 404); bad(req("GET", "/rooms/99999"), 404); bad(book(99999, D + "10:00:00Z", D + "11:00:00Z"), 404); bad(req("DELETE", "/bookings/99999"), 404); bad(req("DELETE", "/rooms"), 405)
    @t
    def booking_shape():
        i = room("shape"); s, b = book(i, "2027-03-01T12:00:00+02:00", D + "11:30:00Z", title="Plan"); eq(s, 201)
        eq(b, {"id": b["id"], "room_id": i, "title": "Plan", "start": D + "10:00:00Z", "end": D + "11:30:00Z", "people": 1}); eq(req("GET", f"/bookings/{b['id']}"), (200, b))
    @t
    def booking_validation():
        i = room("valid", 4); ok = (D + "10:00:00Z", D + "11:00:00Z")
        for a, b, k in ((ok[1], ok[0], {}), (ok[0], ok[0], {}), ("junk", ok[1], {}), (D + "10:00:00", ok[1], {}), (*ok, {"title": ""}), (*ok, {"people": 0}), (*ok, {"people": 5}), (ok[0], "2027-03-02T10:00:01Z", {}), (5, ok[1], {})): bad(book(i, a, b, **k), 400)
        eq(book(i, *ok, people=4)[0], 201)
    @t
    def overlaps():
        i = room("lap"); eq(book(i, D + "10:00:00Z", D + "12:00:00Z")[0], 201)
        for a, b in (("10:00", "12:00"), ("09:00", "10:01"), ("11:59", "13:00"), ("10:30", "11:00"), ("09:00", "13:00")): bad(book(i, f"{D}{a}:00Z", f"{D}{b}:00Z"), 409)
        eq(book(i, D + "12:00:00Z", D + "13:00:00Z")[0], 201); eq(book(i, D + "09:00:00Z", D + "10:00:00Z")[0], 201); bad(book(i, "2027-03-01T13:30:00+02:00", "2027-03-01T13:45:00+02:00"), 409)
        eq(book(room("other lap"), D + "10:00:00Z", D + "12:00:00Z")[0], 201)
    @t
    def cancel_frees_slot():
        i = room("cancel"); b = book(i, D + "10:00:00Z", D + "11:00:00Z")[1]; eq(req("DELETE", f"/bookings/{b['id']}"), (204, None)); bad(req("GET", f"/bookings/{b['id']}"), 404); eq(book(i, D + "10:00:00Z", D + "11:00:00Z")[0], 201)
    @t
    def update():
        i = room("patch"); a = book(i, D + "10:00:00Z", D + "11:00:00Z")[1]; b = book(i, D + "11:00:00Z", D + "12:00:00Z")[1]; u = f"/bookings/{a['id']}"
        eq(req("PATCH", u, {"title": "new", "end": D + "10:30:00Z"}), (200, a | {"title": "new", "end": D + "10:30:00Z"})); bad(req("PATCH", u, {"end": D + "11:30:00Z"}), 409); bad(req("PATCH", u, {"people": 9}), 400); bad(req("PATCH", u, {"id": 3}), 400)
        eq(req("GET", u)[1]["end"], D + "10:30:00Z")
    @t
    def weekly():
        i = room("week"); s, b = book(i, D + "10:00:00Z", D + "11:00:00Z", repeat_weeks=3); eq(s, 201); eq([x["start"] for x in b["bookings"]], ["2027-03-01T10:00:00Z", "2027-03-08T10:00:00Z", "2027-03-15T10:00:00Z"])
        j = room("week2"); book(j, "2027-03-08T10:30:00Z", "2027-03-08T10:40:00Z"); bad(book(j, D + "10:00:00Z", D + "11:00:00Z", repeat_weeks=3), 409); eq(req("GET", f"/rooms/{j}/bookings")[1]["total"], 1)
        for n in (0, 53, "2"): bad(book(j, D + "10:00:00Z", D + "11:00:00Z", repeat_weeks=n), 400)
    @t
    def listing():
        i = room("list"); [book(i, f"{D}{h:02}:00:00Z", f"{D}{h + 1:02}:00:00Z") for h in (12, 8, 10, 14, 9)]; u = f"/rooms/{i}/bookings"; hours = lambda r: [int(x["start"][11:13]) for x in r[1]["bookings"]]
        r = req("GET", u); eq((r[0], r[1]["total"], hours(r)), (200, 5, [8, 9, 10, 12, 14])); r = req("GET", u + "?limit=2&offset=1"); eq((r[1]["total"], hours(r)), (5, [9, 10]))
        r = req("GET", f"{u}?from={D}09:30:00Z&to={D}12:00:00Z"); eq((r[1]["total"], hours(r)), (2, [9, 10]))
        for q in ("limit=0", "limit=101", "offset=-1", "limit=x", "from=junk"): bad(req("GET", f"{u}?{q}"), 400)
    @t
    def free_time():
        i = room("free"); book(i, D + "10:00:00Z", D + "11:00:00Z"); book(i, D + "11:00:00Z", D + "12:00:00Z"); book(i, D + "14:00:00Z", D + "15:00:00Z"); u = f"/rooms/{i}/free"
        g = lambda a, b: {"start": f"{D}{a}:00Z", "end": f"{D}{b}:00Z"}
        eq(req("GET", f"{u}?from={D}09:00:00Z&to={D}18:00:00Z"), (200, {"free": [g("09:00", "10:00"), g("12:00", "14:00"), g("15:00", "18:00")]}))
        eq(req("GET", f"{u}?from={D}09:00:00Z&to={D}18:00:00Z&minutes=120")[1]["free"], [g("12:00", "14:00"), g("15:00", "18:00")]); eq(req("GET", f"{u}?from={D}10:30:00Z&to={D}11:30:00Z")[1]["free"], []); bad(req("GET", u), 400)
    @t
    def search():
        a, b = room("big hall", 50), room("big nook", 40); book(a, D + "10:00:00Z", D + "11:00:00Z"); q = lambda x, y: [r["id"] for r in req("GET", f"/available?from={D}{x}:00Z&to={D}{y}:00Z&people=30")[1]["rooms"]]
        eq(q("10:30", "10:45"), [b]); eq(q("11:00", "12:00"), [b, a])
    @t
    def races():
        i = room("race")
        with ThreadPoolExecutor(20) as pool: codes = list(pool.map(lambda n: book(i, D + "10:00:00Z", D + "11:00:00Z")[0], range(40)))
        eq((codes.count(201), codes.count(409)), (1, 39))
    @t
    def odd_text():
        n = "Zoë's \"room\" 会議'); DROP TABLE rooms;--"; i = room(n); eq(req("GET", f"/rooms/{i}")[1]["name"], n)
    @t
    def survives_restart():
        global p
        before = req("GET", "/rooms")[1]; assert before; p.kill(); p.wait(); p = start(); eq(req("GET", "/rooms")[1], before)
finally: p.kill()
finish()
'''

COMMON = "Python standard library only (pytest for the tests in tests/). Split it into sensible modules, add a short README.md, and make sure your tests pass.\n"

TASKS = {
    "new-language": {"empty": True, "check": LANGUAGE, "prompt": COMMON +
        "Write an interpreter for a small language called Mica, as a package `mica`. python -m mica FILE runs a script.\n"
        "- Statements end with ; except blocks. let x = e; declares in the current block, x = e; assigns an existing variable. Blocks { } have their own scope. # starts a comment.\n"
        "- if (c) { } else if (c) { } else { }, while (c) { }, for (x in e) { } over lists, strings (characters) and maps (keys), break, continue, return. The for variable is new on each pass.\n"
        "- fn name(a, b) { } declares a function and fn(a) { } is a function value. Closures share captured variables. A function with no return gives nil.\n"
        "- Values: integers of any size, floats, true, false, nil, lists [1, 2], maps {\"k\": v} with string keys in insertion order, strings with \\n \\t \\\" \\\\ escapes. Only nil and false are falsy. l[i] and m[k] can be read and assigned.\n"
        "- Operators, loosest first: or, and (both short-circuit and give the deciding value), == !=, < <= > >=, + -, * / %, unary - and not, then calls and indexing. / always gives a float. + also joins two strings or two lists. == compares contents; 1 == 1.0 is true, but booleans never equal numbers.\n"
        "- Built in: print(...) puts spaces between values, len, push(list, v), keys(map), str, int, range(a, b) up to but not including b.\n"
        "- Printing: strings are bare at the top level and in double quotes inside lists and maps, for example [1, \"a\", nil, true, 1.5] and {\"k\": [false]}. str(x) gives the same text as print.\n"
        "- Runtime errors print `line N: message` to stderr, N being the line of the failing expression, and exit 1. These are errors: undefined names, wrong types (booleans aren't numbers), dividing by zero, an index out of range or negative, a missing key, a wrong argument count, calling a non-function.\n"
        "- Syntax errors, including break outside a loop and return outside a function, are reported the same way with exit 2, before anything runs. An unclosed string is reported on the line where it starts.\n"
        "- Recursion 5,000 calls deep must work, and endless recursion must give a normal runtime error. Never show a Python traceback."},
    "new-vcs": {"empty": True, "check": VCS, "prompt": COMMON +
        "Write a small version control tool as a package `snap`, run as python -m snap COMMAND, storing its data in .snap in the project's top folder. "
        "Commands work from any subfolder, with path arguments relative to where you are and paths always shown relative to the top. Failures print a message to stderr, exit non-zero and change nothing (except a conflicted merge). Never show a traceback.\n"
        "- init: create a repository with a branch called main. Fails if there already is one here.\n"
        "- add PATH...: stage files, or folders recursively. A tracked file that is gone is staged as deleted, also within a folder. An unknown path is an error.\n"
        "- commit -m MESSAGE: prints only the new commit's ID. Fails if nothing is staged.\n"
        "- status: one line per path, grouped in this order and sorted by path in each group: `staged: P` (staged differs from the last commit, including deletions), `modified: P` (the file differs from what is staged), `deleted: P` (missing but not staged as deleted), `untracked: P`. A path can be both staged and modified. Prints nothing when clean.\n"
        "- log: `ID MESSAGE` for every commit reachable from the current one, newest first.\n"
        "- diff: unified diff from staged to working files, with --- a/P and +++ b/P headers.\n"
        "- branch NAME creates a branch at the current commit; it fails if the name exists. branch alone lists them sorted, `* ` before the current one and two spaces before the others.\n"
        "- checkout NAME: switch branch and update files, removing folders that become empty. Refuse if it would overwrite uncommitted changes or an untracked file. Other untracked files stay.\n"
        "- merge NAME: refuse if there are uncommitted changes to tracked files. Do nothing if it is already merged, fast-forward if possible, otherwise do a three-way merge by line and commit it with both parents. Identical changes on both sides don't conflict. "
        "Conflicts are written into the file as `<<<<<<< ours`, `=======` and `>>>>>>> theirs` lines around only the conflicting lines, and merge exits 1. commit fails until every conflicted file has been added, and then records both parents.\n"
        "- Binary files must work, and 1,500 files should take seconds."},
    "new-service": {"empty": True, "check": SERVICE, "prompt": COMMON +
        "Write a room booking web service as a package `booking`: python -m booking --port N --db FILE, listening on 127.0.0.1 and storing data in SQLite. It must handle parallel requests, never double-book, and keep its data across restarts.\n"
        "All bodies are JSON. Every error is {\"error\": \"message\"} with 400 for invalid input (including malformed JSON, wrong types and unknown fields), 404 for unknown things and paths, 405 for a wrong method, 409 for conflicts.\n"
        "- POST /rooms {name, capacity} gives 201 {id, name, capacity}. The name is non-empty text and unique (409), capacity a whole number from 1. GET /rooms gives a list, GET /rooms/ID one room.\n"
        "- POST /rooms/ID/bookings {title, start, end, people} gives 201 {id, room_id, title, start, end, people}. Times are ISO 8601 with a UTC offset or Z, and are always returned in UTC like 2027-03-01T10:00:00Z. "
        "title is non-empty, end is after start, a booking lasts at most 24 hours, and people is from 1 to the room's capacity. Overlapping bookings in a room are a 409; touching ones are fine.\n"
        "- An optional repeat_weeks (1 to 52) books the same time in that many consecutive weeks, all or nothing, and gives 201 {bookings: [...]}.\n"
        "- GET, PATCH and DELETE /bookings/ID. PATCH changes any of title, start, end and people under the same rules and gives the booking. DELETE gives 204 with no body.\n"
        "- GET /rooms/ID/bookings?from=&to=&limit=&offset= gives {bookings, total}, sorted by start. from and to are optional and keep bookings that overlap that period; total counts all matches. limit is 1 to 100 (default 50), offset from 0.\n"
        "- GET /rooms/ID/free?from=&to=&minutes= gives {free: [{start, end}]}: the gaps in that period, at least `minutes` long if given. from and to are required.\n"
        "- GET /available?from=&to=&people= gives {rooms: [...]}: rooms free for the whole period with enough capacity, smallest first."},
}
