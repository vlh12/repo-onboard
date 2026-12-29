from uuid import uuid4

records: list[dict[str, str]] = []


def save_record(record: dict[str, str]):
    """Assign a reference ID and store the new complaint."""
    stored = {"id": uuid4().hex, **record}
    records.append(stored)
    return stored


def all_records():
    """Return a snapshot of the in-memory records."""
    return list(records)
