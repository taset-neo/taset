"""Import Tacet's portable JSON evidence without executing its rule expressions."""

import json


def is_export(value):
    return (
        isinstance(value, dict)
        and all(isinstance(value.get(k), str) for k in ("pack_id", "task", "expert"))
        and all(
            isinstance(value.get(k), list) for k in ("rules", "guardrails", "steps")
        )
    )


def read(data):
    if not is_export(data):
        raise ValueError("select a Tacet Work Map JSON export")
    base = {
        "legacy_pack": data["pack_id"],
        "legacy_task": data["task"],
        "map_version": data.get("version", 0),
    }
    spans = []
    retired = 0
    for section in ("rules", "guardrails"):
        for node in data[section]:
            if (
                not isinstance(node, dict)
                or not isinstance(node.get("id"), str)
                or not isinstance(node.get("title"), str)
            ):
                raise ValueError(f"invalid {section} entry")
            belief = node.get("belief") or {}
            review = node.get("review") or {}
            if not isinstance(belief, dict) or not isinstance(review, dict):
                raise ValueError("invalid belief or review")
            status = belief.get("status", "inferred")
            if status == "retired" or review.get("verdict") == "retired":
                retired += 1
                continue
            if status not in ("inferred", "stated", "confirmed", "contested"):
                raise ValueError("unknown Tacet belief state")
            quote = node.get("quote") or {}
            moment = node.get("screen_moment") or {}
            if not isinstance(quote, dict) or not isinstance(moment, dict):
                raise ValueError("invalid evidence reference")
            label = f"{section}/{node['id']}"
            parts = [f"Tacet {status} {section[:-1]}: {node['title']}"]
            if node.get("when"):
                parts.append("Recorded condition: " + str(node["when"]))
            action = node.get("then", node.get("action"))
            if action:
                parts.append(
                    "Recorded outcome: " + json.dumps(action, ensure_ascii=False)
                )
            if quote.get("text"):
                parts.append("Attributed words: " + str(quote["text"]))
            if node.get("evidence_label"):
                parts.append(str(node["evidence_label"]))
            spans.append(
                {
                    **base,
                    "locator": label,
                    "text": "\n".join(parts),
                    "belief": status,
                    "source_node": node["id"],
                    "attributed_to": quote.get("speaker", data["expert"]),
                    "frame_reference": moment.get("frame_id"),
                    "source_quote": quote.get("text"),
                }
            )
    for step in data["steps"]:
        if (
            not isinstance(step, dict)
            or not isinstance(step.get("name"), str)
            or not isinstance(step.get("id"), str)
        ):
            raise ValueError("invalid Work Map step")
        spans.append(
            {
                **base,
                "locator": "steps/" + step["id"],
                "text": "Recorded step: "
                + step["name"]
                + "\n"
                + str(step.get("description", "")),
            }
        )
    # A later, fully retired export must replace the previous searchable guidance.
    spans.append(
        {
            **base,
            "locator": "map",
            "text": f"Imported Work Map for {data['task']} · version {base['map_version']}. {retired} retired entries excluded.",
        }
    )
    return spans
