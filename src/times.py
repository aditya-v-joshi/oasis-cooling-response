"""Read clock times and time words out of a message. Shared by all checks."""
import re
from dataclasses import dataclass

from blocks import BLOCKS

NUMBER_WORDS = {w: n for n, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_HOUR = r"(?:1[0-2]|0?[1-9]|" + "|".join(NUMBER_WORDS) + ")"
_CLOCK = re.compile(
    r"\b(?:(?P<word>noon|midday)"
    r"|(?P<h24>[01]?\d|2[0-3]):(?P<minute>[0-5]\d)(?:\s*(?P<ap1>[ap])\.?m\b\.?)?"
    rf"|(?P<hour>{_HOUR})(?:\s*(?P<ap2>[ap])\.?m\b\.?|\s*(?P<clock>o'?clock)|(?P<ish>\s*-?ish))?)(?!\w)", re.I)
_LEAD = re.compile(
    r"(?P<approx>\b(?:around|about|roughly|approximately|maybe|probably|like|by)\s+)?"
    r"(?P<lead>\b(?:until|till|til|through|thru|to|by|before|from|at|after|since|starting|between|and|of)"
    r"|[-–])?\s*(?P<approx2>\b(?:around|about|roughly|maybe|like)\s+)?$", re.I)
_UNIT = re.compile(r"\s*(?:%|(?:percent|people|persons?|staff\w*|hours?|hrs?|min\w*|spots?|seats?|"
                   r"volunteers?|workers?|employees|folks|of|out of|more|days?|blocks?)\b)", re.I)
_END_LEADS = {"until", "till", "til", "through", "thru", "to", "before", "and", "-", "–"}

NOW_WORDS = re.compile(r"\b(?:now|currently|immediately|effective immediately|just|already|as we speak|"
                       r"at the moment|until further notice|asap)\b", re.I)
ALL_DAY = re.compile(r"\b(?:today|all day|(?:rest|remainder) of (?:the |to)?day|for the day|"
                     r"(?:rest|remainder) of the (?:afternoon and )?evening|until (?:close|closing))\b", re.I)
VAGUE = re.compile(r"\b(?:later|soon|this (?:morning|afternoon|evening)|tonight|after lunch|in a (?:bit|while)|"
                   r"shortly|for a (?:bit|while)|sometime|(?:a )?(?:few|couple)(?: of)? hours|"
                   r"(?:next |for )\w+ hours?|eventually)\b", re.I)
OTHER_DAY = re.compile(r"\b(?:tomorrow|yesterday|next week|this weekend|(?:mon|tues|wednes|thurs|fri|satur|sun)day)\b", re.I)


def minutes(text):
    return int(text[:2]) * 60 + int(text[3:])


def clock(total):
    return f"{total // 60:02d}:{total % 60:02d}"


@dataclass
class Mention:
    text: str
    start: int
    end: int
    role: str  # "end" after words like until, "start" otherwise
    options: list  # possible times as HH:MM; two options means unclear
    approximate: bool


def find_times(text, now="12:00"):
    """Every clock time in the text. A bare number counts only next to a time word."""
    found = []
    matches = list(_CLOCK.finditer(text))
    for i, m in enumerate(matches):
        lead = _LEAD.search(text[:m.start()])
        word = (lead.group("lead") or "").lower()
        explicit = m["word"] or m["minute"] or m["ap2"] or m["clock"]
        follows = matches[i + 1] if i + 1 < len(matches) else None
        opens_range = bool(follows and re.fullmatch(
            r"\s*(?:-|–|to|until|till|til|through|thru)\s*", text[m.end():follows.start()], re.I))
        closes_range = bool(found and re.fullmatch(
            r"\s*(?:-|–|to|until|till|til|through|thru|and)\s*", text[found[-1].end:m.start()], re.I))
        if word == "and" and not closes_range:
            word = ""
        if word == "of" and not re.search(r"\bas of\s*$", text[:m.start()], re.I):
            word = ""
        if not explicit:
            if _UNIT.match(text, m.end()):
                continue
            if word in ("to", "-", "–") and not closes_range:
                continue  # "down to 2"
            if not word and not opens_range and not m["ish"]:
                continue
        role = "end" if word in _END_LEADS or closes_range else "start"
        found.append(Mention(m.group(0).strip(), m.start(), m.end(), role,
                             _options(m, role, opens_range, word, now),
                             bool(lead["approx"] or lead["approx2"] or m["ish"] or word == "by")))
        if closes_range and len(found[-2].options) == 1 and not matches[i - 1]["ap2"]:
            # "8 to 4" starts in the morning, "9-5" likewise
            first = minutes(found[-2].options[0])
            if first >= minutes(found[-1].options[0]) and first >= 12 * 60 + 60:
                found[-2].options = [clock(first - 12 * 60)]
    return found


def _options(m, role, opens_range, word, now):
    if m["word"]:
        return ["12:00"]
    minute = int(m["minute"] or 0)
    raw = m["h24"] or m["hour"]
    hour = int(raw) if raw.isdigit() else NUMBER_WORDS[raw.lower()]
    half = (m["ap1"] or m["ap2"] or "").lower()
    if half:
        hour = hour % 12 + (12 if half == "p" else 0)
    elif hour <= 8 and not (m["h24"] and raw.startswith("0")):
        hour += 12  # Oasis plans 9 AM to 9 PM, so a bare 1 to 8 is the afternoon
    elif hour == 9:
        if opens_range or word == "since":
            pass
        elif minutes(now) >= 9 * 60:
            hour = 21
        else:
            return [clock(9 * 60 + minute), clock(21 * 60 + minute)]
    elif hour in (10, 11) and role == "end" and minutes(now) >= hour * 60 + minute:
        hour += 12
    return [clock(hour * 60 + minute)]


def blocks_touched(start, end):
    """Blocks overlapping any part of [start, end) in minutes: all count as lost."""
    return [b for b, (a, z) in BLOCKS.items() if start < z * 60 and end > a * 60]


def remaining_blocks(now):
    """The current block and later ones."""
    return [b for b, (_, z) in BLOCKS.items() if z * 60 > minutes(now)]
