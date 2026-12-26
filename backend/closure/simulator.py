"""Independent, append-only M1 receiver. No network, no DB, no duplicate suppression."""

import fcntl
import json
import os
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import rfc8785


class Receiver:
    """The journal is deliberately separate from the recoverable business store.

    Every call appends a different row, including repeated deliveries of one
    action. A torn record is an error, never proof that delivery did not occur.
    """

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.path = self.directory / "deliveries.jsonl"

    @staticmethod
    def evidence(record):
        return {
            "kind": "receipt",
            "id": record["id"],
            "version": 1,
            "sha256": sha256(rfc8785.dumps(record)).hexdigest(),
        }

    def receive(self, intent_id: str, attempt_id: str, digest: str, action=None, content=None):
        record = {
            "id": str(uuid4()),
            "intent_id": intent_id,
            "attempt_id": attempt_id,
            "action_digest": digest,
            "outcome": "confirmed",
        }
        if action is not None:
            material = action["params"]["artifact_version"]
            if not isinstance(content, bytes) or sha256(content).hexdigest() != material["sha256"]:
                raise ValueError("Copy does not match the approved artifact")
            record.update(slot=action["target"]["slot"], sha256=material["sha256"])
            # The approved slot is inert metadata, never a caller-supplied path.
            path = self.directory / (record["id"] + ".copy")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
        raw = rfc8785.dumps(record) + b"\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "ab") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            file.write(raw)
            file.flush()
            os.fsync(file.fileno())
        parent = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        return self.evidence(record)

    def copy_bytes(self, receipt):
        ident = str(UUID(receipt["id"]))
        matching = [
            row for row in self.records(None) if row["id"] == ident and self.evidence(row) == receipt
        ]
        if len(matching) != 1:
            raise ValueError("Unrecognized receipt")
        fd = os.open(self.directory / (ident + ".copy"), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as source:
            result = source.read()
        if matching[0].get("sha256") != sha256(result).hexdigest():
            raise ValueError("Receiver copy corrupted")
        return result

    def records(self, intent_id):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return []
        records = []
        with os.fdopen(fd, "rb") as file:
            fcntl.flock(file, fcntl.LOCK_SH)
            for line in file:
                if not line.endswith(b"\n"):
                    raise OSError("Delivery ledger contains an incomplete record")
                record = json.loads(line)
                if intent_id is None or record["intent_id"] == intent_id:
                    records.append(record)
        return records

    def receipts(self, intent_id):
        return [self.evidence(item) for item in self.records(intent_id)]

    def verify(self, receipt, intent_id, attempt_id, digest):
        return any(
            item["attempt_id"] == attempt_id
            and item["action_digest"] == digest
            and self.evidence(item) == receipt
            for item in self.records(intent_id)
        )
