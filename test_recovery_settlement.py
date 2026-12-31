from pathlib import Path
import unittest


class RecoverySettlement(unittest.TestCase):
    def test_only_regular_dispatch_settles(self):
        workflow = Path(".github/workflows/hourly.yml").read_text(encoding="utf-8")
        step = workflow.split("id: settle", 1)[1].split("env:", 1)[0]
        condition = step.split("if:", 1)[1].strip()
        self.assertEqual(condition, "always() && inputs.recovery_slot == '' && steps.state.outcome == 'success' && steps.reserve.outcome != 'cancelled'")
        for slot, reservation, expected in [
            ("20270101T0845", "skipped", False),
            ("20270101T0845", "success", False),
            ("", "success", True), ("", "cancelled", False),
        ]:
            expression = (condition.replace("always()", "True").replace("&&", "and")
                          .replace("inputs.recovery_slot", repr(slot))
                          .replace("steps.state.outcome", "'success'")
                          .replace("steps.reserve.outcome", repr(reservation)))
            self.assertEqual(eval(expression, {"__builtins__": {}}), expected)
        self.assertEqual(workflow.count("python3 ttbt_settle_checked.py"), 1)
