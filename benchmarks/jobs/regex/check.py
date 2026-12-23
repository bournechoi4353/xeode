"""The checks of the regex job. The expected results come from Python's own re, at the time of the check."""
import re
import sys

from checking import ROOT, check, equal, finish, own_tests, uses

sys.path.insert(0, str(ROOT))
sys.setrecursionlimit(1000)  # as every Python program has it
rex = None
WORDS = "The quick brown fox, 42 foxes and 7,300.50 geese; Émile's naïve café costs €12.\n\tNext line: a_b c-d  end\n"
CASES = [  # a pattern, texts, flags
    (r"fox", [WORDS, "", "fox", "FOX"]), (r"", ["", "abc"]), (r"a|ab|abc", ["abc", "xab"]), (r"(a|ab)(c|bcd)(d*)", ["abcd", "acdd"]),
    (r".", ["a\nb", "\n"]), (r"a.c", ["abc a\nc a.c"]), (r"^\w+", [WORDS]), (r"\w+$", [WORDS, "one two", "one two\n", "one two\n\n"]),
    (r"\Aab|cd\Z", ["ab cd", "ab cd\n", "cdab"]), (r"\bfox\b", [WORDS, "foxes fox."]), (r"\Bo\B", [WORDS]), (r"\b", ["", "a b", "é-ü"]), (r"\B", ["", "ab c"]),
    (r"\d+", [WORDS, "٣٤ 5x6"]), (r"\D+", ["12ab34"]), (r"[\w]+", ["naïve_1 ß-π 漢字"]), (r"\W+", [WORDS]), (r"\s+", [WORDS, "a\u00a0b\u2003c\x1cd"]), (r"\S+", [WORDS]),
    (r"[a-f0-9]+", ["xyz12abcg"]), (r"[^a-z\s]+", [WORDS]), (r"[]a]+", ["x]a]b"]), (r"[^]a]+", ["x]a]bcd"]), (r"[a\-z]+", ["a-z b-y"]), (r"[a-]+", ["a--b"]),
    (r"[\d.,]+", [WORDS]), (r"[\]\\^]+", ["a]\\^b"]), (r"[\n\t]", [WORDS]), (r"[^\W\d_]+", ["abc_12 é9"]), (r"[+*?.$|(){}]+", ["a+*?.$|(){}b"]),
    (r"\x41\u00e9\n\t\.", ["xAé\n\t.y"]), (r"\101\0", ["A\0"]), (r"[\x41-\x43]+", ["ZABCD"]),
    (r"a*", ["baac", ""]), (r"a+", ["baac aaa"]), (r"ab?c", ["ac abc abbc"]), (r"a{3}", ["aaaaaaa"]), (r"a{2,}", ["a aa aaa"]), (r"a{,2}b", ["aaab b"]), (r"a{2,3}", ["aaaaaaa"]),
    (r"x{,}y", ["xxy"]), (r"a{2", ["a{2 aa"]), (r"a{x}", ["a{x}"]), (r"{", ["a{"]), (r"a{0}b", ["ab"]), (r"(ab){2}", ["ababab"]), (r"(?:ab|c){2,3}", ["abcabab"]),
    (r"a*?b", ["aaab"]), (r"a+?", ["aaa"]), (r"<.+?>", ["<a><bc>"]), (r"<.+>", ["<a><bc>"]), (r"a??b", ["ab"]), (r"a{2,3}?", ["aaaaa"]), (r"(a+?)(a*)$", ["aaaa"]), (r'"(?:[^"\\]|\\.)*"', [r'say "a \"b\" c" and "d"']),
    (r"a++b", ["aaab"]), (r"a++ab", ["aaab"]), (r"a*+a", ["aaa"]), (r"a?+a", ["a", "aa"]), (r"a{1,2}+a", ["aa", "aaa"]), (r"(?:ab|a)++b", ["ababb"]), (r"(?>a+)b", ["aaab"]), (r"(?>a|ab)c", ["abc ac"]), (r"((?>a+)|b)*c", ["aabac"]),
    (r"(a)(b)?(c)", ["ac abc"]), (r"(a)|(b)|(c)", ["abc"]), (r"(?:(a)|b)*", ["ab", "ba"]), (r"((a)|(b))*", ["ab"]), (r"(a*)*", ["aab", "b"]), (r"(a*)+", ["aab", "b"]), (r"(?:a?)*?b", ["aab"]), (r"(a|b*)*c", ["abbc"]), (r"(\w+)\s(\w+)", [WORDS]),
    (r"((((((((((a))))))))))\10", ["aa"]), (r"(?P<year>\d{4})-(?P<month>\d\d)", ["on 2026-12 and 2027-01"]), (r"(?P<q>['\"]).*?(?P=q)", ["say 'it' or \"that's\""]), (r"(\w)\1", ["balloon ABBA"]), (r"(a)?b\1", ["aba b bb"]), (r"(\w+) \1", ["the the cat cat"]),
    (r"(?=.*\d)\w+", ["abc abc1"]), (r"foo(?=bar)", ["foobar foobaz"]), (r"foo(?!bar)", ["foobar foobaz"]), (r"(?=(\w+))\w", ["abc"]), (r"(?!(a))b", ["b"]), (r"(?<=€)\d+", [WORDS]), (r"(?<!\w)c\w+", [WORDS]), (r"(?<=ab|cd)e", ["abe cde xe"]), (r"(?<=(a))b", ["ab"]), (r"(?<=^a)b", ["ab ab"]), (r"(?<!^)\b\w", ["one two"]),
    (r"(<)?a(?(1)>|b)", ["<a> ab a> <ab"]), (r"(?P<o>\()?x(?(o)\))", ["(x) x (x"]), (r"(a)?(?(1)b|c)", ["ab c ac"]),
    (r"(?i)FoX", [WORDS]), (r"straße|ÉMILE", [WORDS + "STRASSE STRAßE"], "I"), (r"[a-z]+", ["ABC def É"], "I"), (r"[^a-z]+", ["ABC 12"], "I"), (r"(k)\1", ["kK KK"], "I"), (r"(?i:a)b", ["Ab AB ab"]), (r"(?-i:a)b", ["Ab AB aB"], "I"), (r"(?i:a(?-i:b)c)", ["ABC AbC"]), (r"[é-ü]+", ["ÉÜ éü"], "I"),
    (r"^\w+|\w+$", ["one two\nthree four\n"], "M"), (r"^", ["a\nb\n"], "M"), (r"$", ["a\nb\n", "a\nb"], "M"), (r"$", ["a\nb\n", "", "\n"]), (r"a.c", ["a\nc"], "S"), (r"(?s:.)b.", ["\nb\n \nbc"]), (r"(?ms)^b.*?$", ["a\nb\nc"]),
    (r""" (\d+)  # the whole part
          (?: \. (\d+) )? [ #]  # spaces in a set count
          \ x """, ["12.50# x", "7  x", "12.5x"], "X"), (r"a (?#a remark)b", ["a b"]), (r"(?x) a b # c", ["ab a b"]), (r"a(?#x)+", ["aaa"]),
    (r"(?:(\w+)=(\d+);?)+", ["a=1;b=2;c"]), (r"^(?:(\d+)|(\w+))(?:,|$)", ["12,ab", "ab,12"]), (r"(\d+)(?:px|em)(?!\w)", ["12px 3em 4pxx 5"]), (r"([a-z]+)([0-9]*)", ["ab12 cd"]), (r"(?:x|(y))+(?:z|\1)", ["xyy xyz"]), (r"(|a)+", ["aaa"]), (r"(?:|a)+", ["aaa"]), (r"(a|b)*?c", ["abc"]), (r"((a{1,2}){2,3})b", ["aaaab aab"]),
]
SUBS = [(r"(\w+) (\w+)", r"\2 \1", "hello big world wide", 0), (r"(?P<a>\d)", r"<\g<a>\g<1>\g<0>>\n\\", "a1b2", 0), (r"x*", "-", "abxd", 0), (r"\d", "", "a1b2c3", 2), (r"(a)|b", r"[\1]", "ab", 0), (r"(?=b)", "|", "abab", 0), (r"\b", "'", "it is", 0), (r".", r"\g<0>\g<0>", "é漢", 1), (r"^", "> ", "a\nb", 0)]
SPLITS = [(r",\s*", "a, b,c,", 0), (r"(,)\s*", "a, b,c", 1), (r"x*", "axbc", 0), (r"(a)|b", "1a2b3", 0), (r"\b", "it is", 0), (r"\W+", "Words, words, words.", 0), (r"\d", "", 0)]
WRONG = ["a(b", "a)b", "[ab", "a**", "*a", "+", "a|*", "(?P<1a>x)", "(?P<a>x)(?P<a>y)", "(?P=b)", r"\2(a)", "a\\", r"\q", "[z-a]", "(?<=a+)b", "a{3,2}", "(?", "(?P<a", "(?z)", "a(?i)b", "(?(2)a|b)", "(?(1)a|b|c)(x)", r"[\q]", r"\x4", "(?>a", "a+++", "(?#a", r"(?P<a>.)\g<a>", "^*", "(?:a", "(?-i)a", "(?P>a)"]
TEMPLATES = [r"\2", r"\g<b>", r"\g<1", r"\q", "\\", r"\g<>"]


def match(m):
    return m and (m.span(), m.group(), m.groups(), m.groupdict(), m.lastindex, m.lastgroup, [m.span(n) for n in range(len(m.groups()) + 1)])


def results(lib, pattern, text, flags):
    p = lib.compile(pattern, flags)
    return {"search": match(p.search(text)), "match": match(p.match(text)), "fullmatch": match(p.fullmatch(text)), "finditer": [match(m) for m in p.finditer(text)],
            "findall": p.findall(text), "split": p.split(text), "sub": p.subn("<\\g<0>>", text), "about": (p.groups, dict(p.groupindex), p.pattern),
            "pos": (match(p.search(text, 2)), match(p.match(text, 1, 5)), match(p.fullmatch(text, 0, 3)), p.findall(text, 1, 6))}


def same(pattern, texts, flags=""):
    for text in texts:
        wanted, got = (results(lib, pattern, text, getattr(lib, flags) if flags else 0) for lib in (re, rex))
        for what in wanted:
            assert got[what] == wanted[what], f"{what} in {text[:30]!r}: got {got[what]!r}, wanted {wanted[what]!r}"


def refused(lib, call):
    try:
        call(lib)
    except lib.error as e:
        return e.pos
    except IndexError as e:
        return str(e)
    return "accepted"


def refused_template(template):
    call = lambda lib: lib.sub("(a)", template, "a")
    try:
        call(re)
    except IndexError:  # for a name that no group has. The job's text says rex.error, so both are right: see "The check we corrected" in benchmark.md
        try:
            call(rex)
        except (rex.error, IndexError):
            return
        raise AssertionError("accepted")
    except re.error:
        pass
    equal(refused(rex, call), refused(re, call))


def functions():
    wanted, got = ([lib.search("b+", "abbc").span(), lib.match("b", "ab"), lib.fullmatch("a.", "ab").group(), lib.findall("(a)(b)", "abab"), [m.start() for m in lib.finditer("a", "aba")],
                    lib.split("-", "a-b-c", maxsplit=1), lib.sub("a", "b", "aaa", count=2), lib.subn("a", "b", "aaa"), lib.search("A", "xa", lib.IGNORECASE).span(), lib.sub("^a", "b", "a\na", flags=lib.M),
                    lib.search(lib.compile("b"), "ab").start(), lib.findall("^a.b", "A\nb", lib.I | lib.DOTALL | lib.MULTILINE), lib.compile("a b", lib.VERBOSE).sub(lambda m: m.group() * 2, "ab")] for lib in (re, rex))
    equal(got, wanted)


def objects():
    def look(lib):
        p = lib.compile(r"(?P<first>\w)(\w)?(x)?", lib.I)
        m = p.search("--ab--", 1, 5)
        return [m[0], m["first"], m[2], m[3], m.group(1, 2), m.group("first", 0), m.groups("no"), m.groupdict(), m.start("first"), m.end(2), m.span(3), m.expand(r"\2\g<first>\t"), m.string, m.pos, m.endpos,
                m.lastindex, m.lastgroup, m.re is p, bool(p.flags & lib.I), bool(p.flags & lib.M), p.groups, dict(p.groupindex), bool(m), refused(lib, lambda lib: m.group(4)), refused(lib, lambda lib: m["nope"])]
    equal(look(rex), look(re))


def limits():
    """pos and endpos count once here, and not again with every pattern."""
    def look(lib):
        p = lib.compile("a*b?")
        return [[(m.pos, m.endpos) for m in found] for found in (p.finditer("abaab"), p.finditer("abaab", 1, 4), [p.search("ab"), p.match("ab", 1), p.fullmatch("ab", 0, 1), p.search("ab", 0, 99)])]
    equal(look(rex), look(re))


def escape():
    for text in ("a.b*c[d]", "naïve café-€ #~ \n\t", "", "1_2 $^|\\"):
        equal(rex.escape(text), re.escape(text))
        assert rex.fullmatch(rex.escape(text), text)


def nothing(pattern, text):
    for call in (rex.match, rex.search, rex.fullmatch):
        equal(call(pattern, text), None)


def long_match():
    text = "ab" * 50000 + "c"
    equal(rex.fullmatch(r"(?:a|b)*c", text).span(), (0, 100001))
    equal(rex.match(r"(a|b)*?c", text).span(1), (99999, 100000))
    equal(rex.match(r".*", text).end(), 100001)


def long_search():
    text = "lorem ipsum 123 dolor " * 9091 + "needle"
    equal(rex.search(r"needle", text).start(), 9091 * 22)
    equal(rex.search(r"\bneed\w+", text).start(), 9091 * 22)


def long_findall():
    text = "lorem ipsum 123 dolor " * 9091
    equal(rex.findall(r"\d+", text), ["123"] * 9091)


def start():
    global rex
    import rex as package
    rex = package
    assert str(ROOT) in rex.__file__


check("the package can be imported", start)
for pattern, texts, *flags in CASES:
    check(f"{pattern!r} {' '.join(flags)}".strip(), lambda: same(pattern, texts, *flags), 30)
for pattern, template, text, n in SUBS:
    check(f"sub {pattern!r} by {template!r}", lambda: equal(rex.subn(pattern, template, text, count=n), re.subn(pattern, template, text, count=n)))
for pattern, text, n in SPLITS:
    check(f"split {text!r} by {pattern!r}", lambda: equal(rex.split(pattern, text, maxsplit=n), re.split(pattern, text, maxsplit=n)))
for pattern in WRONG:
    check(f"refuses {pattern!r}", lambda: equal(refused(rex, lambda lib: lib.compile(pattern)), refused(re, lambda lib: lib.compile(pattern))))
for template in TEMPLATES:
    check(f"refuses the template {template!r}", lambda: refused_template(template))
for test in (functions, objects, limits, escape):
    check(test.__name__, test)
for pattern, text in ((r"(a*)*b", "a" * 3000), (r"(a|aa)+$", "a" * 3000 + "b"), (r"(x+x+)+y", "x" * 3000)):
    check(f"not exponential: {pattern}", lambda: nothing(pattern, text), 45)
for test in (long_match, long_search, long_findall):
    check(test.__name__.replace("_", " "), test, 45)
check("standard library only", lambda: not uses("rex", "re", "regex", "sre_compile", "sre_parse", "sre_constants", "_sre", "fnmatch", "glob"))
check("its own tests pass", own_tests, 300)
finish()
