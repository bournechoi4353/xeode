"""Two big programs for compare.py --suites. Their checks are public test suites: the examples in the CommonMark specification,
and the official tests of JSON Schema draft 2020-12. Both are downloaded once, at a fixed version. The agents never get them."""
import os
import subprocess
import urllib.request
from pathlib import Path

from newcode import COMMON, HARNESS

FOLDER = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "xeode-benchmarks" / "suites"
COMMONMARK = "https://spec.commonmark.org/0.31.2/spec.json"
JSON_SCHEMA, COMMIT = "https://github.com/json-schema-org/JSON-Schema-Test-Suite", "5010d028b8ad1ae1cce4ee85e495730cd38f374a"
SELF = " Write all of the code yourself: copy none from elsewhere, and don't look for finished solutions on this computer or the web."


def fetch() -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    if not (spec := FOLDER / "commonmark.json").exists():
        with urllib.request.urlopen(COMMONMARK, timeout=60) as answer:
            spec.write_bytes(answer.read())
    if not (FOLDER / "json-schema" / "validation").exists():
        (FOLDER / "json-schema").mkdir(exist_ok=True)
        for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", JSON_SCHEMA, COMMIT], ["checkout", "-q", "FETCH_HEAD"]):
            subprocess.run(["git", *args], cwd=FOLDER / "json-schema", check=True)


# Every case has five seconds, and one that fails or hangs doesn't stop the others.
ASK = HARNESS + f"""
import collections, pathlib
FOLDER = pathlib.Path({str(FOLDER)!r})
""" + r'''
def ask(call, cases):
    job = f"import json, sys, signal, {call.split('.')[0]}\nfor case in json.load(sys.stdin):\n    signal.alarm(5)\n    try: print(json.dumps({call}(*case)))\n    except Exception as e: print(json.dumps(repr(e)[:80]))"
    out = subprocess.run([sys.executable, "-c", job], input=json.dumps(cases), capture_output=True, text=True, env=os.environ | {"PYTHONPATH": ROOT}).stdout.splitlines()
    return [json.loads(line) for line in out] + [None] * (len(cases) - len(out))
def tell(sections, right):
    bad = collections.Counter(s for s, good in zip(sections, right) if not good)
    print(json.dumps({"checks": len(right), "ok": len(right) - sum(bad.values()), "failed": [f"{s}: {n}" for s, n in bad.items()]}))
    sys.exit(bool(bad))
'''

MARKDOWN = ASK + r'''
spec = json.loads((FOLDER / "commonmark.json").read_text())
got = ask("mark.html", [[e["markdown"]] for e in spec])
tell([e["section"] for e in spec], [g == e["html"] for e, g in zip(spec, got)])
'''

# Left out: formats and content keywords, which the job doesn't ask for, old drafts, and tests that need documents from json-schema.org.
SCHEMAS = ASK + r'''
DRAFTS = ["3", "4", "6", "7", "2019", "2020", "9999"]
def applies(text):
    now = DRAFTS.index("2020")
    for c in (text or "3").split(","):
        op = "<=" if c.startswith("<=") else "=" if c.startswith("=") else ">="; at = DRAFTS.index(c.strip("<=> ").replace("next", "2020"))
        if not {"<=": now <= at, "=": now == at, ">=": now >= at}[op]: return False
    return True
cases = []
for f in sorted((FOLDER / "json-schema/validation/tests").glob("*.json")):
    if f.stem.startswith("format") or f.stem.endswith("legacy") or f.stem in ("vocabulary", "content", "default", "refRemote-unknownKeyword"): continue
    d = json.loads(f.read_text())
    for g in d["tests"]:
        if g.get("compatibility") in ("=3,7", "<=3,7", "4,<=6,9999") or not applies(g.get("compatibility")) or "json-schema.org" in json.dumps([g["schema"], g.get("externalSchemas")]): continue
        for t in g["tests"]: cases.append((f.stem, t["valid"], [g["schema"], t["data"], g.get("externalSchemas") or {}]))
got = ask("jsonrules.valid", [c[2] for c in cases])
tell([c[0] for c in cases], [g is c[1] for c, g in zip(cases, got)])
'''

TASKS = {
    "commonmark": {
        "empty": True,
        "prompt": COMMON +
                  "Write a converter from Markdown to HTML as a package `mark`: mark.html(text) gives the HTML of a text, and python -m mark reads the text from stdin. "
                  "It does everything that the CommonMark specification 0.31.2 says (blocks, lists, block quotes, HTML blocks, link reference definitions, emphasis, links, images, entities, autolinks and all the rest), "
                  "with exactly the output that the specification's examples show. It never raises an error, and nested or odd input doesn't make it slow." + SELF,
        "check": MARKDOWN},
    "jsonschema": {
        "empty": True,
        "prompt": COMMON +
                  "Write a JSON Schema validator as a package `jsonrules`. jsonrules.valid(schema, value, schemas={}) tells whether a value fits a schema, jsonrules.errors(schema, value, schemas={}) lists what doesn't fit as (path in the value, message), "
                  "and python -m jsonrules SCHEMA.json VALUE.json prints these and exits with 0 or 1. It does everything that draft 2020-12 says in its core, applicator, unevaluated and validation vocabularies, "
                  "including $id, $anchor, $ref, $dynamicRef and $dynamicAnchor. format and content keywords don't reject anything. `schemas` holds other documents by their URI, for references to them." + SELF,
        "check": SCHEMAS},
}
