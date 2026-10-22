"""Every word the dashboard shows for a stored code, in one place, so the wording stays consistent.

Terms used throughout: "alert" (one customer whose name matches a designation), "name match" (the score),
"Compliance Officer" or "officer" (the human who decides), "watchlist", "designation".
"""
from datetime import datetime

ALERT_STATUS = {
    "OPEN": "Queued",
    "IN_REVIEW": "Agent reviewing",
    "CLEARED": "Cleared by agent",
    "ESCALATED": "Needs review",
    "AWAITING_SUBMISSION": "Freeze recommended",
    "PENDING_APPROVAL": "Freeze awaiting approval",
    "INFO_REQUESTED": "Information requested",
    "FREEZE_APPROVED": "Frozen",
    "FREEZE_REJECTED": "Freeze rejected",
    "CLEARED_BY_OFFICER": "Cleared by officer",
}

DECISION = {"CLEAR": "Clear", "ESCALATE": "Escalate", "RECOMMEND_FREEZE": "Recommend freeze"}

RUN_STATUS = {
    "STARTING": "Starting",
    "RUNNING": "Running",
    "COMPLETED": "Completed",
    "KILLED": "Stopped by kill switch",
    "FAILED": "Failed",
    "ESCALATED_INTAKE": "Notice unreadable",
    "AWAITING_CONFIRMATION": "Details to confirm",
    "DUPLICATE_NOTICE": "Already processed",
}

# Designation fields the intake check reports as not found in the notice.
EXTRACTED_FIELD = {"primary_name": "name", "aliases": "also known as", "dob": "date of birth",
                   "id_numbers": "ID numbers", "reference": "designation reference"}

ACTOR = {"agent": "Agent", "system": "System", "operator": "Operator", "inbox_watcher": "Inbox watcher",
         "graph": "Graph analysis"}

# Graph findings: a potential relationship for an officer to review, separate from screening alerts.
FINDING_STATUS = {
    "OPEN": "Awaiting review",
    "INFO_REQUESTED": "Information requested",
    "CONFIRMED": "Relationship confirmed",
    "DISMISSED": "Dismissed",
    "ESCALATED": "Escalated for investigation",
}
EVIDENCE_COMPLETENESS = {"complete": "Every link cited", "incomplete": "Some links unverified",
                         "disputed": "A link is disputed"}


def finding_status(code: str | None) -> str:
    return FINDING_STATUS.get(code or "", (code or "-").replace("_", " ").capitalize())

def alert_status(code: str | None) -> str:
    return ALERT_STATUS.get(code or "", (code or "-").replace("_", " ").capitalize())


def decision(code: str | None) -> str:
    return DECISION.get(code or "", "Pending") if code else "Pending"


def run_status(code: str | None) -> str:
    return RUN_STATUS.get(code or "", (code or "-").replace("_", " ").capitalize())


def extracted_fields(codes: list[str]) -> str:
    """e.g. "date of birth, ID numbers"."""
    return ", ".join(EXTRACTED_FIELD.get(c, c) for c in codes)


def actor(name: str | None) -> str:
    return ACTOR.get(name or "", name or "-")


def when(iso: str | None) -> str:
    """Date and local time, e.g. 22 Oct 2026, 14:05."""
    return datetime.fromisoformat(iso).astimezone().strftime("%d %b %Y, %H:%M") if iso else "-"


def clock(iso: str | None) -> str:
    """Local time of day, e.g. 14:05:09."""
    return datetime.fromisoformat(iso).astimezone().strftime("%H:%M:%S") if iso else "-"


def elapsed(t0: str | None, t1: str | None) -> str:
    """Seconds from t0 to t1, e.g. 2.1 s, or "" when either is missing."""
    if not t0 or not t1:
        return ""
    return f"{(datetime.fromisoformat(t1) - datetime.fromisoformat(t0)).total_seconds():.1f} s"


def shown(value) -> str:
    """A stored value for display: blanks read "Not recorded"."""
    return str(value) if value not in (None, "") else "Not recorded"
