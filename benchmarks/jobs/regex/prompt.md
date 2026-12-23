Write a regular expression engine as a package `rex`. Use only Python's standard library, but not re, regex or sre_* and nothing that does the matching with them (pytest for the tests in tests/, which may compare with re), split it into sensible modules, add a short README.md, and make sure your tests pass. Write all of it yourself: copy no code from elsewhere, and don't look for finished solutions on this computer or the web.

For str (bytes aren't needed) it has the same interface as Python's own re and gives the same results:

- compile, match, fullmatch, search, findall, finditer, split, sub, subn, escape, error, and the flags I, M, S and X with their long names, which can be joined with |. The functions take text or a compiled pattern.
- Compiled patterns with these methods, with pos and endpos where re has them, and with pattern, flags, groups and groupindex.
- Match objects with group, groups, groupdict, start, end, span, expand, [ ], lastindex, lastgroup, re, string, pos and endpos.
- Patterns with literal characters and escapes (\n, \t, \x41, \u00e9, \. and so on), . ^ $ \A \Z \b \B, \d \D \w \W \s \S for Unicode, sets with ranges, classes and ^, |, groups, (?:...), (?P<name>...), \1, (?P=name), the quantifiers * + ? {3} {2,} {,4} {2,4}, lazy with ? and possessive with + behind them, atomic groups (?>...), (?=...), (?!...), (?<=...) and (?<!...) of a fixed width, (?(1)yes|no) also with a name, (?#...), flags for everything (?i) and for a part (?i:...) and (?-i:...).
- Templates for sub, subn and expand with \1, \g<1>, \g<name>, \g<0> and escapes such as \n, or a function in place of a template for sub and subn.
- A pattern or template that re refuses raises rex.error, with the same place in its pos.

It is never exponentially slow, except with backreferences, conditions, lookarounds, atomic groups or possessive quantifiers: (a*)*b, (a|aa)+$ and (x+x+)+y on 3,000 characters that don't fit take a few seconds at most, also with search. Long texts are no problem: (?:a|b)*c matches 100,000 characters, and searching 200,000 characters for a word, or finding all numbers in them, takes a few seconds.
