"""Reading what drawing text means: sizes, systems, scales, sheet numbers, tags.

Nothing here guesses. A string that does not clearly say something returns None.
"""
import re

NOMINAL = ["1/4", "3/8", "1/2", "5/8", "3/4", "1", "1-1/4", "1-1/2", "2", "2-1/2", "3",
           "3-1/2", "4", "5", "6", "8", "10", "12", "14", "15", "16", "18", "20", "24"]

# Abbreviations as they appear on prints. Extend or override with --config.
SYSTEMS = {
    "Cold water": ["CW", "DCW", "COLD WATER", "DOMESTIC COLD WATER", "WATER SERVICE"],
    "Hot water": ["HW", "DHW", "HOT WATER", "DOMESTIC HOT WATER"],
    "Hot water return": ["HWR", "HW-R", "DHWR", "HWC", "DHWC", "HWRC", "RHW", "HOT WATER RETURN"],
    "Tempered water": ["TW", "TEMPERED WATER"],
    "Filtered water": ["F-CW", "FCW", "FILTERED WATER"],
    "Sanitary waste": ["S", "SS", "SAN", "SANR", "SANIT", "CS", "W", "WASTE", "SANITARY", "SW", "SOIL"],
    "Vent": ["V", "SV", "VENT", "VTR", "AV"],
    "Storm": ["ST", "SD", "RD", "RWL", "RL", "STORM"],
    "Overflow storm": ["OD", "ORD", "OST", "OSD", "OFD"],
    "Gas": ["G", "GAS", "NG", "NATURAL GAS"],
    "Grease waste": ["GW", "GRW", "GREASE WASTE"],
    "Condensate": ["CD", "COND", "CONDENSATE"],
    "Pumped discharge": ["PD", "FM", "PS", "SAN-FM", "SFM", "FORCE MAIN"],
    "Lab waste": ["LW", "AW"],
}

_FRACS = {"½": "1/2", "¼": "1/4", "¾": "3/4", "⅜": "3/8", "⅝": "5/8", "⅛": "1/8"}
_INCH = r"(?:\"|''|”|“|″|\bIN\b\.?|\bINCH\b)"
_NUM = r"(\d{1,2}[ \-]\d/\d{1,2}|\d{1,2}/\d{1,2}|\d{1,2}(?:\.\d{1,3})?)"


def clean(s):
    for k, v in _FRACS.items():
        s = re.sub(r"(\d)\s*" + k, r"\g<1>-" + v, s).replace(k, v)
    s = s.replace("”", '"').replace("“", '"').replace("″", '"').replace("’", "'").replace("′", "'")
    s = s.replace("''", '"').replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", s).strip()


def nominal(num):
    """'1 1/2', '1.5', '11/2' (stacked fraction run together) -> '1-1/2'; else None."""
    n = num.strip().replace(" ", "-")
    run_together = {"11/4": "1-1/4", "11/2": "1-1/2", "21/2": "2-1/2", "31/2": "3-1/2"}
    n = run_together.get(n, n)
    if "." in n:
        for name in NOMINAL:
            if abs(inches(name) - float(n)) < 0.006:
                return name
        return None
    return n if n in NOMINAL else None


def inches(name):
    total = 0.0
    for part in name.split("-"):
        a, _, b = part.partition("/")
        total += float(a) / float(b) if b else float(a)
    return total


def system_of(token, systems=SYSTEMS):
    t = re.sub(r"\s*-\s*", "-", token.strip().upper()).strip(" .,;()")
    for name, abbrevs in systems.items():
        if t in abbrevs:
            return name
    return None


_TAG = re.compile(r"^(?:\(?(NEW|EXIST\.?|EXISTING|EX\.?|\(E\)|\(N\)|E|N)\)?\s+)?" + _NUM
                  + r"\s*(" + _INCH + r")?\s*([ØøΦφ⌀]|DIA\.?)?\s*[-–]?\s*(.*)$", re.I)


def pipe_tag(s, systems=SYSTEMS):
    """A text line that is only a pipe tag -> dict(size, system, vertical, existing).

    '3/4" CW', '4"Ø', '2" V UP', 'NEW 6" ST DN'. Sentences and lines that name
    more than one size or system return None: which pipe is which is not clear.
    """
    s = re.sub(r"^[\s\-_]+(?=\S)", "", clean(s))                       # the end of a leader reads as a dash
    s = re.sub(r"^[Il|](?=\s?\")", "1", s)
    if re.search(r"\d\s*\"", s[:9]):                           # '4" SAN @ 1/8"/FT', '6" CW (HDPE WATER SERVICE)', '1" CW DOWN TO 50-HB-1'
        s = re.sub(r"\s*(?:@|©|®|\bAT\b).*$|\s*\([^)]*\)?", "", s)
        s = re.sub(r"\s*\b\d{0,3}-?[A-Z]{1,4}-[\dIl]{1,2}\b\s*$", "", s)
        s = re.sub(r"\b(CW|DCW)\s+WATER SERVICE", r"\1", s, flags=re.I)
    s = s.strip(" -_")
    if len(s) > 34:
        return None
    m = _TAG.match(s)
    if not m:
        return None
    size, inch, dia, rest = nominal(m[2]), m[3], m[4], m[5].strip().upper()
    if not size:
        return None
    vertical = re.search(r"\b(UP|DN|DOWN|DROP|RISER|RISE|VTR)\b", rest)
    if rest != "VTR":
        rest = re.sub(r"\b(UP|DN|DOWN|DROP|RISER|RISE|TO|FROM|ABOVE|BELOW|FLOOR|THRU|ROOF|&|AND)\b", " ", rest) \
            if vertical else rest
    rest = re.sub(r"\s+", " ", rest).strip(" .,-")
    system = system_of(rest, systems) if rest else None
    if rest and not system and re.search(r"\bWATER\W+SERVICE\b", rest):
        system, rest = "Cold water", "CW"
    if rest and not system:
        return None
    if not (inch or dia or system):
        return None
    if not inch and not dia and "/" not in m[2] and len(rest) < 2:
        return None  # '2 V' or '4 S' without an inch mark is too thin to trust
    return {"size": size, "system": system, "vertical": vertical[1] if vertical else None,
            "existing": bool(m[1] and m[1].upper().startswith("E"))}


def size_mentions(s):
    return [n for n in (nominal(x[0]) for x in re.finditer(_NUM + r"(?=\s*" + _INCH + ")", clean(s))) if n]


_SCALE_ARCH = re.compile(r"(?<![\d/])(\d{1,2}(?:[ -]\d/\d{1,2})?|\d/\d{1,2})\s*\"\s*[=\-]\s*(\d{1,3})\s*'(?:\s*-?\s*(\d{1,2})\s*\"?)?")


def scale_of(s):
    """'1/8" = 1'-0"' -> feet per inch of paper (8.0). 'NTS' -> 0. Nothing -> None."""
    s = clean(s)
    if re.search(r"\bN\.?\s?T\.?\s?S\b|NOT TO SCALE|\bNO SCALE\b|SCALE:?\s*NONE", s, re.I):
        return 0.0
    # OCR and some fonts print 1'-0" as l'-O"
    fixed = re.sub(r"=\s*[lI|]\s*'", "= 1'", s)
    fixed = re.sub(r"(?<![\w/])[lI|]\s*\"\s*=", '1" =', fixed)
    fixed = re.sub(r"(?<![\w/])1\s*\"\s*=\s*(\d{1,2}0)\s*\"", '1" = \\1\'', fixed)        # 1" = 40' with the foot mark misread
    fixed = re.sub(r"'\s*-?\s*[oO]\s*\"", "'-0\"", fixed)
    m = _SCALE_ARCH.search(fixed)
    if not m:
        return None
    paper = inches(m[1].replace(" ", "-"))
    if paper in (4, 8, 16) and m[2] == "1":       # nobody plots 4" = 1'-0": a small stacked 1/4 lost its 1
        paper = 1 / paper
    feet = int(m[2]) + int(m[3] or 0) / 12
    if not paper or not feet:
        return None
    return feet / paper


def scale_unread(s):
    """A scale note whose fraction OCR could not make out: 'SCALE: %"=1'-0"'."""
    return bool(re.search(r"SCALE\W{0,3}[^=]{0,5}=\s*[1lI|]\s*'\s*-?\s*[0oO]", clean(s))) and scale_of(s) is None


def scale_lost_fraction(s):
    m = re.search(r"(?<![\d/])(4|8|16)\s*\"\s*=\s*[1lI|]\s*'", clean(s))
    return bool(m)


def written_length(s):
    """'(APPROX. 880 LF)' -> 880.0"""
    m = re.search(r"\b(\d{1,3}(?:,\d{3})|\d{2,5})\s*(?:L\.?F\.?|LIN(?:EAL|EAR)?\.? (?:FT|FEET))(?![A-Z])", re.sub(r"(?<=\d)[Il]|[Il](?=[Il]?\d)", "1", clean(s)))
    return float(m[1].replace(",", "")) if m else None


def scale_name(f):
    if f is None:
        return "not found"
    if f == 0:
        return "NTS"
    for name in ("1/32", "1/16", "3/32", "1/8", "3/16", "1/4", "3/8", "1/2", "3/4", "1", "1-1/2", "3"):
        if abs(1 / inches(name) - f) < 0.01:
            return f"{name}\" = 1'-0\""
    return f"1\" = {f:g}'"


def dimension(s):
    """12'-6 1/2" -> 12.54 feet. Only a line that is nothing but a dimension."""
    m = re.fullmatch(r"(\d{1,3})\s*'\s*-?\s*(?:(\d{1,2})(?:[ -](\d{1,2})/(\d{1,2}))?\s*\")?", re.sub(r"(?<=['\"])\s*[±+*t]+$", "", clean(s).replace("I", "1").replace("l", "1").replace("O", "0")).strip())
    if not m:
        return None
    ft = int(m[1]) + int(m[2] or 0) / 12
    if m[3]:
        ft += int(m[3]) / int(m[4]) / 12
    return ft or None


SHEET_NO = re.compile(r"^(?:[A-Z]{1,3}[- ]?\d{1,3}(?:\.\d{1,2})?[A-Z]?|[A-Z]{1,2}\d{1,2}[-.]\d{1,3}[A-Z]?)$")


def sheet_number(s):
    s = clean(s).upper()
    return s if SHEET_NO.match(s) else None


ITEM_WORDS = {"CO", "FCO", "WCO", "GCO", "ECO", "COTG", "CODP", "DCO", "FD", "FS", "RPZ", "PRV", "HB", "FPHB",
              "WHA", "SA", "BFP", "TMV", "AAV", "VTR", "WCO/WHA", "GV", "BV", "YCO", "EWC"}
_ITEM = re.compile(r"^(?:\(?(\d{1,2})\)\s*)?(?:" + _NUM + r"\s*" + _INCH + r"\s*)?([A-Z]{1,4}-\d{1,2}[A-Z]?|[A-Z/]{2,7})$")


def item_tag(s):
    """'WC-1', '4" FCO', '(2) FD-1' -> (name, size or None, multiplier or None)."""
    s = clean(s).upper().strip(".,-_ ")
    s = re.sub(r"^\d{2,3}-(?=[A-Z]{1,4}-)", "", s)          # area number: 50-FD-1
    s = re.sub(r"(?<=-)[IL|]$", "1", s)
    m = _ITEM.match(s)
    if not m:
        return None
    name = m[3]
    if "-" not in name and name not in ITEM_WORDS:
        return None
    return name, (nominal(m[2]) if m[2] else None), (int(m[1]) if m[1] else None)
