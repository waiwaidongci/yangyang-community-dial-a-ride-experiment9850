from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import listening, workflow
from service.errors import ServiceError


def request(name, shift, successes, failures, pending, volumes, deadline=100, budget=50, minimum=1):
    return {'request': name, 'shift': shift, 'deadline': deadline, 'budget': budget,
            'counts': {'successes': successes, 'failures': failures},
            'pending': pending, 'volumes': volumes, 'minimum': minimum}


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.a = listening.normalise_request(request(
            'ra', 'sa', 2, 3, ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7'],
            [{'volume': 'v1', 'calls': ['a1', 'a2', 'a3'], 'minutes': 10, 'cost': 5},
             {'volume': 'v2', 'calls': ['a4', 'a5', 'a6'], 'minutes': 10, 'cost': 5},
             {'volume': 'v3', 'calls': ['a7'], 'minutes': 10, 'cost': 5}]))

    def test_hearing_five_of_seven_pending_calls_settles_for_any_outcome(self):
        self.assertEqual(listening.required_coverage(self.a), 5)

    def test_plan_covers_enough_and_respects_deadline_and_budget(self):
        plan = listening.best_plan([self.a], at=0)
        self.assertEqual([v['volume'] for v in plan['volumes']], ['v1', 'v2'])
        self.assertEqual(plan['max_settle_at'], 20)
        self.assertEqual(plan['total_cost'], 10)

    def test_shared_volume_payer_is_fixed_up_front(self):
        b = listening.normalise_request(request(
            'rb', 'sb', 2, 3, ['a4', 'a5', 'a6', 'a7', 'b1'],
            [{'volume': 'v2', 'calls': ['a4', 'a5', 'a6'], 'minutes': 10, 'cost': 5},
             {'volume': 'v4', 'calls': ['a7', 'b1'], 'minutes': 5, 'cost': 4}]))
        plan = listening.best_plan([self.a, b], at=0)
        self.assertIsNotNone(plan)
        for entry in plan['volumes']:
            self.assertIn(entry['payer'], ('sa', 'sb'))
        self.assertEqual(set(plan['charges']), {'sa', 'sb'} | set(plan['charges']))

    def test_infeasible_deadline_returns_no_plan(self):
        tight = {**self.a, 'deadline': 5}
        self.assertIsNone(listening.best_plan([tight], at=0))

    def test_receipts_already_settled_need_no_volume(self):
        settled = listening.normalise_request(request('rb', 'sb', 8, 4, [], [])) if False else None
        base = listening.normalise_request(request(
            'rb', 'sb', 8, 4, [], [{'volume': 'v9', 'calls': ['z'], 'minutes': 1, 'cost': 1}]))
        plan = listening.best_plan([base], at=3)
        self.assertEqual(plan['volumes'], [])
        self.assertEqual((plan['max_settle_at'], plan['total_cost']), (3, 0))


class PlannerRequirements(unittest.TestCase):
    def request(self, name, shift, successes, failures, pending, volumes,
                deadline=100, budget=100):
        return listening.normalise_request(request(name, shift, successes, failures,
                                                   pending, volumes, deadline, budget))

    def test_dominance_keeps_the_earlier_plan(self):
        # Same coverage: fast=5min/50, cheap=20min/5.  Neither dominates on both
        # axes, so the service picks the earlier handover.
        chooser = self.request('ra', 'sa', 2, 3, ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7'], [
            {'volume': 'fast', 'calls': ['a1', 'a2', 'a3', 'a4', 'a5'], 'minutes': 5, 'cost': 50},
            {'volume': 'cheap', 'calls': ['a1', 'a2', 'a3', 'a4', 'a5'], 'minutes': 20, 'cost': 5}])
        plan = listening.best_plan([chooser], at=0)
        self.assertEqual([v['volume'] for v in plan['volumes']], ['fast'])

    def test_cheaper_plan_wins_when_it_is_no_later(self):
        chooser = self.request('ra', 'sa', 2, 3, ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7'], [
            {'volume': 'pricey', 'calls': ['a1', 'a2', 'a3', 'a4', 'a5'], 'minutes': 10, 'cost': 40},
            {'volume': 'cheap', 'calls': ['a1', 'a2', 'a3', 'a4', 'a5'], 'minutes': 10, 'cost': 5}])
        plan = listening.best_plan([chooser], at=0)
        self.assertEqual([v['volume'] for v in plan['volumes']], ['cheap'])

    def test_total_time_is_the_sum_of_serially_heard_volumes(self):
        a = self.request('ra', 'sa', 2, 3, ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7'], [
            {'volume': 'sa1', 'calls': ['a1', 'a2', 'a3'], 'minutes': 10, 'cost': 5},
            {'volume': 'sa2', 'calls': ['a4', 'a5', 'a6'], 'minutes': 10, 'cost': 5}])
        b = self.request('rb', 'sb', 2, 3, ['b1', 'b2', 'b3', 'b4', 'b5', 'b6', 'b7'], [
            {'volume': 'sb1', 'calls': ['b1', 'b2', 'b3', 'b4', 'b5'], 'minutes': 4, 'cost': 3}])
        plan = listening.best_plan([a, b], at=0)
        # One headset: 10 + 10 + 4 minutes before both shifts are settled.
        self.assertEqual(plan['max_settle_at'], 24)
        self.assertEqual({entry['payer'] for entry in plan['volumes']}, {'sa', 'sb'})

    def test_a_volume_shared_by_both_shifts_is_heard_once(self):
        shared = {'volume': 'shared', 'calls': ['c1', 'c2', 'c3', 'c4', 'c5'], 'minutes': 8, 'cost': 6}
        a = self.request('ra', 'sa', 2, 3, ['c1', 'c2', 'c3', 'c4', 'c5', 'a6', 'a7'], [shared])
        # Shift B needs c1..c5 and gets them from the same volume.
        b = self.request('rb', 'sb', 8, 0, ['c1', 'c2', 'c3', 'c4', 'c5'], [shared])
        plan = listening.best_plan([a, b], at=0)
        self.assertEqual([v['volume'] for v in plan['volumes']], ['shared'])
        self.assertEqual(plan['total_cost'], 6)
        self.assertEqual(len(set(plan['charges'])), 1)

    def test_deadline_is_inclusive(self):
        exact = self.request('ra', 'sa', 2, 3, ['a1', 'a2', 'a3', 'a4', 'a5', 'a6', 'a7'], [
            {'volume': 'v1', 'calls': ['a1', 'a2', 'a3'], 'minutes': 5, 'cost': 5},
            {'volume': 'v2', 'calls': ['a4', 'a5', 'a6'], 'minutes': 5, 'cost': 5}], deadline=10)
        self.assertIsNotNone(listening.best_plan([exact], at=0))
        tight = {**exact, 'deadline': 9}
        self.assertIsNone(listening.best_plan([tight], at=0))


class ListeningServiceTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / 'listen.db', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def call(self, action, data):
        return self.app.dispatch(action, data)[0]

    def base(self, name='ra', shift='sa', successes=2, failures=3, deadline=100, budget=50):
        pending = [f'{shift[1]}c{i}' for i in range(1, 8)]
        return {'request': name, 'shift': shift, 'deadline': deadline, 'budget': budget,
                'at': 0, 'counts': {'successes': successes, 'failures': failures},
                'pending': pending,
                'volumes': [{'volume': f'{name}-v1', 'calls': pending[:3], 'minutes': 10, 'cost': 5},
                            {'volume': f'{name}-v2', 'calls': pending[3:6], 'minutes': 10, 'cost': 5},
                            {'volume': f'{name}-v3', 'calls': pending[6:], 'minutes': 10, 'cost': 5}]}

    def test_accepting_issues_planned_tickets_and_start_charges_once(self):
        accepted = self.call('apply-listening-request', self.base())
        self.assertTrue(accepted['accepted'])
        tickets = {t['volume']: t for t in accepted['tickets']}
        self.assertEqual(tickets['ra-v1']['status'], 'planned')
        started = self.call('start-listening-volume', {'ticket': 'ra-v1', 'at': 1})
        self.assertTrue(started['charged'])
        self.assertEqual(started['ticket']['charged'], 5)
        retry = self.call('start-listening-volume', {'ticket': 'ra-v1', 'at': 2})
        self.assertFalse(retry['charged'])
        self.assertTrue(retry['reused'])
        self.assertEqual(retry['ticket']['charged'], 5)

    def test_started_ticket_keeps_charge_when_receipts_arrive_later(self):
        self.call('apply-listening-request', self.base())
        self.call('start-listening-volume', {'ticket': 'ra-v1', 'at': 1})
        self.call('update-listening-receipts', {'request': 'ra', 'at': 5,
                                                'counts': {'successes': 8, 'failures': 4}, 'pending': []})
        ticket = self.call('read-listening-schedule', {'ticket': 'ra-v1'})['ticket']
        self.assertEqual((ticket['payer'], ticket['charged'], ticket['status']), ('sa', 5, 'started'))

    def test_unneeded_volume_is_waived_without_charge(self):
        accepted = self.call('apply-listening-request', self.base())
        names = [entry['volume'] for entry in accepted['plan']['volumes']]
        self.call('start-listening-volume', {'ticket': names[0], 'at': 1})
        self.call('update-listening-receipts', {'request': 'ra', 'at': 5,
                                                'counts': {'successes': 8, 'failures': 4}, 'pending': []})
        ticket = self.call('read-listening-schedule', {'ticket': names[1]})['ticket']
        self.assertEqual((ticket['status'], ticket['charged']), ('waived', 0))
        started = self.call('start-listening-volume', {'ticket': names[1], 'at': 6})
        self.assertTrue(started['waived'])
        self.assertFalse(started['charged'])
        self.assertEqual(started['ticket']['charged'], 0)

    def test_second_shift_is_accepted_when_both_can_be_honoured(self):
        self.call('apply-listening-request', self.base('ra', 'sa'))
        second = self.call('apply-listening-request', self.base('rb', 'sb'))
        self.assertTrue(second['accepted'])
        self.assertEqual({t['payer'] for t in second['tickets']}, {'sa', 'sb'})

    def test_application_is_rejected_when_promise_cannot_be_kept(self):
        self.call('apply-listening-request', self.base('ra', 'sa', deadline=100, budget=50))
        impossible = self.base('rb', 'sb', deadline=5)
        with self.assertRaises(ServiceError) as raised:
            self.call('apply-listening-request', impossible)
        self.assertEqual(raised.exception.code, 'listening_unavailable')
        # The refusal commits nothing, so the accepted shift keeps its promise.
        with self.assertRaises(ServiceError):
            self.call('read-listening-schedule', {'request': 'rb'})

    def test_recording_results_move_calls_out_of_pending(self):
        self.call('apply-listening-request', self.base())
        self.call('start-listening-volume', {'ticket': 'ra-v1', 'at': 1})
        result = self.call('record-listening-result', {'ticket': 'ra-v1', 'at': 11, 'results': [
            {'call': 'ac1', 'abnormal': True}, {'call': 'ac2', 'abnormal': True},
            {'call': 'ac3', 'abnormal': True}]})
        self.assertFalse(result['reused'])
        view = self.call('read-listening-schedule', {'request': 'ra'})
        self.assertEqual((view['successes'], view['failures']), (2, 6))
        self.assertEqual(len(view['pending']), 4)

    def test_receipts_settling_first_waive_the_volume_and_charge_nothing(self):
        accepted = self.call('apply-listening-request', self.base())
        target = accepted['plan']['volumes'][0]['volume']
        # Every receipt arrives before playback, so both shifts are decided.
        self.call('update-listening-receipts', {'request': 'ra', 'at': 5,
                                                'counts': {'successes': 8, 'failures': 4},
                                                'pending': []})
        started = self.call('start-listening-volume', {'ticket': target, 'at': 6})
        self.assertTrue(started['waived'])
        self.assertFalse(started['charged'])
        self.assertEqual((started['ticket']['status'], started['ticket']['charged']),
                         ('waived', 0))

    def test_started_ticket_reads_back_payer_and_amount_after_resumption(self):
        accepted = self.call('apply-listening-request', self.base())
        volume = accepted['plan']['volumes'][0]['volume']
        self.call('start-listening-volume', {'ticket': volume, 'at': 1})
        # A replay of the same start must not charge again.
        again = self.call('start-listening-volume', {'ticket': volume, 'at': 2})
        self.assertTrue(again['reused'])
        self.assertFalse(again['charged'])
        # Even after every receipt is in and the fleet has resumed, the ticket
        # still shows who paid and how much.
        self.call('update-listening-receipts', {'request': 'ra', 'at': 5,
                                                'counts': {'successes': 8, 'failures': 4},
                                                'pending': []})
        ticket = self.call('read-listening-schedule', {'ticket': volume})['ticket']
        self.assertEqual((ticket['payer'], ticket['charged'], ticket['status']),
                         ('sa', 5, 'started'))
