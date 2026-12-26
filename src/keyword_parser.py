"""Keyword baseline and backup reader. No AI, no network.

It gets the same site list, spelling-tolerant matching, time reader and later
checks as the AI, so the comparison between them is fair.
"""
import re

import times
from site_match import GENERIC, STOP, SiteMatcher, tokens
from updates import Extraction, ProposedUpdate

N = r"(\d+|" + "|".join(times.NUMBER_WORDS) + ")"
PEOPLE = r"(?:staff\w*|workers?|volunteers?|employees|people)"
REOPENED = re.compile(r"\bre-?open\w*|\bback (?:open|up|online|to normal|in service)|\bopen(?:ed)? (?:again|back)", re.I)
CLOSED = re.compile(r"\bclos(?:ed?|es|ing|ure)\b|\bshut\w*|\b(?:not|isn'?t|won'?t(?: be)?|can'?t) (?:re)?open|\bevacuated|\boffline|"
                    r"\bout of service|\bunavailable", re.I)
STAFF = re.compile(rf"\bshort[- ]?(?:staffed|handed)|\bunderstaffed|\bstaff\w*|\b(?:short|missing|down) {N}\b"
                   rf"(?! *%)|\b{N} (?:workers?|volunteers?|employees)\b|\bcalled (?:out|in sick)", re.I)
CAPACITY = re.compile(rf"\bcapacity|\bhalf[- ](?:full|empty)|\b(?:room|space|seats?|spots?) for {N}|"
                      rf"\bonly (?:fit|hold|take|seat|{N} (?:people|spots|seats))|\b(?:fit|hold|take|seat) (?:only )?{N}|"
                      rf"\b{N} ?(?:%|percent)", re.I)
HOURS = re.compile(r"\bhours\b|\bopen(?:s|ing)?\b|\b(?:staying|running|extended|extending)\b", re.I)
PROBLEM = re.compile(r"\bpower|\ba/?c\b|\bair condition\w*|\bflood\w*|\bleak\w*|\bfire\b|\bbroken|\bdown\b|\bout\b|\buntil\b|\btill\b|"
                     r"\bproblem|\bissue", re.I)
ORDINARY = {"hope", "point", "love", "young", "west", "south", "street", "rising", "central", "amazing", "mercy",
            "change", "center", "prevention", "house", "north", "creek", "alliance", "park", "king"}


def number(text):
    return float(text) if text[0].isdigit() else float(times.NUMBER_WORDS[text.lower()])


def sentences(message):
    """(start, end) of each sentence, without splitting 'p.m.' or 'St.'."""
    start = 0
    for m in re.finditer(r"[!?;\n]+|(?<!\b[ap]\.m)(?<!\bst)(?<!\bave)(?<!\b[a-z])\.(?=\s|$)|(?<=[ap]\.m)\.(?=\s+[A-Z]|$)",
                         message, re.I):
        if message[start:m.start()].strip():
            yield start, m.start()
        start = m.end()
    if message[start:].strip():
        yield start, len(message)


def find_sites(text, matcher):
    """(start, end, ids) for each site named in the text, longest names first."""
    words = list(re.finditer(r"[A-Za-z0-9][\w'’.&-]*", text))
    options = []
    for i in range(len(words)):
        for j in range(i, min(i + 8, len(words))):
            piece = text[words[i].start():words[j].end()].rstrip(".")
            if re.search(r"[,;:!?]", piece):
                break
            edge = [tokens(words[k].group(0)) for k in (i, j)]
            if not all(e and all(matcher.known(w) for w in e) for e in edge):
                continue
            content = [w for w in tokens(piece) if w not in STOP]
            if not all(matcher.known(w) for w in content):
                continue
            if len(content) == 1 and content[0] in ORDINARY and not piece[0].isupper():
                continue
            if len(content) == 1 and piece.islower() and len(piece) < 6 and content[0] not in matcher.weight:
                continue  # a short everyday word that only resembles a site name
            ids = matcher.match(piece)
            if set(content) <= GENERIC:  # "Roxborough library": keep the unknown name too
                before = re.search(r"((?:[A-Z][\w'’.-]* )+)$", text[:words[i].start()])
                if before and tokens(before[1]):
                    a = words[i].start() - len(before[1])
                    a += len(re.match(r"(?:The |At |And |Also )*", text[a:])[0])
                    options.append((True, len(content), -i, a, words[j].end(), []))
                    continue
            if ids:
                options.append((len(ids) == 1, len(content), -i, words[i].start(), words[i].start() + len(piece), ids))
    chosen = []
    for _, _, _, a, b, ids in sorted(options, key=lambda o: o[:3], reverse=True):
        if all(b <= c or a >= d for c, d, _ in chosen):
            chosen.append((a, b, ids))
    return sorted(chosen)


def change_in(text):
    if REOPENED.search(text) and CLOSED.search(text) and re.search(r"\buntil|\btill|\breopen\w* at", text, re.I):
        return "closed"  # "closed, reopening at 4" is one closure with an end
    for name, pattern in (("reopened", REOPENED), ("closed", CLOSED)):
        if pattern.search(text):
            return name
    if STAFF.search(text) and not re.search(r"\bcapacity\b", text, re.I):
        return "staff_reduced"
    if CAPACITY.search(text):
        return "capacity_reduced"
    if HOURS.search(text):
        return "hours_changed"
    return None


def amount_in(text, change):
    if change not in ("capacity_reduced", "staff_reduced"):
        return None, None
    lost = re.search(r"\b(?:lost|losing|down|cut|reduced|drop\w*) (?:by )?(?:about )?(?:half|\d+ ?(?:%|percent))", text, re.I)
    percent = re.search(r"(\d+) ?(?:%|percent)", text, re.I)
    if percent:
        return float(percent[1]), "percent_lost" if lost else "percent_remaining"
    if change == "staff_reduced":
        for pattern, unit in ((rf"\b(?:only|just|have|with) {N}\b[\w ]*", "staff_remaining"),
                              (rf"\b(?:short|missing|down|lost|without) (?:by )?{N}\b", "staff_missing"),
                              (rf"\b{N} (?:of (?:the |our )?(?:{N} )?)?{PEOPLE}\b", "staff_missing"),
                              (rf"\b{N} (?:short|out|missing|called)", "staff_missing")):
            m = re.search(pattern, text, re.I)
            if m:
                return number(m[1]), unit
    else:
        if re.search(r"\bhalf\b", text, re.I):
            return 50.0, "percent_remaining"
        m = re.search(rf"\b(?:for|only|fit|hold|take|seat|down to) (?:only |about |just )?{N}\b(?! ?(?:%|percent|[ap]\.?m))", text, re.I)
        if m:
            return number(m[1]), "people_remaining"
    if re.search(r"\bhalf\b", text, re.I):
        return 50.0, "percent_remaining"
    return None, None


def when(text, change, now):
    found = times.find_times(text, now)
    start = next((m.options[0] for m in found if m.role == "start"), None)
    end = next((m.options[0] for m in found if m.role == "end"), None)
    if change == "closed" and start and not end:
        first = next(m for m in found if m.role == "start")
        if re.search(r"(?:re-?open\w*|open(?:s|ing)? (?:again|back)?|back)\s*(?:up )?(?:at|from|around)?\s*$", text[:first.start], re.I):
            return None, start
    if change == "hours_changed" and start and not end and re.search(r"\bclos", text, re.I):
        return None, start
    return start, end


def parse(message, now, site_rows):
    matcher = SiteMatcher(site_rows)
    updates, last_site = [], None
    for a, b in sentences(message):
        text = message[a:b]
        named = find_sites(text, matcher)
        parts = []  # (sites, start, end) of each stretch that has its own change
        if named:
            waiting = []
            edges = [s[0] for s in named[1:]] + [len(text)]
            for site, stop in zip(named, edges):
                waiting.append(text[site[0]:site[1]])
                piece = text[site[1]:stop]
                if change_in(piece) or PROBLEM.search(piece):
                    parts.append((waiting, parts[-1][2] if parts else 0, stop))
                    waiting = []
            if waiting:  # change came first ("Closed today: A, B") or was already said
                if parts:
                    parts[-1] = (parts[-1][0] + waiting, parts[-1][1], len(text))
                else:
                    parts = [(waiting, 0, len(text))]
        elif change_in(text) or (last_site and times.find_times(text, now) and PROBLEM.search(text)):
            unknown = re.match(r"\s*(?:the |and |also |fyi |hi |update )*((?:[\w'’&.-]+ ){0,5}?[\w'’&.-]+)\s+"
                               r"(?:is|are|was|has|have|had|will|just|lost|closed|closing|closes|at|down|reopen\w*)\b", text, re.I)
            command = re.search(r"\b(?:every|all|any)(?: the| of the)? [\w-]+", text, re.I)
            who = command[0] if command else unknown[1] if unknown else None
            pronoun = who is None or re.match(r"(?:it|they|we|that|this|there|she|he|should|also)\b", who, re.I)
            site = last_site if pronoun else who
            if site:
                parts = [([site], 0, len(text))]
        header = re.match(r"[^:]*:", text) if named and text.find(":") < named[0][0] else None
        for sites, start, stop in parts:
            quote = re.sub(r"^[\s,]*(?:and |but |also |while )*|[\s,]*(?:\band|\bbut|\bwhile)?[\s,]*$", "", text[start:stop], flags=re.I)
            bare = quote
            for s in sites:
                bare = bare.replace(s, " ")
            change = change_in(bare)
            times_from = quote if times.find_times(quote, now) or not header else header[0]
            begin, end = when(times_from, change, now)
            amount, unit = amount_in(bare, change)
            for s in sites:
                ids = matcher.match(s)
                previous = updates[-1] if updates else None
                if (change == "reopened" and begin and previous and previous.site_text == s
                        and previous.change_type == "closed" and not previous.end_time):
                    previous.end_time = begin  # "X closed. Reopens at 4."
                    previous.quote = message[message.index(previous.quote):a + stop]
                    continue
                updates.append(ProposedUpdate(
                    site_text=s, site_id=ids[0] if len(ids) == 1 else None, change_type=change,
                    amount=amount, amount_unit=unit, start_time=begin, end_time=end, quote=quote))
            last_site = sites[-1]
    return Extraction(updates=updates)
