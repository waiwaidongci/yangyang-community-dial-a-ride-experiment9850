"""Shift-level stop decisions through the real dispatch action."""
import json
import time
import unittest

from service.application import Application
from service.errors import ServiceError
from service.domain import strategy
from tests import FIXTURE_DIRECTORY
from tests.test_operator import OperatorSetup


class ShiftStopTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()

    def decide(self, receipt, caller, at, **extra):
        data = {'scope': self.request['scope'], 'at': at, 'receipt': receipt,
                'depot': 'linden', 'caller': caller, 'party': 2,
                'remaining_seconds': 60, **extra}
        return self.invoke('decide', data)

    def label(self, receipt, event, at, received, label):
        return self.invoke('feedback', {'receipt': receipt, 'event': event, 'at': at,
                                        'received': received, 'label': label})

    def test_late_overruns_flip_the_short_question_only_once_they_arrive(self):
        # Twelve calls: eight book, four overruns.  The overrun receipts are
        # late, so start by dispatching the eight bookings and one of the four.
        for index in range(8):
            self.decide(f'call-b{index}', f'caller-b{index}', 120 + index)
            self.label(f'call-b{index}', f'receipt-b{index}', 120 + index,
                       120 + index, 'ride_reserved')
        for index in range(4):
            self.decide(f'call-o{index}', f'caller-o{index}', 130 + index)
        self.label('call-o0', 'receipt-o0', 130, 130, 'call_overrun')
        # 8 bookings + 1 overrun, 3 still in flight: short question continues.
        first = self.decide('next-1', 'next-caller', 140)
        self.assertEqual(first['selected'], 'short-question')
        self.assertIn(first['review'], ('decided',))
        self.assertEqual(first['stop']['verdict'], 'continue')
        # The remaining overrun receipts arrive; 4 of 12 is exactly one third.
        for index in (1, 2, 3):
            self.label(f'call-o{index}', f'receipt-o{index}', 130 + index,
                       135 + index, 'call_overrun')
        second = self.decide('next-2', 'another-caller', 150)
        self.assertEqual(second['selected'], 'manual-question')
        self.assertEqual(second['stop']['verdict'], 'stop')
        self.assertEqual(second['review'], 'stopped')

    def test_receipt_reads_back_the_question_and_the_verdict_of_that_moment(self):
        self.decide('call-1', 'caller-1', 120)
        self.label('call-1', 'feedback-1', 120, 120, 'call_overrun')
        self.decide('next-1', 'caller-2', 130)
        read = self.invoke('read-decision-receipt', {'receipt': 'next-1'})['receipt']
        self.assertEqual(read['selected'], 'manual-question')
        self.assertEqual(read['stop']['verdict'], 'stop')
        self.assertEqual(read['review'], 'stopped')

    def test_pending_review_serves_the_original_question(self):
        # Two bookings and three overruns received, seven receipts still out:
        # both conclusions remain possible, so the receipt is marked for review
        # and the caller gets the original question.
        for index in range(2):
            self.decide(f's{index}', f'success-{index}', 120 + index, party=1)
            self.label(f's{index}', f'sf{index}', 120 + index, 120 + index, 'ride_reserved')
        for index in range(3):
            self.decide(f'f{index}', f'failure-{index}', 123 + index, party=1)
            self.label(f'f{index}', f'ff{index}', 123 + index, 123 + index, 'call_overrun')
        for index in range(7):
            self.decide(f'p{index}', f'pending-{index}', 126 + index, party=1)
        decision = self.decide('review-1', 'reviewer-caller', 140, party=1)
        self.assertEqual(decision['review'], 'pending_review')
        self.assertEqual(decision['selected'], 'manual-question')
        self.assertEqual(decision['stop']['verdict'], 'pending_review')
        self.assertEqual(decision['results'][0]['reason'], 'shift_pending_review')


class DispatchLatency(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()

    def test_thirty_dispatches_stay_under_200ms_p95(self):
        timings = []
        for index in range(30):
            started = time.perf_counter()
            self.invoke('decide', {'scope': self.request['scope'], 'at': 111 + index,
                                   'receipt': f'latency-{index}', 'depot': 'linden',
                                   'caller': f'latency-caller-{index}', 'party': 2,
                                   'remaining_seconds': 60})
            timings.append((time.perf_counter() - started) * 1000)
        timings.sort()
        p95 = timings[min(len(timings) - 1, int(round(0.95 * (len(timings) - 1))))]
        self.assertLess(p95, 200)
