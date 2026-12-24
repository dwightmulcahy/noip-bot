import unittest

from scheduling import learned_check_delay


class LearnedCheckDelayTests(unittest.TestCase):
    def test_targets_the_day_confirm_becomes_available(self):
        self.assertEqual(learned_check_delay(30, 6), 24)

    def test_inside_window_retries_daily(self):
        self.assertEqual(learned_check_delay(6, 6), 1)
        self.assertEqual(learned_check_delay(3, 6), 1)

    def test_tiny_window_keeps_a_two_day_safety_margin(self):
        self.assertEqual(learned_check_delay(30, 1), 28)


if __name__ == "__main__":
    unittest.main()
