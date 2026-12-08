"""Adelaide timestamps for people reading FileCat output."""
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


ADELAIDE = ZoneInfo('Australia/Adelaide')


def adelaide_time(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(ADELAIDE)


def display_time(value):
    if not value:
        return ''
    try:
        return adelaide_time(value).strftime('%Y-%m-%d %H:%M:%S %Z')
    except ValueError:
        # Older or externally edited catalogues can have unparseable timestamps.
        return value


def modified_time(ns):
    return datetime.fromtimestamp(ns // 1_000_000_000, ADELAIDE)


class AdelaideLogFormatter(logging.Formatter):
    def __init__(self):
        super().__init__('[%(asctime)s] %(levelname)s: %(message)s')

    def formatTime(self, record, datefmt=None):
        return datetime.fromtimestamp(record.created, ADELAIDE).strftime('%Y-%m-%d %H:%M:%S %Z')


def configure_logging(path, *, console=False):
    handlers = [logging.FileHandler(path, encoding='utf-8')]
    if console:
        handlers.append(logging.StreamHandler())
    formatter = AdelaideLogFormatter()
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=handlers)


def cli_times(record):
    """Localize catalogue timestamps in CLI records without changing classifier output."""
    if isinstance(record, list):
        return [cli_times(item) for item in record]
    if isinstance(record, dict):
        record = record.copy()
        for key in ('started_at', 'finished_at', 'completed_at', 'last_seen_at', 'created_at', 'updated_at', 'resolved_at'):
            if record.get(key):
                try:
                    record[key] = adelaide_time(record[key]).isoformat()
                except ValueError:
                    pass
    return record

