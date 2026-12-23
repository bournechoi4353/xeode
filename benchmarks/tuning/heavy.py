"""Larger tasks for compare.py: Django's whole source tree (about 490,000 lines of Python), and an
app written from nothing. The checks are never shown to the agents."""

BUGS_CHECK = '''
import django
from django.conf import settings
settings.configure(INSTALLED_APPS=["django.contrib.auth", "django.contrib.contenttypes"], USE_I18N=False, USE_TZ=True,
    DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}, ALLOWED_HOSTS=["*"])
django.setup()
from django.core.management import call_command
call_command("migrate", verbosity=0)
from django.contrib.auth.models import User
from django.db.models import Q
User.objects.create(username="ann"); User.objects.create(username="bob")
assert [u.username for u in User.objects.filter(Q(pk__in=[]) | Q(username="ann"))] == ["ann"]
assert not User.objects.filter(Q(pk__in=[]) | Q(pk__in=[])).exists()
assert User.objects.filter(~Q(pk__in=[]) | Q(username="ann")).count() == 2
from django import forms
class F(forms.Form): name = forms.CharField()
FS = forms.formset_factory(F, can_delete=True)
data = {"form-TOTAL_FORMS": "2", "form-INITIAL_FORMS": "1", "form-0-name": "a", "form-1-name": "", "form-1-DELETE": "on"}
assert FS(data).is_valid() and not FS(data | {"form-0-name": ""}).is_valid()
from django.http import HttpResponse
from django.test import RequestFactory
from django.views.decorators.cache import cache_page
from django.views.decorators.vary import vary_on_cookie
view = cache_page(60)(vary_on_cookie(lambda r: HttpResponse(r.META.get("HTTP_COOKIE", ""))))
get = lambda c: view(RequestFactory().get("/", HTTP_COOKIE=c)).content
assert (get("u=1"), get("u=2"), get("u=1")) == (b"u=1", b"u=2", b"u=1")
from django.core.paginator import Paginator
p = Paginator(list(range(22)), 10, orphans=3)
assert p.num_pages == 2 and len(p.page(2)) == 12 and not p.page(2).has_next()
'''

COLOR_CHECK = '''
import django, pathlib
from django.conf import settings
settings.configure(INSTALLED_APPS=[], USE_I18N=False, DATABASES={"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}})
django.setup()
from django import forms
from django.core.exceptions import ValidationError
from django.core.validators import validate_hex_color
from django.db import connection, models
from django.db.migrations.writer import MigrationWriter
def bad(f, *a):
    try: f(*a)
    except ValidationError as e: return e.messages
    raise AssertionError(a)
for ok in ("#fff", "#A1b2C3"): validate_hex_color(ok)
for no in ("fff", "#ffff", "#ggg", "#fff\\\\n".replace("\\\\n", chr(10)), "", "#12345", "red"): assert bad(validate_hex_color, no) == ["Enter a valid color."]
f = forms.ColorField()
assert f.clean(" #ABC ") == "#aabbcc" and f.clean("#A1B2C3") == "#a1b2c3" and isinstance(f.widget, forms.ColorInput)
assert bad(f.clean, "red") == ["Enter a valid color."] and forms.ColorField(required=False).clean("") == ""
class Paint(models.Model):
    c = models.ColorField()
    class Meta: app_label = "x"
c = Paint._meta.get_field("c")
assert c.max_length == 7 and isinstance(c.formfield(), forms.ColorField) and "max_length" not in c.deconstruct()[3]
assert c.deconstruct()[1] == "django.db.models.ColorField"
assert "models.ColorField(" in MigrationWriter.serialize(c)[0]
with connection.schema_editor() as s: s.create_model(Paint)
p = Paint(c="#FA0"); p.full_clean(); assert p.c == "#ffaa00"; p.save()
q = Paint.objects.create(c="#0F0")
assert Paint.objects.get(pk=q.pk).c == "#00ff00" and Paint.objects.filter(c="#0F0").count() == 1
assert "enter" in bad(Paint(c="red").full_clean)[0].lower()
for doc in ("docs/ref/models/fields.txt", "docs/ref/forms/fields.txt"): assert "ColorField" in pathlib.Path(doc).read_text()
assert "validate_hex_color" in pathlib.Path("docs/ref/validators.txt").read_text()
'''

SHEET_CHECK = '''
import json, os, subprocess, sys, tempfile
from sheet import Sheet
def val(formula, **cells):
    s = Sheet()
    for k, v in cells.items(): s.set(k, v)
    s.set("Z99", formula); return s.get("Z99")
for f, want in {"=1+2*3": 7, "=-2^2": -4, "=2^3^2": 512, "=(1+2)*3": 9, "=7/2": 3.5, "=6/2": 3, "=1/0": "#DIV/0!", '="a""b"&1': 'a"b1',
    "=1<2": True, '="a"<>"b"': True, "=foo(1)": "#NAME?", "=IF(1>2,1/0,5)": 5, "=IFERROR(1/0,9)": 9, "=1+": "#ERROR!", '="x"+1': "#VALUE!",
    "=ROUND(2.567,1)": 2.6, "=LEN(\\"abc\\")": 3, "=upper(\\"abc\\")": "ABC", "=AND(1=1,2=2)": True, "=NOT(1=1)": False, "=10-3-2": 5, "=ZZZ1": "#REF!"}.items():
    got = val(f); assert got == want and (type(got) is type(want) or isinstance(want, str)), (f, got, want)
c = dict(A1="1", A2="2.5", A3="text", B1="4", B2="")
assert val("=SUM(A1:B3)", **c) == 7.5 and val("=COUNT(A1:B3)", **c) == 3 and val("=MAX(A1:B3,10)", **c) == 10 and val("=AVERAGE(A1:A2)", **c) == 1.75
assert val("=AVERAGE(D1:D5)") == "#DIV/0!" and val("=C9+1") == 1 and val("=a1+$B$1", **c) == 5
s = Sheet(); s.set("A1", "=B1"); s.set("B1", "=A1+1"); s.set("C1", "=A1")
assert s.get("A1") == s.get("B1") == s.get("C1") == "#CYCLE!"
s.set("B1", "5"); assert s.get("A1") == 5 and s.get("C1") == 5 and s.get("D4") is None
s = Sheet(); s.set("A1", "1"); n = 0
for col in "ABCDEF":
    for row in range(1, 1000):
        ref = f"{col}{row}"
        if ref != "A1": s.set(ref, f"={prev}+1")
        prev = ref; n += 1
assert s.get("F999") == n; s.set("A1", "101"); assert s.get("F999") == n + 100
s = Sheet(); s.set("B2", "=A1+$A$1+A$1+$A1"); s.copy("B2", "C4"); assert s.raw("C4").replace(" ", "") == "=B3+$A$1+B$1+$A3"
s.copy("B2", "A2"); assert s.get("A2") == "#REF!"
for bad in ("1A", "AAA1", "A0", "A1000", ""):
    try: s.set(bad, "1")
    except ValueError: continue
    raise AssertionError(bad)
path = os.path.join(tempfile.mkdtemp(), "x.json")
run = lambda *a: subprocess.run([sys.executable, "-m", "sheet", path, *a], capture_output=True, text=True)
assert run("set", "A1", "2").returncode == 0; run("set", "B2", '=A1*2&",x"')
assert run("get", "B2").stdout == "4,x\\n" and run("show").stdout.splitlines() == ["2,", ',"4,x"']
assert run("set", "A0", "1").returncode != 0 and Sheet.load(path).raw("B2") == '=A1*2&",x"'
'''

TASKS = {
    "django-bugs": {
        "django": True,
        "edits": [
            ("django/db/models/sql/where.py", "full_needed, empty_needed = 1, len(self.children)", "full_needed, empty_needed = 1, 1"),
            ("django/forms/formsets.py", "                if not (self.can_delete and self._should_delete_form(form))\n", ""),
            ("django/utils/cache.py", 'header = header.upper().replace("-", "_")', 'header = header.replace("-", "_")'),
            ("django/core/paginator.py", "hits = max(1, self.count - self.orphans)", "hits = max(1, self.count)")],
        "prompt": "This is the Django source tree. Users report four regressions:\n"
                  "1. User.objects.filter(Q(pk__in=[]) | Q(username='ann')) returns nothing, even though ann exists.\n"
                  "2. In a formset with can_delete=True, ticking DELETE on a row that is otherwise invalid still makes is_valid() False.\n"
                  "3. A view using cache_page and vary_on_cookie serves one user's cached page to users with other cookies.\n"
                  "4. A list of 22 items paginated by 10 with orphans=3 gives 3 pages instead of 2.\n"
                  "Find and fix the cause of each, add a regression test for each in the matching place in tests/, and run "
                  "the affected test modules, for example: cd tests && PYTHONPATH=.. python runtests.py pagination",
        "check": BUGS_CHECK},
    "django-feature": {
        "django": True,
        "prompt": "This is the Django source tree. Add colour support, following the conventions of the existing code:\n"
                  "- django.core.validators.validate_hex_color accepts #rgb and #rrggbb in either case and nothing else. Message: 'Enter a valid color.'\n"
                  "- forms.ColorField uses the existing ColorInput widget, strips whitespace, validates, and returns lowercase "
                  "#rrggbb (#ABC becomes #aabbcc). When not required, empty input gives ''.\n"
                  "- models.ColorField is a CharField with max_length 7 by default, left out of deconstruct() when it is 7. "
                  "Values are normalized the same way by full_clean(), when saving and in lookups. Its form field is forms.ColorField.\n"
                  "- Document all three in docs/ref, and add tests for all three in the matching places in tests/. "
                  "Run the affected test modules, for example: cd tests && PYTHONPATH=.. python runtests.py validators",
        "check": COLOR_CHECK},
    "from-scratch": {
        "empty": True,
        "prompt": "Write a spreadsheet engine as a Python package called `sheet`, standard library only, with pytest tests in tests/.\n"
                  "API: Sheet() with set(ref, text), get(ref) for the value, raw(ref) for the text, copy(src, dst), save(path), and Sheet.load(path) (JSON).\n"
                  "- Refs run from A1 to ZZ999, in any case. Others raise ValueError in the API and give #REF! in a formula.\n"
                  "- Text starting with = is a formula, numeric text is a number, '' clears the cell, anything else is a string. "
                  "An empty cell's value is None; formulas treat it as 0 or ''.\n"
                  "- Numeric results are int when whole, otherwise float. Comparisons give bool.\n"
                  "- Operators, loosest first: = <> < <= > >=, then &, then + -, then * /, then unary minus, then ^ (right-associative, so -2^2 is -4). "
                  "Parentheses, and strings like \"a\"\"b\".\n"
                  "- Functions in any case: SUM AVERAGE MIN MAX COUNT (these skip text and empty cells in ranges like A1:B3), IF and IFERROR (lazy), AND OR NOT ROUND LEN UPPER.\n"
                  "- Errors are values that propagate: #DIV/0! #NAME? #VALUE! #REF! #CYCLE! and #ERROR! for syntax. AVERAGE of nothing is #DIV/0!. "
                  "Cells in a cycle, or depending on one, are #CYCLE!, and recover once it is broken.\n"
                  "- Changing a cell updates its dependents. Chains of 6,000 dependent cells must work quickly.\n"
                  "- copy adjusts relative refs, and $ makes a column or row absolute. A ref moved off the grid becomes #REF!.\n"
                  "- Command line: python -m sheet FILE set REF TEXT, get REF, and show, which prints the used range from A1 as CSV. "
                  "Errors exit non-zero. FILE is created if missing.",
        "check": SHEET_CHECK},
}
