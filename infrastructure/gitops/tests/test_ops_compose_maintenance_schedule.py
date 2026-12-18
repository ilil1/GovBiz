import json
import unittest
from datetime import UTC, datetime

from infrastructure.compose.scripts import ops_compose_maintenance_schedule as schedule


class ScheduleWindowTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)  # Seoul 12:00

    def check(self, rows, *, now=None, minutes=30, pending="0"):
        def query(sql):
            if "COUNT(*)" in sql:
                return pending
            return "\n".join(json.dumps(row) for row in rows)

        return schedule.guard_window(query, now=now or self.now, minutes=minutes)

    def row(self, daily_at, status=None, starts="2026-12-01", ends="2026-12-31"):
        return {"starts_on": starts, "ends_on": ends, "daily_at": daily_at, "today_status": status}

    def test_near_future_and_exact_deadline_are_rejected(self):
        for value in ("12:00:01", "12:30:00"):
            with self.assertRaisesRegex(ValueError, "maintenance window"):
                self.check([self.row(value)])
        self.check([self.row("12:30:01")])

    def test_due_unprocessed_and_pending_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "already due"):
            self.check([self.row("11:55:00")])
        with self.assertRaisesRegex(ValueError, "occurrence"):
            self.check([], pending="1")
        self.check([self.row("11:55:00", "SUBMITTED")])
        self.check([self.row("11:55:00", "BLOCKED")])

    def test_midnight_and_date_bounds(self):
        late = datetime(2026, 12, 10, 14, 50, tzinfo=UTC)  # Seoul 23:50
        with self.assertRaisesRegex(ValueError, "maintenance window"):
            self.check([self.row("00:10:00", "SUBMITTED")], now=late)
        self.check([self.row("00:10:00", "SUBMITTED", ends="2026-12-10")], now=late)

    def test_window_must_be_explicitly_bounded(self):
        for value in (0, 4, 121, True, "30"):
            with self.assertRaisesRegex(ValueError, "between"):
                self.check([], minutes=value)


if __name__ == "__main__":
    unittest.main()
