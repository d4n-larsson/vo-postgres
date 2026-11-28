"""The test programs of postgres.py are written with one import per item; this puts them in the module
form (`import postgres.client;`, then `client.NAME`). From volang's tests/migrate_058.py."""
import re

OLD_IMPORT = re.compile(r"^(?P<ind>[ \t]*)import (?P<mod>(?:[a-z_]\w*\.)*[a-z_]\w*)\.(?P<item>[A-Za-z_]\w*);[ \t]*$", re.M)


def is_old(mod, item):
    """The 0.3 form, as far as the text tells: an item of std.M, a capitalized item, or a path of 3+ parts."""
    parts = mod.split(".")
    if parts[0] == "std":
        return len(parts) >= 2
    return item[0].isupper() or len(parts) >= 2


def text_migrate(src, keep_old=(), old_file=None):
    """The 0.3 imports of a vo text in the module form, by text (for programs the resolver cannot reach:
    inside test scripts, or using a package that needs its manifest): each `import a.b.item;` becomes
    `import a.b;`, and each use of `item` outside strings, comments, field names (`item:`) and member
    accesses (`.item`) becomes `b.item`. Items named in keep_old stay as they are. Returns the new text and
    the module names it introduced."""
    mods, items = [], {}
    def head(m):
        old = is_old(m.group("mod"), m.group("item"))
        if not old and old_file:  # `import report.render;`: the 0.3 form when report.vo declares render
            old = old_file(m.group("mod"), m.group("item"))
        if not old or m.group("item") in keep_old:
            return m.group(0)
        mod = m.group("mod")
        items[m.group("item")] = mod.rsplit(".", 1)[-1]
        if mod in mods:
            return "\0drop\0"
        mods.append(mod)
        return f"{m.group('ind')}import {mod};"
    out = OLD_IMPORT.sub(head, src)
    out = re.sub(r"\0drop\0\n?", "", out)
    if not items:
        return src, []
    # strings, comments and `uses` clauses (effects such as serve(...) are not items) stay as written
    parts = re.split(r'("(?:[^"\\\n]|\\.)*"|`[^`]*`|#[^\n]*|\buses [^{;=]*)', out)
    for i in range(0, len(parts), 2):  # code between strings and comments
        parts[i] = re.sub(r"(?<![\w.])([A-Za-z_]\w*)\b(?!\s*:(?!:))",
                          lambda m: f"{items[m.group(1)]}.{m.group(1)}" if m.group(1) in items else m.group(1),
                          parts[i])
    out = "".join(parts)
    return out, sorted(set(items.values()))
