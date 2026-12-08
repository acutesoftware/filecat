import logging
import unittest
from datetime import datetime

from filecat.time_display import AdelaideLogFormatter, cli_times, display_time, modified_time


class AdelaideTimeTests(unittest.TestCase):
    def test_summer_and_winter_offsets(self):
        summer = '2026-12-08T08:01:47+00:00'
        winter = '2026-07-08T08:01:47+00:00'
        self.assertEqual(display_time(summer), '2026-12-08 18:31:47 ACDT')
        self.assertEqual(display_time(winter), '2026-07-08 17:31:47 ACST')
        self.assertEqual(cli_times({'started_at': summer})['started_at'], '2026-12-08T18:31:47+10:30')
        record = logging.LogRecord('filecat', logging.INFO, 'test', 1, 'Started', (), None)
        record.created = datetime.fromisoformat(winter).timestamp()
        self.assertEqual(AdelaideLogFormatter().format(record), '[2026-07-08 17:31:47 ACST] INFO: Started')

    def test_modified_time_just_before_local_midnight(self):
        midnight = datetime.fromisoformat('2026-12-09T00:00:00+10:30')
        ns = int(midnight.timestamp()) * 10**9 - 1
        self.assertEqual(modified_time(ns).isoformat(), '2026-12-08T23:59:59+10:30')

