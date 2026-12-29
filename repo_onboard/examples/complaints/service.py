from storage import all_records, save_record


def source_channel():
    """Identify this intake channel."""
    return "web"


def record_complaint(message: str, source: str):
    """Prepare the complaint for storage."""
    return save_record({"message": message.strip(), "source": source})


def list_complaints():
    """Retrieve the complaint records from storage."""
    return all_records()
