"""A source-grounded recap: only sentences already in evidence, each with its citation.

No model writes anything here. Sentences are selected by visible, fixed rules
(decision, commitment, open-question wording), shown in time order with the
channel they came from, and every one resolves to the exact excerpt. When
nothing qualifies the recap says so instead of filling the space.
"""

import re
from datetime import datetime

from . import health, timeline

SECTIONS = (
    ("decisions", "Decisions",
     re.compile(r"\b(decided|agreed|approved|we(?:'ll| will) go with|settled on|signed off|confirmed)\b", re.I)),
    ("actions", "Commitments and next steps",
     re.compile(r"\b(i(?:'ll| will)|we(?:'ll| will)|will (?:send|share|follow|review|prepare|ship|update)|action item|next steps?|follow[- ]?up|to-?do|owner|assigned?|deadline|due)\b", re.I)),
    ("questions", "Open questions and risks",
     re.compile(r"\?|\b(open question|unclear|blocked|blocker|waiting on|risk|concern|not sure)\b", re.I)),
)
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
MIN_WORDS, MAX_CHARS = 3, 260


def sentences(text):
    for part in SENTENCE.split(text):
        part = " ".join(part.split())
        if len(part.split()) >= MIN_WORDS and len(part) <= MAX_CHARS:
            yield part


def recap(store, day, *, agent=False, tz=None):
    start, end = timeline.day_bounds(day, tz)
    # Screen text is left out: Taset cannot tell who wrote words on screen (a colleague, a page, an
    # assistant), so a sentence there is not evidence of the person's own decision or commitment.
    screen = timeline.readings(store, start, end, agent=agent)
    items, truncated = timeline.entries(store, start, end, agent=agent, tz=tz, limit=timeline.MAX_SCAN, full=True,
                                        skip_sources={r["source"] for r in screen})
    result = {"day": day, "events": len(items), "truncated": truncated,
              "channels": {}, "sections": [], "notes": [], "status": "empty"}
    if screen:
        result["notes"].append(f"{len(screen)} screen reading{'s are' if len(screen) != 1 else ' is'} not used here, "
                               "because text on screen may be someone else's words. Ask chat about them instead.")
    for item in items:
        result["channels"][item["channel"]] = result["channels"].get(item["channel"], 0) + 1
    if not items:
        result["message"] = (f"Only screen readings were recorded on {day}." if screen
                             else f"No dated evidence was recorded for {day}.")
        if not agent:
            hidden = timeline.undated_sources(store)
            if hidden:
                result["notes"].append(f"{hidden} source{'s have' if hidden != 1 else ' has'} no recorded time and cannot be placed on a day.")
            if store.setting("capture", "on") != "on":
                result["notes"].append("Imports are paused, so new evidence is not being saved.")
        return result
    seen, found = set(), {key: [] for key, _, _ in SECTIONS}
    for item in items:
        for line in sentences(item["text"]):
            norm = re.sub(r"\W+", " ", line).strip().casefold()
            # A question about an approval is not evidence that approval happened.
            candidates = (SECTIONS[-1],) if "?" in line else SECTIONS
            for key, _, pattern in candidates:
                if pattern.search(line):
                    if (key, norm) in seen:
                        break
                    seen.add((key, norm))
                    found[key].append({"sentence": line, "citation": item["citation"], "time": item["time"],
                                       "channel": item["channel"], "channel_label": item["channel_label"],
                                       "source": item["source"]})
                    break
    result["sections"] = [{"key": key, "title": title, "items": found[key]} for key, title, _ in SECTIONS if found[key]]
    result["status"] = "ok" if result["sections"] else "quiet"
    if not result["sections"]:
        result["message"] = (f"{len(items)} excerpts were recorded on {day}, but none states a decision, "
                             "commitment or open question. Read them in the timeline.")
    if not agent:
        ids = {i["meeting_id"] for i in items if i["meeting_id"]}
        for record in health.captures(store, start, end)["captures"]:
            if record["kind"] == "meeting" and record["id"] in ids and record["warnings"]:
                result["notes"].append(f"{record['app'] or 'Meeting'} capture: " + "; ".join(record["warnings"]))
    if truncated:
        result["notes"].append("The day holds more evidence than was scanned.")
    return result


def clock(stamp):
    return datetime.fromisoformat(stamp).strftime("%H:%M:%S")


def markdown(result):
    """The reviewable follow-up body, its citations and the preparation record."""
    lines = [f"# Follow-up for {result['day']}", "",
             "Prepared only from recorded evidence. Each line names where it was heard or seen "
             "and cites the excerpt. Read and edit it before it goes anywhere.", ""]
    refs, steps = [], []
    for section in result["sections"]:
        lines.append(f"## {section['title']}")
        used = []
        for item in section["items"]:
            lines.append(f"- {item['sentence']} ({item['channel_label']}, {clock(item['time'])}) [{item['citation']}]")
            refs.append(item["citation"])
            used.append(item["citation"])
        lines.append("")
        steps.append({"step": section["title"], "result": "assembled cited sentences", "citations": used})
    if result["notes"]:
        lines.append("## Evidence notes")
        lines.extend(f"- {note}" for note in result["notes"])
        lines.append("")
    return "\n".join(lines).rstrip() + "\n", list(dict.fromkeys(refs)), steps


def prepare(store, day, *, destination="local", tz=None):
    """Stage a follow-up draft for owner approval. Nothing is written until it is approved."""
    from . import workflows

    result = recap(store, day, tz=tz)
    if result["status"] != "ok":
        raise ValueError(result.get("message") or "no evidence for a follow-up")
    return workflows.preview(store, f"Follow-up for {day}", destination=destination,
                             material=markdown(result))
