"""Machine paths, and in blind mode the recorded identifiers, in text that the viewer shows."""

import re

# A quoted path ends at its quote. A folder in a path with backslashes can have spaces in its name.
_PATH = re.compile(r"""
    (?<=')(?:[A-Za-z]:[\\/]|\\\\|/)[^'\n]+(?=')
  | (?<=")(?:[A-Za-z]:[\\/]|\\\\|/)[^"\n]+(?=")
  | (?<![\w<])(?:[A-Za-z]:|\\)\\+(?:[^\\/:*?"'<>|,;\n]+\\+)*[^\s\\,;'"<>|]*(?<![:.)])
  | (?<![\w<])[A-Za-z]:/[^\s,;'"<>|]*(?<![:.)])
  | (?<![\w<>:/.])/(?:[^\s/,;'"<>|]+/)+[^\s,;'"<>|]*(?<![:.)])
""", re.VERBOSE)
_ROLES = ("subject", "session", "region")
_WORD = re.compile(r"[^\W_]+")
# "session_id: 2", "ROI 3", "sub-1" or the folder "subjects/1", just before an identifier.
_LABEL = re.compile(r"(?<![^\W_])(?:(sub(?:ject)?)|(ses(?:sion)?)|(?:roi|region|lesion))s?(?:[ _]id)?"
                    r"(?:[ \t]*[:=#/\\-][ \t]*|[ \t]+)[\"']?\Z", re.IGNORECASE)
# Between the three identifiers of one region: a path, a unit key, or the cells of a table row.
_JOINT = re.compile(r"__|[ \t]*[/\\|][ \t]*")


def path_scrubber(roots=()):
    """Return a function that hides the machine paths in free text.

    ``roots`` pairs known folders with their placeholders, so that the rest of a path below them stays readable.
    A folder without a placeholder is hidden together with that rest.
    """
    forms = {}
    for root, placeholder in roots:
        # A relative folder such as "data" would match ordinary words, and "/" every slash.
        if root.root and root != root.parent:
            for text in (str(root), str(root).replace("\\", "/")):
                forms[text] = placeholder or "X:\\"  # A drive, so the general rule hides what follows.
    known = re.compile("(?:" + "|".join(map(re.escape, sorted(forms, key=len, reverse=True))) + r")(?![\w-])")

    def scrub(text):
        text = str(text)
        return _PATH.sub("<path>", known.sub(lambda match: forms[match[0]], text) if forms else text)

    return scrub


def identifier_scrubber(keys, aliases):
    """Return ``scrub(text, rid=None)``, which replaces recorded identifiers in free text by their aliases.

    ``keys`` and ``aliases`` give the subject, session and region of every rid. An identifier counts only as a
    whole word: letters and digits belong to a word, separators such as underscores do not. That finds it in a
    file name, and leaves T1 and 0.15 alone when a subject is called 1. A name that several regions share
    becomes a placeholder, unless ``rid`` says which region the text is about.
    """
    named = ({}, {}, {})
    regions = {}
    for rid, key in keys.items():
        regions[key] = aliases[rid]
        for role, known, name, alias in zip(_ROLES, named, key, aliases[rid]):
            known[name] = alias if known.get(name, alias) == alias else f"<{role}>"
    names = {name for known in named for name in known}
    # The lengths of the names that start with a word, and where in them the word starts.
    shapes = {}
    for name in names:
        if word := _WORD.search(name):
            shapes.setdefault(word[0], set()).add((len(name), word.start()))

    def find(text):
        """The identifiers in the text, the longest at each place."""
        end = 0
        for word in _WORD.finditer(text):
            for length, offset in sorted(shapes.get(word[0], ()), reverse=True):
                start = word.start() - offset
                name = text[start:start + length]
                if (start >= end and name in names and not _WORD.match(text, start + length)
                        and not (name.isdecimal() and _in_decimal(text, start, start + length))):
                    end = start + length
                    yield start, end, name
                    break

    def scrub(text, rid=None):
        text = str(text)
        found = list(find(text))
        in_key = {}
        for parts in zip(found, found[1:], found[2:]):
            region = regions.get(tuple(name for _, _, name in parts))
            if region and all(_JOINT.fullmatch(text, a[1], b[0]) for a, b in zip(parts, parts[1:])):
                in_key.update(zip((start for start, _, _ in parts), region))
        own = dict(zip(keys[rid], aliases[rid])) if rid is not None else {}
        pieces, position = [], 0
        for start, end, name in found:
            alias = in_key.get(start)
            if alias is None and (label := _LABEL.search(text, max(0, start - 40), start)):
                role = 0 if label[1] else 1 if label[2] else 2
                alias = aliases[rid][role] if rid is not None and keys[rid][role] == name else named[role].get(name)
            if alias is None:
                # A plain number may just as well be a measurement. Between slashes it is a folder.
                folder = text[start - 1:start] in ("/", "\\") and text[end:end + 1] in ("/", "\\")
                if name.isdecimal() and str(int(name)) == name and not folder:
                    continue
                alias = own.get(name) or next(known[name] for known in named if name in known)
            pieces += (text[position:start], alias)
            position = end
        return "".join((*pieces, text[position:]))

    return scrub


def _in_decimal(text, start, end):
    """Whether the digits from start to end are part of a number such as 0.15."""
    return ((text[start - 1:start] == "." and text[start - 2:start - 1].isdecimal())
            or (text[end:end + 1] == "." and text[end + 1:end + 2].isdecimal()))
