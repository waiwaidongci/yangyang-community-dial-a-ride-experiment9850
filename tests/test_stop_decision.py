import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import strategy, workflow
from service.domain.stop_decision import verdict, review_state
from tests import FIXTURE_DIRECTORY


class VerdictUnit(unittest.TestCase):
    def test_shift_with_eight_bookings_and_four_late_overruns(self):
        # 8 bookings received, 4 calls whose result is still in flight.
        before = verdict(8, 0, 4)
        self.assertEqual((before['verdict'], before['serve_treatment']), ('continue', True))
        # The four overrun receipts arrive: 4 of 12 is exactly one third.
        after = verdict(8, 4, 0)
        self.assertEqual((after['verdict'], after['serve_treatment']), ('stop', False))

    def test_missing_receipts_can_already_settle_a_stop(self):
        # 6 failures out of 12 with 2 still missing already reaches one third.
        state = verdict(4, 6, 2)
        self.assertEqual((state['verdict'], state['settled']), ('stop', True))

    def test_stop_does_not_wait_for_receipts_that_can_only_worsen(self):
        state = verdict(0, 12, 0)
        self.assertEqual(state['verdict'], 'stop')

    def test_two_possible_conclusions_go_to_review(self):
        # 3 failures in 5 received would stop, but 7 missing could dilute 12.
        state = verdict(2, 3, 7)
        self.assertEqual((state['verdict'], state['settled'], state['serve_treatment']),
                         ('pending_review', False, False))
        self.assertEqual(review_state(state), 'pending_review')

    def test_continue_when_received_ratio_below_one_third(self):
        state = verdict(8, 3, 1)
        self.assertEqual((state['verdict'], state['serve_treatment']), ('continue', True))

    def test_minimum_keeps_fresh_shift_from_tripping(self):
        # Two failures is below min_sample: a stop may not be declared yet,
        # but the received ratio also rules out a confident continue.
        self.assertEqual(verdict(0, 2, 0, minimum=3)['verdict'], 'pending_review')
        self.assertEqual(verdict(0, 3, 0, minimum=3)['verdict'], 'stop')
        # With no calls at all the shift simply continues.
        self.assertEqual(verdict(0, 0, 0, minimum=3)['verdict'], 'continue')
