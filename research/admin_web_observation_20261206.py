"""Check one deployed Web invocation against its initial healthy sample."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def same_healthy_invocation(baseline, current):
    identity = ("MainPID", "InvocationID", "ExecMainStartTimestampMonotonic")
    return (
        baseline.get("ActiveState") == current.get("ActiveState") == "active"
        and baseline.get("SubState") == current.get("SubState") == "running"
        and all(
            baseline.get(field) not in (None, "", "0")
            and baseline[field] == current.get(field)
            for field in identity
        )
        and baseline.get("NRestarts", "").isdigit()
        and baseline["NRestarts"] == current.get("NRestarts")
    )


if __name__ == "__main__":
    import unittest

    class InvocationCases(unittest.TestCase):
        def setUp(self):
            self.healthy = {
                "ActiveState": "active",
                "SubState": "running",
                "MainPID": "1234",
                "InvocationID": "deployment-invocation",
                "ExecMainStartTimestampMonotonic": "97000000",
                "NRestarts": "15",
            }

        def test_existing_restart_history_is_allowed(self):
            self.assertTrue(same_healthy_invocation(self.healthy, self.healthy.copy()))

        def test_restart_increment_without_other_reported_changes_is_rejected(self):
            current = dict(self.healthy, NRestarts="16")
            self.assertFalse(same_healthy_invocation(self.healthy, current))

        def test_reused_pid_is_rejected_when_invocation_or_start_has_changed(self):
            for field in ("InvocationID", "ExecMainStartTimestampMonotonic"):
                with self.subTest(field=field):
                    current = dict(self.healthy, **{field: "7777"})
                    self.assertFalse(same_healthy_invocation(self.healthy, current))

        def test_missing_counter_is_not_treated_as_zero(self):
            current = self.healthy.copy()
            del current["NRestarts"]
            self.assertFalse(same_healthy_invocation(current, current))

    unittest.main()
