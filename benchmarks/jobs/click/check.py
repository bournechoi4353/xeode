"""The checks of the Click job."""
import json
import os
import sys
import tempfile
from pathlib import Path

from checking import ROOT, check, equal, finish, old_tests, own_tests

sys.path.insert(0, str(ROOT / "src"))
import click  # noqa: E402
from click.testing import CliRunner  # noqa: E402

assert str(ROOT) in click.__file__
os.chdir(tempfile.mkdtemp())
for name in ("APP_CONFIG", "APP_LEVEL"):
    os.environ.pop(name, None)


def app(**options):
    """A program with subcommands two levels deep and every kind of parameter."""
    def show(**values):
        ctx = click.get_current_context()
        click.echo(json.dumps({name: [value, getattr(ctx.get_parameter_source(name), "name", None)] for name, value in values.items()}))

    @click.group(invoke_without_command=True)
    @click.config_option("--config", "-c", **{"default": "app.toml", "envvar": "APP_CONFIG"} | options)
    @click.option("--level", type=int, default=1, envvar="APP_LEVEL")
    @click.option("--color/--no-color", default=False)
    def cli(**values):
        show(**values)

    @cli.group()
    @click.option("--url", required=True)
    def db(url):
        show(url=url)

    @db.command("migrate-all")
    @click.option("--steps", type=click.IntRange(1, 10), default=1)
    @click.option("--tag", "tags", multiple=True)
    @click.option("--size", nargs=2, type=float)
    @click.option("--pair", "pairs", type=(str, int), multiple=True)
    @click.option("-v", "--verbose", "verbosity", count=True)
    @click.option("--output-dir", "target", type=click.Path())
    @click.option("--name", prompt=True)
    @click.option("--fast", "mode", flag_value="fast", default=None)
    @click.option("--kind", type=click.Choice(["Big", "small"], case_sensitive=False))
    @click.option("--twice", callback=lambda ctx, param, value: value and value * 2)
    @click.argument("files", nargs=-1)
    def migrate(**values):
        show(**values)

    @cli.command()
    @click.argument("source")
    @click.option("--dry-run", is_flag=True)
    def copy(**values):
        show(**values)
    return cli


def go(*args, toml=None, text=None, env=None, file="app.toml", program=None, given=None, **options):
    """Run the program with a file, and give what each command got, or the error."""
    for old in Path.cwd().iterdir():
        old.unlink() if old.is_file() else old.rmdir()
    if toml is not None or text is not None:
        Path(file).write_bytes(text if isinstance(text, bytes) else (toml if text is None else text).encode())
    result = CliRunner().invoke(program or app(), args, env=env, input=given, **options)
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    return result


def values(*args, **kwargs):
    result = go(*args, **kwargs)
    equal((result.exit_code, result.output if result.exit_code else ""), (0, ""))
    return [json.loads(line) for line in result.output.splitlines()]


def usage(*parts, args=(), **kwargs):
    result = go(*args, **kwargs)
    equal(result.exit_code, 2)
    for part in parts:
        assert part in result.output, f"no {part!r} in {result.output[-300:]!r}"


def migrate(toml, *args, **kwargs):
    """What db migrate-all gets from a table of its own."""
    return values("db", "migrate-all", *args, toml=f"db.url = 'u'\n[db.migrate-all]\nname = 'n'\n{toml}", **kwargs)[-1]


def wrong(key, line, *says):
    usage("app.toml", f"db.migrate-all.{key}", *says, args=("db", "migrate-all"), toml=f"db.url = 'u'\n[db.migrate-all]\nname = 'n'\n{line}")


ALL = """tags = ["a", "b"]
size = [1, 2.5]
pairs = [["x", 1], ["y", 2]]
verbosity = 3
output-dir = "out"
fast = true
kind = "BIG"
twice = "ab"
files = ["f1", "f2"]
steps = "8"
"""


def everything():
    got = migrate(ALL)
    equal({name: value for name, (value, _) in got.items()}, {"steps": 8, "tags": ["a", "b"], "size": [1.0, 2.5], "pairs": [["x", 1], ["y", 2]], "verbosity": 3, "target": "out", "name": "n", "mode": "fast", "kind": "Big", "twice": "abab", "files": ["f1", "f2"]})
    equal({source for _, source in got.values()}, {"CONFIG"})


def order():
    file = "level = 5"
    equal(values(toml=file)[0]["level"], [5, "CONFIG"])
    equal(values("--level", "7", toml=file, env={"APP_LEVEL": "6"})[0]["level"], [7, "COMMANDLINE"])
    equal(values(toml=file, env={"APP_LEVEL": "6"})[0]["level"], [6, "ENVIRONMENT"])
    equal(values(toml=file, default_map={"level": 4, "color": True})[0], {"level": [5, "CONFIG"], "color": [True, "DEFAULT_MAP"]})
    equal(values(toml="")[0]["level"], [1, "DEFAULT"])
    source = click.ParameterSource
    assert source.COMMANDLINE < source.ENVIRONMENT < source.CONFIG < source.DEFAULT_MAP < source.DEFAULT


def which_file():
    equal(values()[0]["level"], [1, "DEFAULT"])
    equal(values("-c", "other.toml", text="level = 2", file="other.toml")[0]["level"][0], 2)
    equal(values("--config", "other.toml", text="level = 2", file="other.toml")[0]["level"][0], 2)
    equal(values(text="level = 3", file="env.toml", env={"APP_CONFIG": "env.toml"})[0]["level"][0], 3)
    equal(values("-c", "a.json", text='{"level": 4, "color": null, "db": {"url": "u", "migrate_all": {"name": "x", "steps": null}}}', file="a.json")[0], {"level": [4, "CONFIG"], "color": [False, "DEFAULT"]})
    equal(values("-c", "a.json", "db", "migrate-all", text='{"db": {"url": "u", "migrate_all": {"name": "x", "steps": null}}}', file="a.json")[-1]["steps"], [1, "DEFAULT"])
    equal(values("-c", "app.conf", text="level = 9", file="app.conf")[0]["level"][0], 9)


def without_names():
    @click.command()
    @click.config_option(help="Where the settings are.")
    @click.option("--size", type=int)
    def cli(size):
        click.echo(json.dumps(size))
    equal(values("--config", "x.toml", text="size = 3", file="x.toml", program=cli), [3])
    equal(values(toml="size = 3", program=cli), [None])
    assert "Where the settings are." in go("--help", program=cli).output


def exposed():
    @click.command()
    @click.config_option("--settings", expose_value=True)
    def cli(settings):
        click.echo(json.dumps(settings and str(settings)))
    equal(values("--settings", "x.toml", text="", file="x.toml", program=cli), ["x.toml"])
    equal(values(program=cli), [None])


def keys():
    for name in ("output-dir", "output_dir", "target"):
        equal(migrate(f"{name} = 'out'")["target"], ["out", "CONFIG"])
    for name in ("verbose", "verbosity"):
        equal(migrate(f"{name} = 2")["verbosity"], [2, "CONFIG"])
    equal(values("db", "migrate-all", toml="[db]\nurl = 'u'\n[db.migrate_all]\nname = 'n'\nsteps = 4")[-1]["steps"], [4, "CONFIG"])
    equal(values("copy", toml="[copy]\ndry_run = true\nsource = 's'")[-1], {"source": ["s", "CONFIG"], "dry_run": [True, "CONFIG"]})


def flags():
    equal(values(toml="color = true")[0]["color"], [True, "CONFIG"])
    equal(values("--no-color", toml="color = true")[0]["color"], [False, "COMMANDLINE"])
    equal(values("copy", "a", toml="[copy]\ndry-run = false")[-1]["dry_run"], [False, "CONFIG"])
    equal(migrate("fast = 'fast'")["mode"], ["fast", "CONFIG"])
    usage("app.toml", "no-color", toml="no-color = true")


def like_the_command_line():
    equal(migrate("tags = [1, 2]")["tags"][0], ["1", "2"])
    equal(migrate("twice = 12")["twice"][0], "1212")
    equal(migrate("steps = 4", "--steps", "5")["steps"], [5, "COMMANDLINE"])
    equal(migrate("tags = ['a']", "--tag", "b")["tags"], [["b"], "COMMANDLINE"])
    equal(migrate("files = ['a']", "b", "c")["files"], [["b", "c"], "COMMANDLINE"])
    equal(migrate("tags = []\nfiles = []")["tags"][0], [])


def required_and_prompts():
    equal(values("db", "migrate-all", toml="[db]\nurl = 'u'\nmigrate-all.name = 'n'")[1]["url"], ["u", "CONFIG"])
    usage("--url", args=("db", "migrate-all"), toml="level = 1")
    result = go("db", "--url", "u", "migrate-all", given="typed\n", toml="level = 1")
    assert result.exit_code == 0 and "typed" in result.output and "PROMPT" in result.output
    usage("SOURCE", args=("copy",), toml="[copy]\ndry-run = true")


def bad_files():
    usage("nope.toml", args=("-c", "nope.toml"))
    usage("nope.toml", env={"APP_CONFIG": "nope.toml"})
    usage("app.toml", toml="level = = 1")
    usage("app.toml", text=b"level = '\xff\xfe'")
    usage("a.json", args=("-c", "a.json"), text="{", file="a.json")
    usage("a.json", args=("-c", "a.json"), text="[1, 2]", file="a.json")

    @click.command()
    @click.config_option(default="folder")
    def cli():
        Path("folder").rmdir()
    runner = CliRunner()
    Path("folder").mkdir()
    result = runner.invoke(cli, [])
    equal(result.exit_code, 2)
    assert "folder" in result.output


def unknown():
    usage("app.toml", "levle", "level", toml="levle = 1")
    usage("app.toml", "db.migrate-all.stesp", "steps", args=("copy", "a"), toml="[db.migrate-all]\nstesp = 1")
    usage("app.toml", "db.migrate-al", toml="[db.migrate-al]\nsteps = 1")
    assert "migrate-all" in go(toml="[db.migrate-al]\nsteps = 1").output.replace("_", "-")
    usage("app.toml", "zzzzzz", toml="zzzzzz = 1")
    usage("app.toml", "copy.db", toml="[copy.db]\nurl = 'u'")
    usage("app.toml", "db", toml="db = 5")


def completion():
    from click.shell_completion import ShellComplete
    for text in ("level = = 1", "nobody = 1", "level = 'x'", "level = 3"):
        Path("app.toml").write_text(text)
        found = ShellComplete(app(), {}, "app", "_APP_COMPLETE").get_completions(["db"], "mig")
        equal([item.value for item in found], ["migrate-all"])
        found = ShellComplete(app(), {}, "app", "_APP_COMPLETE").get_completions(["-c", "missing.toml"], "co")
        equal([item.value for item in found], ["copy"])


def one_command():
    @click.command()
    @click.config_option(default="app.toml")
    @click.option("--when", type=click.DateTime(), required=True)
    @click.option("--mail", multiple=True, nargs=2)
    def cli(when, mail):
        click.echo(json.dumps([when.isoformat(), mail]))
    equal(values(program=cli, toml="when = '2026-12-24'\nmail = [['a', 'b'], ['c', 'd']]"), [["2026-12-24T00:00:00", [["a", "b"], ["c", "d"]]]])
    usage("app.toml", "when", "does not match", program=cli, toml="when = 'soon'")
    usage("app.toml", "mail", program=cli, toml="when = '2026-12-24'\nmail = ['a', 'b']")


for test in (everything, order, which_file, without_names, exposed, keys, flags, like_the_command_line, required_and_prompts, unknown, completion, one_command):
    check(test.__name__.replace("_", " "), test)
check("bad files", bad_files)
for name, case in {
    "not a number": ("steps", "steps = 'x'", "'x' is not a valid integer"), "out of range": ("steps", "steps = 99", "99 is not in the range"), "a fraction for an INT": ("steps", "steps = 2.5", "not a valid integer"),
    "not a choice": ("kind", "kind = 'huge'", "'huge' is not one of"), "one in a list": ("size", "size = [1, 'x']", "'x' is not a valid float"), "too few": ("size", "size = [1]"), "one in a list of lists": ("pairs", "pairs = [['a', 'b']]", "'b' is not a valid integer"),
    "a list for one value": ("steps", "steps = [1]"), "a list for a text": ("twice", "twice = ['a']"), "a table for one value": ("twice", "twice = {a = 1}"), "one value for a list": ("tags", "tags = 'a'"), "a number for a list": ("tags", "tags = 5"),
    "one value for nargs": ("size", "size = 5"), "one value for arguments": ("files", "files = 'a'"), "lists in a list": ("tags", "tags = [['a']]"), "a list for a flag": ("fast", "fast = [true]"),
}.items():
    check(f"wrong: {name}", lambda: wrong(*case))
check("wrong: a flag", lambda: usage("app.toml", "color", toml="color = 'maybe'"))
os.chdir(ROOT)
check("the tests that were there", lambda: old_tests("cf19179e8e2fd54c601378cec9e0d21bb12b6fb1"), 300)
check("all tests", own_tests, 300)
finish()
