"""Machine paths, and in blind mode the recorded identifiers, in text that the viewer shows.

Such text has no fixed form. These rules hide a little too much rather than too little.
"""

import re

_FILE_TYPE = (r"\.(?:nii|gz|nrrd|nhdr|mha|mhd|mgh|mgz|hdr|img|dcm|bval|bvec|csv|tsv|json|txt|md|log|html|png|jpe?g|tiff?"
              r"|pdf|py|ya?ml|npy|npz|mat|xlsx?)(?!\w)")

_PATH = re.compile(r"""
    (?<=')(?:[A-Za-z]:[\\/]|\\\\|/|file:/)(?:[^'\n]|(?<=\w)'(?=\w))+(?=')
  | (?<=")(?:[A-Za-z]:[\\/]|\\\\|/|file:/)[^"\n]+(?=")
  | (?<=`)(?:[A-Za-z]:[\\/]|\\\\|/(?=[^\s/`]+/)|file:/)[^`\n]+(?=`)
  | (?P<bare>
      # C:\a, C:/a, \\server\a, \\?\C:\a and file:///a. A folder before a backslash can have spaces in its name.
      (?<![\w<])(?:(?<!\\)\\\\+(?:\?\\+)?(?:[A-Za-z]:[\\/]|(?=[\w.]))|[A-Za-z]:[\\/]|file:/)(?:[^\\/:*?"<>|,;\n]*\\)*
      # /a/b, //server/a and path:/a/b, but not the rest of a web address, of ../a/b or of <known folder>/a/b.
    | (?:(?<![\w<>:/.])|(?<=:)(?!//)|(?<=[-=]>)|(?<=\w\.))//?(?=[^\s/'"<>|,;]+/)
    )(?:[^\s'"<>|,;]|(?<=\w)'(?=\w))*
""", re.VERBOSE | re.IGNORECASE)
# The next word, unless it starts another path or a web address.
_NEXT_WORD = re.compile(r"""[ ]+(?![`(\[{*]*(?:[\\/]|\w+:[\\/]))((?:[^\s'"<>|,;()]|\([^\s()]*\)|(?<=\w)'(?=\w))+)""")
# In blind mode a comma, an apostrophe or a bracket does not end a name.
_NEXT_NAME = re.compile(r"""[,;']?[ ]+\(?(?![`(\[{*]*(?:[\\/]|\w+:[\\/]))((?:[^\s'"<>|,;]|(?<=\w)'(?=\w))+)""")
_FILE_END = re.compile(_FILE_TYPE + r"\W*\Z", re.IGNORECASE)
_SENTENCE_END = re.compile(r"\w{3}\.\Z")

_ROLES = ("subject", "session", "region")
# The numbers and words that make up "ABC12T1" or "tumorMask": a capital after a small letter starts a new word.
_PART = re.compile(r"\d+|[A-Z]+[^\W\d_A-Z]*|[^\W\d_A-Z]+")
_CONTINUED = re.compile(r"(?<=\d)\d|(?<=[^\W\d_])[^\W\d_A-Z]|(?<=[A-Z])[A-Z]")
# "session_id: 2", "ROI 3", "sub-1", "patient17", a JSON key or the folder "subjects/1", just before an identifier.
_LABEL = re.compile(r"""
    (?<![^\W_])(?:(?P<subject>subj?|subject|patient)|(?P<session>ses|session)|roi|region|lesion)
    (?:s?[ \t]*[\\/][ \t]*|(?:[ _]?id)?["']?(?:[ \t]*[:=\#_-][ \t]*|[ \t]+)?["']?)\Z
""", re.IGNORECASE | re.VERBOSE)
_LABEL_WORD = re.compile(r"(?:subj?|subject|patient|ses|session|roi|region|lesion)s?\W*\Z", re.IGNORECASE)
# After a labelled number: nothing, or a modality such as T1 or FLAIR, but not mm or D.
_MODALITY = re.compile(r"(?![^\W_])|[A-Z]+\d|[A-Z]{2}")
_FILE_REST = re.compile(r"""[^\s'"<>|,;:()]{0,200}?""" + _FILE_TYPE, re.IGNORECASE)
# 0.017 and 12345.5, but not 017.5, 100234.20210304 or the start of 1.5.nii.
_DECIMAL = re.compile(r"(?<![^\W_])(?<!\.)(?!\d{5,}\.\d{5})(?:0|[1-9]\d*)\.\d+(?!\d|\.\w)")
_INTEGER_PART = re.compile(r"\d+\.\Z")
_MANTISSA = re.compile(r"(?<![\w.])\d+(?:\.\d+)?[eE][-+]?\Z")
_EXPONENT = re.compile(r"\d{1,2}|[1-9]\d\d")
# Between the three identifiers of one region: a path, a unit key, a file name, or the cells of a table row.
_JOINT = re.compile(r"[_-]{1,2}|[ \t]*[/\\|][ \t]*")
# Table columns with measurements, such as n_lesions, mask_voxels, image_size and measured_value.
_MEASURING = re.compile(r"""
    (?!.*[\W_](?:id|key|name|code)$)(?:diagnostics_|n(?:um)?[\W_]|(?:.*[\W_])?(?:voxels?|values?|threshold|counts?|sizes?
    |shape|spacing|width|volume|centroid|box|score|mm\d?|ml)(?:[\W_]|$))
""", re.IGNORECASE | re.VERBOSE)
# Table columns with identifiers, such as patient, SUBJID, Subject No, baseline_session, scan_id and ScanID.
_NAMING = re.compile(r"""
    (?:(?:^|[\W_])(?:subj?|ses|case|roi|scan|mrn|pid)|patient|participant|subject|session|visit|region|lesion)
    (?:[\W_]*(?:id|no|nr|number|name|code|key|label))?$
  | (?:^|(?<!zone)[\W_])(?:id|key|name|code)$
  | (?-i:[a-z]I[dD]$)
""", re.IGNORECASE | re.VERBOSE)
_WHOLE_NUMBER = re.compile(r"(\d{1,99})(?:\.0*)?")


def path_scrubber(roots=(), blind=False):
    """Return a function that hides the machine paths in free text.

    ``roots`` pairs known folders with their placeholders, so that the rest of a path below them stays readable.
    A folder without a placeholder is hidden together with that rest.

    A path without quotes ends at a space, but folders and files can have spaces in their names. So the words after
    it are hidden too when they lead to a file name in the same sentence, and the next word when it has a slash.
    Blind mode also hides what can be the name of a person: the next words that start with a capital, and the words
    that lead to such a name before or after a slash in the same sentence.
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
        if forms:
            text = known.sub(lambda match: forms[match[0]], text)
        pieces, position = [], 0
        while match := _PATH.search(text, position):
            pieces += (text[position:match.start()], "<path>")
            position = _path_end(text, *match.span(), blind) if match["bare"] else match.end()
        return "".join((*pieces, text[position:]))

    return scrub


def _path_end(text, start, end, blind):
    """Where a path without quotes ends, given its part up to the first space."""
    word, last, adjoining = text[start:end], end, True
    # "(/a/b) c.nii" closes a bracket that was opened before the path.
    closed = word.rstrip(":.*?!")[-1:] in tuple(")]}`") and not set("([{") & set(word)
    for _ in range(0 if closed else 12):
        if _FILE_END.search(word):
            end = last
            break
        sentence_ends = _SENTENCE_END.search(word)
        following = (_NEXT_NAME if blind else _NEXT_WORD).match(text, last)
        if not following or word[-1] in ":!?" or (sentence_ends and not (blind and adjoining)):
            break
        word, last = following[1], following.end()
        parts = re.split(r"[\\/]", word.strip("()[]{}`*"))
        slash = len(parts) > 1
        if sentence_ends and not slash:
            break
        name = blind and any(map(_like_a_name, parts))
        adjoining = (slash and (adjoining or name)) or (adjoining and name and not _LABEL_WORD.match(word))
        if adjoining:
            end = last
    return start + len(text[start:end].rstrip(":.)]}`*?!"))


def _like_a_name(word):
    """Whether it starts with a capital, as the name of a person does, but is not one like T1w, FLAIR or ADC."""
    return word[:1].isupper() and not (word.isupper() and 1 < len(word) < 6) and not any(map(str.isdigit, word))


def identifier_scrubber(keys, aliases):
    """Return ``scrub(text, rid=None, column="")``, which replaces recorded identifiers by their aliases.

    ``keys`` and ``aliases`` give the subject, session and region of every rid. A name that several regions share
    becomes a placeholder, unless ``rid`` tells which region the text is about. ``column`` names the table column of
    the text.

    An identifier counts as a whole word. Letters and digits belong to a word, separators such as underscores do not.
    It also counts next to a letter or digit of the other kind if it has at least five characters (ABC12T1), if it is
    in the path of a file (MR017.nii), or right after a word such as patient (patient17).

    A number without leading zeros may just as well be a measurement. It stays, unless

    - the text or its column calls it an identifier, or it is a folder or in the path of a file, or
    - it has at least five digits, or at least three if it belongs to the region of the text. In a column with
      measurements it must have both, five digits and that region.
    """
    named = ({}, {}, {})
    regions = {}
    for rid, key in keys.items():
        regions[key] = aliases[rid]
        for role, known, name, alias in zip(_ROLES, named, key, aliases[rid]):
            known[name] = alias if known.get(name, alias) == alias else f"<{role}>"
    names = {name for known in named for name in known}
    # The lengths of the names that start with a word or number, longest first, and where in them it starts.
    shapes = {}
    for name in sorted(names, key=len, reverse=True):
        if part := _PART.search(name):
            shapes.setdefault(part[0], {})[len(name), part.start()] = None

    def find(text):
        """The identifiers in the text, the longest at each place, with their label and whether a file has them."""
        last = 0
        for part in _PART.finditer(text):
            for length, offset in shapes.get(part[0], ()):
                start = part.start() - offset
                end = start + length
                name = text[start:end]
                if start < last or name not in names or _CONTINUED.match(text, end):
                    continue
                label = _LABEL.search(text, max(0, start - 40), start)
                in_file = _FILE_REST.match(text, end)
                exact = (label and label[0][-1] in "-_") or (
                    length > 4 and (label or in_file or text[start - 1:start] in ("/", "\\")))
                if name.isdecimal() and not exact and _in_number(text, start, end):
                    continue
                joined = ((text[start - 1:start].isalnum() and name[0].isalnum())
                          or (text[end:end + 1].isalnum() and name[-1].isalnum()))
                if joined and length < 5 and not (in_file and length > 2) and (
                        not label or label[0][-1].isspace() or (_may_be_measured(name) and not _MODALITY.match(text, end))):
                    continue
                last = end
                yield start, end, name, label, in_file
                break

    def scrub(text, rid=None, column=""):
        text = str(text)
        own = dict(zip(keys[rid], aliases[rid])) if rid is not None else {}
        measuring = _MEASURING.match(column)
        naming = not measuring and _NAMING.search(column)
        if naming and text not in names and (number := _WHOLE_NUMBER.fullmatch(text)):
            # A subject called 017 can be 17 or 17.0 in a table.
            text = next((name for name in (*own, *sorted(names)) if name.isdecimal() and int(name) == int(number[1])), text)
        found = list(find(text))
        in_key = {}
        for parts in zip(found, found[1:], found[2:]):
            region = regions.get(tuple(part[2] for part in parts))
            if region and all(_JOINT.fullmatch(text, a[1], b[0]) for a, b in zip(parts, parts[1:])):
                in_key.update(zip((part[0] for part in parts), region))
        pieces, position = [], 0
        for start, end, name, label, in_file in found:
            alias = in_key.get(start)
            if alias is None and label:
                role = 0 if label["subject"] else 1 if label["session"] else 2
                alias = aliases[rid][role] if rid is not None and keys[rid][role] == name else named[role].get(name)
            if alias is None:
                folder = text[start - 1:start] in ("/", "\\") and text[end:end + 1] in ("/", "\\")
                measured = measuring and "_" not in (text[start - 1:start], text[end:end + 1])
                long = (len(name) > 4 or not measured and len(name) > 2) if name in own else len(name) > 4 and not measured
                if _may_be_measured(name) and not (naming or folder or in_file or long):
                    continue
                alias = own.get(name) or next(known[name] for known in named if name in known)
            pieces += (text[position:start], alias)
            position = end
        return "".join((*pieces, text[position:]))

    return scrub


def _may_be_measured(name):
    return name.isdecimal() and str(int(name)) == name


def _in_number(text, start, end):
    """Whether the digits from start to end belong to a number such as 0.017 or 1e-05, and not to T1.017 or 017.1.nii."""
    if _EXPONENT.fullmatch(text, start, end) and _MANTISSA.search(text, max(0, start - 25), start):
        return True
    integer = _INTEGER_PART.search(text, max(0, start - 20), start)
    number = _DECIMAL.match(text, integer.start() if integer else start)
    return bool(number) and number.end() >= end
