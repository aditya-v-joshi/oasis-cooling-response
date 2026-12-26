"""Proposed updates, the checks on them, planner approval, and re-planning.

Nothing here trusts the extractor. An update is only a proposal until every check
passes AND the planner approves it. Only approved updates change site data.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict

import times
from blocks import BLOCKS, open_blocks
from compare import Setup, forced_closed, score_plan
from optimizer import Site, solve
from site_match import SiteMatcher

MAX_MESSAGE = 1000  # characters
DAY_END = 21 * 60
ChangeType = Literal["closed", "capacity_reduced", "staff_reduced", "hours_changed", "reopened"]
AmountUnit = Literal["percent_remaining", "percent_lost", "people_remaining", "people_lost",
                     "staff_missing", "staff_remaining"]
CAPACITY_UNITS = {"percent_remaining", "percent_lost", "people_remaining", "people_lost"}
STAFF_UNITS = {"percent_remaining", "percent_lost", "staff_missing", "staff_remaining"}
STATE_WORDS = re.compile(
    r"clos|shut|open|out\b|down\b|offline|evacuat|capacity|half|staff|short|reduc|limit|%|percent|room for|"
    r"unavailable|only|cut|lost|missing|less|fewer|room\b|full\b|no\b|won'?t|can'?t", re.I)


class ProposedUpdate(BaseModel):
    """What an extractor may say. Anything else is rejected as invalid output."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    site_text: str
    site_id: Optional[str]
    change_type: Optional[ChangeType]
    amount: Optional[float]
    amount_unit: Optional[AmountUnit]
    start_time: Optional[str]  # HH:MM, or null = from now
    end_time: Optional[str]  # HH:MM, or null = rest of the day
    quote: str


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    updates: list[ProposedUpdate]


@dataclass
class Question:
    about: str  # quote, site, change, time, amount or conflict
    text: str


@dataclass
class Record:
    id: int
    message: str
    source: str
    now: str
    proposal: ProposedUpdate
    site_id: str = None  # decided by code, not by the extractor
    status: str = "pending"  # pending, approved, rejected or superseded
    answered: set = field(default_factory=set)  # fields the planner filled in
    replaces_earlier: bool = False
    as_read: tuple = None  # its core facts and what was unclear, before the planner answered anything


class NeedsAnswer(Exception):
    """Raised when someone tries to approve an update with open questions."""


def tidy(text):
    return re.sub(r"\s+", " ", re.sub("[‘’]", "'", re.sub("[“”]", '"', text))).strip()


def fractions_as_words(text):
    """"1/2" and "½" become "half", so the 1 is not taken for 1 o'clock. Only for reduced capacity or staff."""
    for pattern, word in (("1/2|½", "half"), ("[13]/4|[¼¾]", "quarter"), ("[12]/3|[⅓⅔]", "third")):
        text = re.sub(rf"(?<![\d/])(?<!\d )(?:{pattern})(?![\d/])", word, text)
    return text


def quote_parts(message, quote):
    """[before, quoted, after] in the message's own characters, or None. Ignores the differences that tidy ignores."""
    pattern = r"\s+".join(re.escape(word) for word in tidy(quote).split(" "))
    found = re.search(pattern.replace("'", "['‘’]").replace('"', '["“”]'), message) if pattern else None
    return [message[:found.start()], found[0], message[found.end():]] if found else None


class UpdateDesk:
    """One planner's session: messages in, approved facts and plans out."""

    def __init__(self, site_rows, assumptions, extractor, now="12:00", history_path=None):
        self.rows = {r["id"]: r for r in site_rows}
        self.capacity = assumptions["capacity_per_block"]["value"]
        self.staff = assumptions["staff_needed"]["value"]
        self.matcher = SiteMatcher(site_rows)
        self.extractor, self.now, self.history_path = extractor, now, history_path
        self.records, self.history = [], []
        self.repeats, self.skipped = [], []  # about the latest message only

    # ---------- history ----------

    def log(self, event, **details):
        entry = {"n": len(self.history) + 1, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                 "plan_time": self.now, "event": event, **details}
        self.history.append(entry)
        if self.history_path:
            with open(self.history_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    # ---------- message in ----------

    def submit(self, message):
        """Extract proposals from a message. Changes no plan and no site data."""
        message = message.strip()
        if not message:
            raise ValueError("The message is empty.")
        if len(message) > MAX_MESSAGE:
            raise ValueError(f"The message is too long ({len(message)} characters; limit {MAX_MESSAGE}).")
        extraction, source = self.extractor(message, self.now, list(self.rows.values()))
        self.log("message_received", message=message, read_by=source, updates_found=len(extraction.updates))
        new, read, listed = [], [], list(self.records)
        self.repeats = []
        for proposal in extraction.updates:
            for name in ("start_time", "end_time"):  # tidy "9:00" to "09:00"
                value = getattr(proposal, name)
                if value and re.fullmatch(r"\d:\d\d", value):
                    setattr(proposal, name, "0" + value)
            if proposal.start_time == self.now:
                proposal.start_time = None
            found = self.matcher.match(proposal.site_text)
            record = Record(len(self.records) + 1, message, source, self.now, proposal,
                            site_id=found[0] if len(found) == 1 else None)
            record.as_read = self.core(record), self.unclear(record)
            read.append(record)
            twin = self._already_listed(record, listed)
            if twin:
                self.repeats.append(twin.id)
                self.log("repeated", update=twin.id, quote=proposal.quote)
            else:
                self.records.append(record)
                new.append(record)
        for record in new:
            self.log("proposed", update=record.id, proposal=record.proposal.model_dump(),
                     site_id=record.site_id, questions=[q.text for q in self.questions(record)])
        self.skipped = self.unread(message, read)
        if self.skipped:
            self.log("not_read", sentences=self.skipped)
        return new

    def core(self, record):
        """What an update says, whatever the wording: site, change, amount and times."""
        p = record.proposal
        amount = (p.amount, p.amount_unit)
        if record.site_id and p.amount is not None and p.amount_unit:
            amount = round(self.factor(record), 4)  # "half left" and "half lost" are the same fact
        end = None if p.end_time == "21:00" and p.change_type != "hours_changed" else p.end_time
        return record.site_id or tidy(p.site_text).lower(), p.change_type, amount, p.start_time, end

    def unclear(self, record):
        return {q.about for q in self.questions(record)} - {"conflict"}

    def _already_listed(self, record, listed):
        """An earlier pending or approved update with the same core facts, or None.

        Rejected updates do not count, so a mistaken rejection can be undone by sending the message again.
        """
        for old in listed:
            if old.status == "approved":
                if record.site_id is None:
                    continue  # an unclear site could be a different one this time, so ask
                if any(r.status == "approved" and r.id > old.id and r.site_id == old.site_id and r.message != old.message
                       and (r.proposal.change_type == "reopened") != (old.proposal.change_type == "reopened")
                       for r in listed):
                    continue  # closed, reopened, then closed again is news
            elif old.status != "pending":
                continue
            facts, doubts = record.as_read
            old_facts, old_doubts = old.as_read
            no_clearer = old_doubts <= doubts and doubts - old_doubts <= {"time", "amount"}
            settled = not self.unclear(old) and doubts <= {"time", "amount"}
            if (no_clearer and facts == old_facts) or (settled and facts == self.core(old)):
                return old
        return None

    def unread(self, message, records):
        """Sentences that seem to report something but led to no update.

        Catches what an extractor silently skipped. The planner can send the
        sentence again as its own message.
        """
        import keyword_parser  # imported here because it also uses this module
        covered = []
        for r in records:
            parts = quote_parts(message, r.proposal.quote)
            if parts:
                covered.append((len(parts[0]), len(parts[0]) + len(parts[1])))
        ids = {r.site_id for r in records} | {i for r in records for i in self.matcher.match(r.proposal.site_text)}
        skipped = []
        for start, end in keyword_parser.sentences(message):
            text = message[start:end]
            sites = keyword_parser.find_sites(text, self.matcher)
            missed_site = any(len(found) == 1 and found[0] not in ids for _, _, found in sites)
            seen = any(a < end and b > start for a, b in covered)
            if missed_site or (not seen and (sites or keyword_parser.change_in(text))):
                skipped.append(text.strip())
        return skipped

    # ---------- checks (all in code) ----------

    def name(self, site_id):
        return self.rows[site_id]["name"]

    def questions(self, record):
        """Everything that must be settled before this update can be approved."""
        p, asks = record.proposal, []
        if quote_parts(record.message, p.quote) is None:
            asks.append(Question("quote", f"The quote “{p.quote}” is not in the message. "
                                          "Reject this and send that part again as its own message."))
        asks += self._check_site(record)
        if p.change_type is None:
            site = self.name(record.site_id) if record.site_id else p.site_text
            asks.append(Question("change", f"The message does not say what this means for {site}. Is it closed, or still "
                                           "open with less capacity, fewer staff or new hours?"))
        elif "change_type" not in record.answered and self._contradicts(p):
            asks.append(Question("change", f"The quote “{p.quote}” does not seem to say {p.site_text} is "
                                           f"{p.change_type.replace('_', ' ')}. What changed there?"))
        asks += self._check_amount(record)
        time_asks = self._check_time(record)
        asks += time_asks
        if record.site_id and p.change_type and not time_asks:
            asks += self._check_conflict(record)
        return asks

    @staticmethod
    def _contradicts(p):
        """Open read as closed, or closed read as reopened. Quotes with neither word are left to the planner."""
        import keyword_parser  # imported here because it also uses this module
        said = keyword_parser.change_in(tidy(p.quote).replace(tidy(p.site_text), " "))
        return (p.change_type, said) in {("closed", "hours_changed"), ("closed", "reopened"), ("reopened", "closed")}

    def _check_site(self, record):
        p = record.proposal
        if "site_id" in record.answered:
            return []
        if tidy(p.site_text).lower() not in tidy(record.message).lower():
            return [Question("site", f"“{p.site_text}” is not in the message. Which site is this about?")]
        found = self.matcher.match(p.site_text)
        if not found:
            hint = f" Did you mean {self.name(p.site_id)}?" if p.site_id in self.rows else ""
            return [Question("site", f"“{p.site_text}” does not match a known cooling site. Which one is it?{hint}")]
        if len(found) > 1:
            names = ", ".join(self.name(s) for s in found[:4]) + (
                f", or {len(found) - 4} others" if len(found) > 4 else "")
            return [Question("site", f"“{p.site_text}” could be any of: {names}. Which one?")]
        if p.site_id and p.site_id != found[0]:
            other = self.name(p.site_id) if p.site_id in self.rows else p.site_id
            return [Question("site", f"Is “{p.site_text}” {self.name(found[0])} or {other}?")]
        if tidy(p.site_text).lower() not in tidy(p.quote).lower():
            return [Question("site", f"The quote “{p.quote}” does not name {p.site_text}. Which site is it about?")]
        return []

    def _check_amount(self, record):
        p = record.proposal
        if p.change_type not in ("capacity_reduced", "staff_reduced"):
            return []
        capacity = p.change_type == "capacity_reduced"
        ask = (f"How much capacity does {p.site_text} have left?" if capacity
               else f"How many staff are missing at {p.site_text}?")
        if p.amount is None or p.amount_unit is None:
            return [Question("amount", ask)]
        if p.amount_unit not in (CAPACITY_UNITS if capacity else STAFF_UNITS):
            return [Question("amount", ask)]
        if "amount" not in record.answered:
            # Only this update's own quote counts, and a number used as its time is not also its amount.
            quote = fractions_as_words(tidy(p.quote))
            for m in reversed(times.find_times(quote, record.now)):
                if {p.start_time, p.end_time} & set(m.options):
                    quote = quote[:m.start] + " " * (m.end - m.start) + quote[m.end:]
            said = {float(n) for n in re.findall(r"\d+(?:\.\d+)?", quote)}
            said |= {float(n) for w, n in times.NUMBER_WORDS.items() if re.search(rf"\b{w}\b", quote, re.I)}
            for word, n in (("half", 50), ("quarter", 25), ("third", 33), ("a", 1), ("an", 1), ("no", 0)):
                if re.search(rf"\b{word}\b", quote, re.I):
                    said |= {n, 100 - n} if n > 1 else {n}
            if not any(abs(p.amount - n) < 1 for n in said):
                return [Question("amount", f"The quote for {p.site_text} does not give the amount {p.amount:g}. {ask}")]
        if record.site_id:
            factor = self.factor(record)
            if not 0 <= factor < 1:
                return [Question("amount", f"{p.amount:g} is not a reduction we can use for "
                                           f"{self.name(record.site_id)}. {ask}")]
        return []

    def factor(self, record):
        """Share of assumed capacity left. Staff losses cut capacity in proportion."""
        p, category = record.proposal, self.rows[record.site_id]["category"]
        people, staff = self.capacity[category], self.staff[category]
        return {"percent_remaining": p.amount / 100, "percent_lost": 1 - p.amount / 100,
                "people_remaining": p.amount / people, "people_lost": 1 - p.amount / people,
                "staff_missing": 1 - p.amount / staff, "staff_remaining": p.amount / staff}[p.amount_unit]

    def _check_time(self, record):
        p, site = record.proposal, record.proposal.site_text
        if self._bad_time(p):
            return [Question("time", f"“{self._bad_time(p)}” is not a valid time for {site}. "
                                     "What are the start and end times?")]
        now = times.minutes(record.now)
        if p.start_time and p.end_time and p.end_time <= p.start_time:
            return [Question("time", f"For {site}, the end ({p.end_time}) is not after the start "
                                     f"({p.start_time}). What are the right times?")]
        if p.end_time and times.minutes(p.end_time) <= now:
            return [Question("time", f"{p.end_time} has already passed (it is {record.now}). "
                                     f"When does the change at {site} end?")]
        if p.change_type == "hours_changed" and record.site_id:
            opens, closes = self.span(record)  # one of these may be the usual time, which the message does not give
            if closes <= opens:
                return [Question("time", f"{self.name(record.site_id)} would open at {times.clock(opens)} and close at "
                                         f"{times.clock(closes)}. What are its opening and closing times today?")]
        if "time" in record.answered:
            return []
        return self._check_time_words(record)

    def _check_time_words(self, record):
        """Is the time in this update's own quote, and does it have only one meaning?

        Words elsewhere in the message may be about another site, so they never support a time. They can only
        add a question, when the rest of the sentence is vague ("later").
        """
        p, quote = record.proposal, tidy(record.proposal.quote)
        message, site = tidy(record.message), record.proposal.site_text
        if p.change_type in ("capacity_reduced", "staff_reduced"):
            quote, message = fractions_as_words(quote), fractions_as_words(message)
        sentence = next((s for s in re.split(r"(?<![ap]\.m)(?<=[.!?\n])\s+", message) if quote in s), quote)
        in_quote = times.find_times(quote, record.now)
        given = [t for t in (p.start_time, p.end_time) if t]
        if times.OTHER_DAY.search(quote):
            return [Question("time", f"Oasis plans today only. Does the change at {site} affect today, and when?")]
        used = []
        for value in given:
            hits = [m for m in in_quote if value in m.options]
            if not hits:
                return [Question("time", f"The quote for {site} does not give the time {value}. "
                                         f"When does the change at {site} start and end?")]
            used.append(hits[0])
        for m in used:
            if len(m.options) > 1:
                return [Question("time", f"Does “{m.text}” for {site} mean {' or '.join(m.options)}?")]
            if m.approximate:
                return [Question("time", f"“{m.text}” for {site} sounds approximate. What exact time should be used?")]
        ends = [m for m in in_quote if m.role == "end"]
        if ends and not STATE_WORDS.search(quote.replace(p.site_text, "")):
            t = ends[0].options[0]
            return [Question("time", f"Is {site} open until {t}, or closed until {t}?")]
        if not given:
            if in_quote:
                return [Question("time", f"The message mentions {in_quote[0].text} for {site}. "
                                         "Is that when the change starts or ends?")]
            if times.VAGUE.search(sentence):
                return [Question("time", f"“{times.VAGUE.search(sentence).group(0)}” is not exact. "
                                         f"What time does the change at {site} start and end?")]
            if not (times.NOW_WORDS.search(quote) or times.ALL_DAY.search(quote)):
                return [Question("time", f"When does the change at {site} start, and when does it end?")]
        says_open = re.search(r"open|back", quote, re.I)
        if (p.change_type in ("closed", "capacity_reduced", "staff_reduced") and p.start_time
                and not p.end_time and used[0].role == "end" and not says_open):
            return [Question("time", f"Does the change at {site} start at {p.start_time}, or last until {p.start_time}?")]
        if (p.change_type == "closed" and p.end_time and not p.start_time
                and used[-1].role == "start" and not says_open):
            return [Question("time", f"Does {site} close at {p.end_time}, or stay closed until {p.end_time}?")]
        return []

    @staticmethod
    def _bad_time(p):
        """The first time that is not a real HH:MM, or None."""
        return next((t for t in (p.start_time, p.end_time)
                     if t and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t)), None)

    def span(self, record):
        """(start, end) in minutes. For new hours, the open window."""
        p, row = record.proposal, self.rows[record.site_id]
        start, end = times.minutes(record.now), DAY_END
        if p.change_type == "hours_changed" and row["weekday_hours"]:
            start, end = (times.minutes(t) for t in row["weekday_hours"])
        return (times.minutes(p.start_time) if p.start_time else start,
                times.minutes(p.end_time) if p.end_time else end)

    def _conflicts(self, record):
        """Approved updates, or others in the same message, that cannot also be true."""
        kind, (start, end) = record.proposal.change_type, self.span(record)
        same = [r for r in self.records if r is not record and r.site_id == record.site_id
                and r.proposal.change_type and not self._bad_time(r.proposal) and (r.status == "approved" or (
                    r.status == "pending" and r.message == record.message))]
        clashes = []
        for other in same:
            o_kind, (o_start, o_end) = other.proposal.change_type, self.span(other)
            sibling = other.status == "pending"
            for later in same:  # a later approved reopening ends an earlier closure
                if later.proposal.change_type == "reopened" and later.id > other.id and o_kind != "reopened":
                    o_end = min(o_end, self.span(later)[0])
            if "reopened" in (kind, o_kind):
                clash = sibling and (kind == o_kind or start == o_start)
            elif start >= o_end or o_start >= end:
                clash = False
            elif kind == o_kind:
                clash = True
            elif o_kind == "closed":
                clash = True  # already closed, yet described as running
            else:
                clash = sibling and "closed" in (kind, o_kind) and "hours_changed" in (kind, o_kind)
            if clash:
                clashes.append(other)
        return clashes, same

    def _check_conflict(self, record):
        clashes, same = self._conflicts(record)
        site = self.name(record.site_id)
        if record.proposal.change_type == "reopened" and not any(
                r.proposal.change_type != "reopened" for r in same):
            return [Question("conflict", f"{site} has no approved closure or reduction to reopen from. "
                                         "Is this the right site?")]
        if not clashes or record.replaces_earlier:
            return []
        other = clashes[-1]
        where = "approved earlier" if other.status == "approved" else "in the same message"
        return [Question("conflict", f"This conflicts with update {other.id} {where}: {self.describe(other)}. "
                                     f"Which one is right for {site}?")]

    # ---------- planner decisions ----------

    def _pending(self, update_id):
        record = self.records[update_id - 1]
        if record.status != "pending":
            raise ValueError(f"Update {update_id} is already {record.status}.")
        return record

    def answer(self, update_id, **fields):
        """The planner fills in or corrects fields; every check then runs again.

        Allowed: site_id, change_type, amount, amount_unit, start_time, end_time,
        quote, replace_earlier.
        """
        record = self._pending(update_id)
        values = record.proposal.model_dump()
        given = dict(fields)
        record.replaces_earlier = given.pop("replace_earlier", record.replaces_earlier)
        if "site_id" in given:
            if given["site_id"] not in self.rows:
                raise ValueError("Unknown site.")
            record.site_id = given["site_id"]
        record.proposal = ProposedUpdate(**{**values, **given})
        record.answered |= {"time" if k in ("start_time", "end_time") else
                            "amount" if k == "amount_unit" else k for k in given}
        self.log("planner_answered", update=update_id, answers=fields,
                 questions=[q.text for q in self.questions(record)])
        return self.questions(record)

    def approve(self, update_id):
        record = self._pending(update_id)
        asks = self.questions(record)
        if record.site_id is None or asks:
            raise NeedsAnswer("; ".join(q.text for q in asks))
        if record.replaces_earlier:
            for other in self._conflicts(record)[0]:
                if other.status == "approved":
                    other.status = "superseded"
                    self.log("superseded", update=other.id, by=update_id)
        record.status = "approved"
        self.log("approved", update=update_id, fact=self.describe(record))

    def reject(self, update_id, reason=""):
        self._pending(update_id).status = "rejected"
        self.log("rejected", update=update_id, reason=reason)

    def describe(self, record):
        p = record.proposal
        site = self.name(record.site_id) if record.site_id else p.site_text
        change = (p.change_type or "unknown change").replace("_", " ")
        amount = f" ({p.amount:g} {p.amount_unit.replace('_', ' ')})" if p.amount is not None and p.amount_unit else ""
        if p.change_type == "hours_changed":
            return f"{site}: open {p.start_time or 'usual opening'} to {p.end_time or 'usual closing'}"
        if p.change_type == "reopened":
            return f"{site}: reopened from {p.start_time or record.now}"
        return f"{site}: {change}{amount} from {p.start_time or record.now} to {p.end_time or 'end of day'}"

    # ---------- approved facts to site data to plan ----------

    def sites(self):
        """Site data after approved updates only, applied in order."""
        result = []
        for row in self.rows.values():
            usual, factor = row["open_blocks"], {}
            blocks = set(usual)
            for r in self.records:
                if r.status != "approved" or r.site_id != row["id"]:
                    continue
                kind, (start, end) = r.proposal.change_type, self.span(r)
                touched = times.blocks_touched(start, end)
                if kind == "closed":
                    blocks -= set(touched)
                elif kind == "hours_changed":
                    blocks = set(open_blocks((times.clock(start), times.clock(end))))
                elif kind == "reopened":
                    back = {b for b in usual if BLOCKS[b][0] * 60 >= start}
                    blocks |= back
                    factor = {b: f for b, f in factor.items() if b not in back}
                else:
                    for b in touched:
                        factor[b] = min(factor.get(b, 1), self.factor(r))
            result.append(Site(row["id"], row["lat"], row["lon"], self.capacity[row["category"]],
                               self.staff[row["category"]], [b for b in BLOCKS if b in blocks], factor))
        return result

    def replan(self, old_plan, tracts, scenarios, limits, change_limit):
        """Re-plan from approved facts. Returns the plan and what changed."""
        setup = Setup(tracts, self.sites(), scenarios, times.remaining_blocks(self.now),
                      change_limit=change_limit, **limits)
        plan = solve(setup.tracts, setup.sites, setup.scenarios, setup.blocks, setup.max_sites,
                     setup.total_staff, setup.alpha, setup.distance_limit, set(old_plan), change_limit)
        result = {"status": plan.status}
        if plan.active is not None:
            result.update(
                active=sorted(plan.active), opened=sorted(plan.active - set(old_plan)),
                closed_by_choice=sorted(plan.changed - plan.active),
                forced_closed=sorted(plan.forced_closed), changes_used=len(plan.changed),
                expected=score_plan(plan.active, setup, scenarios[0]),
                without_replanning=score_plan(set(old_plan) - forced_closed(setup), setup, scenarios[0]))
        self.log("replanned", **{k: v for k, v in result.items() if k != "active"})
        return result
