"""Shorter model input: the events of a change with every repeated path written once.

Before: one object per event, each with the full program and registry path.
After:  program -> registry key or file -> what was done there, in order.
Kept: every event, full paths, original values. Dropped: event number and time.
"""
import re

EVENTS = ('- events: the registry and file events of this change, grouped by the program that made them (Image) and the '
          'registry key or file they changed (Target); "actions" are in order')
NO_TYPE = {11: "FileCreate", 12: "CreateOrDeleteKey", 13: "SetValue"}


def shorten(change):
    programs = []
    for e in change["events"]:
        kind = e.get("EventType")
        if e["event_id"] == 11 or not kind:
            kind = NO_TYPE.get(e["event_id"], "Event")
        target, name = e.get("TargetObject") or e.get("TargetFilename") or "", None
        if kind in ("SetValue", "DeleteValue") and "\\" in target:
            target, name = target.rsplit("\\", 1)
            name = name or "(empty name)"
        action = kind + (f" {name}" if name else "") + (f" = {e['Details']}" if e.get("Details") else "")
        program = next((p for p in programs if p["Image"] == e.get("Image")), None)
        if program is None:
            program = {"Image": e.get("Image"), "changes": []}
            programs.append(program)
        place = next((c for c in program["changes"] if c["Target"] == target), None)
        if place is None:
            place = {"Target": target, "actions": []}
            program["changes"].append(place)
        place["actions"].append(action)
    return {k: programs if k == "events" else v for k, v in change.items()}


def shorten_prompt(template):
    """The same instructions, with the line on "events" describing the new form."""
    text, n = re.subn(r"^- events:[^\n]*", lambda _: EVENTS, template, flags=re.M)
    if n != 1:
        raise ValueError("the prompt has no single line on events")
    return text
