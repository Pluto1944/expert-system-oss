#!/usr/bin/env python3
"""Submit, review, and restore context-only expert experience."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
EXPERTS = ("gpu-communication", "megatron-parallelism")
ENTRY_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,79}")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_once(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as temporary:
        temporary.write((json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode())
        temporary.flush()
        path.hardlink_to(temporary.name)


def submit(directory, args):
    report = args.report.resolve()
    if not report.is_relative_to(ROOT) or not report.is_file():
        raise ValueError("The completed report must be a file in expert-system")
    lesson = args.lesson.strip()
    if not lesson:
        raise ValueError("A reusable lesson is required")
    record = {
        "id": args.id,
        "expert_id": args.expert,
        "authority": "context_only",
        "lesson": lesson,
        "report": str(report.relative_to(ROOT)),
        "report_sha256": digest(report.read_bytes()),
    }
    write_once(directory / "candidates" / f"{args.id}.json", record)
    return record


def approve(directory, args):
    raw = (directory / "candidates" / f"{args.id}.json").read_bytes()
    if digest(raw) != args.candidate_sha256:
        raise ValueError("Candidate differs from the reviewed version")
    note = args.review_note.strip()
    if not note:
        raise ValueError("A review note is required")
    record = json.loads(raw)
    if (record["id"], record["expert_id"], record["authority"]) != (
        args.id, args.expert, "context_only"
    ):
        raise ValueError("Candidate identity or authority mismatch")
    report = (ROOT / record["report"]).resolve()
    if not report.is_relative_to(ROOT) or digest(report.read_bytes()) != record["report_sha256"]:
        raise ValueError("Report differs from the version submitted for review")
    record["candidate_sha256"] = args.candidate_sha256
    record["review_note"] = note
    write_once(directory / "long-term" / f"{args.id}.json", record)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("expert", choices=EXPERTS)
    commands = parser.add_subparsers(dest="command", required=True)
    candidate = commands.add_parser("submit")
    candidate.add_argument("id")
    candidate.add_argument("--report", type=Path, required=True)
    candidate.add_argument("--lesson", required=True)
    review = commands.add_parser("approve")
    review.add_argument("id")
    review.add_argument("--candidate-sha256", required=True)
    review.add_argument("--review-note", required=True)
    commands.add_parser("restore")
    args = parser.parse_args()
    if args.command != "restore" and not ENTRY_ID.fullmatch(args.id):
        parser.error("Use a lowercase identifier of up to 80 characters")
    directory = ROOT / "experts" / args.expert / "memory"
    try:
        if args.command == "submit":
            output = submit(directory, args)
        elif args.command == "approve":
            output = approve(directory, args)
        else:
            output = [
                json.loads(path.read_text())
                for path in sorted((directory / "long-term").glob("*.json"))
            ]
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
