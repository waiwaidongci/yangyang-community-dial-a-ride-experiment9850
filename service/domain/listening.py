"""Schedule the duty room's one headset against two shifts' listening requests.

A fleet that cannot get its callback results before handover applies to the
duty room for permission to listen to recordings.  An application states a
latest answer time (``deadline``) and the money it may spend (``budget``).
Each recording volume lists the call ids it contains, how many minutes it takes
and its fee; one call may appear on several volumes.  The duty room has a
single headset, so volumes are heard one after another, from time ``at``, and
only after a volume has been heard do its calls become known.  Whatever is
heard serves both shifts.

Accepting an application is a promise: with the receipts on hand and every
volume in the plan heard, each accepted shift gets a stop or continue verdict
inside its own deadline and budget, *even if every other receipt never arrives
and whatever the recordings reveal*.  For a shift this means the plan covers
enough of its pending calls that the whole-shift verdict is settled for every
possible outcome of those calls.  :func:`stop_decision.guaranteed` tests it.

Among the arrangements that keep the promise, the one that dominates is kept.
Dominance compares two numbers for the pair of shifts: the latest time by which
both are settled, and the total money spent.  An arrangement that is no later
and no dearer dominates; when time and money still trade off, the service
chooses — here it takes the earliest handover, then the lower bill, which keeps
the choice deterministic and on the Pareto frontier.

Money is charged the moment a volume starts, in full, to the shift that applied
to hear it.  When both shifts use the same volume, the accepting service fixes
the payer up front, so the ticket names who pays before playback.  A demand
that late receipts made unnecessary is waived: not heard, not charged.  Once a
volume has started it keeps its ticket and charge, and the ticket readback
still names the payer after the fleet has resumed, with retries never charging
twice.
"""
from itertools import combinations

from . import stop_decision


class PlanError(ValueError):
    """An application cannot be honoured within its own limits."""


def _nonnegative(value, label):
    if type(value) is not int or value < 0:
        raise PlanError(f'{label} must be a non-negative integer')
    return value


def _volume_item(item):
    if not isinstance(item, dict):
        raise PlanError('Each volume must be an object')
    key = item.get('volume')
    if not isinstance(key, str) or not key:
        raise PlanError('volume must be non-empty text')
    calls = item.get('calls')
    if not isinstance(calls, list) or not 1 <= len(calls) <= 200:
        raise PlanError('volume calls must list 1–200 call ids')
    clean = []
    for call in calls:
        if not isinstance(call, str) or not call:
            raise PlanError('call ids must be non-empty text')
        if call not in clean:
            clean.append(call)
    return {'volume': key, 'calls': clean,
            'minutes': _nonnegative(item.get('minutes'), 'minutes'),
            'cost': _nonnegative(item.get('cost'), 'cost')}


def normalise_request(item):
    """Validate one shift's listening application."""
    if not isinstance(item, dict):
        raise PlanError('Each request must be an object')
    request, shift = item.get('request'), item.get('shift')
    if not isinstance(request, str) or not request:
        raise PlanError('request must be non-empty text')
    if not isinstance(shift, str) or not shift:
        raise PlanError('shift must be non-empty text')
    counts = item.get('counts') or {}
    if not isinstance(counts, dict):
        raise PlanError('counts must be an object')
    pending = item.get('pending') or []
    if not isinstance(pending, list) or any(not isinstance(c, str) or not c for c in pending):
        raise PlanError('pending must be a list of call ids')
    if len(pending) != len(set(pending)):
        raise PlanError('pending must contain unique call ids')
    volumes = item.get('volumes') or []
    if not isinstance(volumes, list) or not volumes:
        raise PlanError('volumes must be a non-empty list')
    clean = [_volume_item(volume) for volume in volumes]
    keys = [volume['volume'] for volume in clean]
    if len(keys) != len(set(keys)):
        raise PlanError('volume ids must be unique within a request')
    minimum = _nonnegative(int(item.get('minimum', 1) or 1), 'minimum') or 1
    return {'request': request, 'shift': shift,
            'deadline': _nonnegative(item.get('deadline'), 'deadline'),
            'budget': _nonnegative(item.get('budget'), 'budget'),
            'successes': _nonnegative(int(counts.get('successes', 0)), 'successes'),
            'failures': _nonnegative(int(counts.get('failures', 0)), 'failures'),
            'pending': list(pending), 'minimum': minimum, 'volumes': clean}


def required_coverage(request):
    """Fewest pending calls to hear for a guaranteed verdict, or ``None``.

    Hearing more calls is not always better: an optimistic continue can turn
    into a pending review once a heard call is a failure.  The search returns
    the smallest count whose every possible outcome is decided; if no count
    works, the shift can never be guaranteed and the application is infeasible.
    """
    successes, failures = request['successes'], request['failures']
    pending = len(request['pending'])
    for covered in range(pending + 1):
        if stop_decision.guaranteed(successes, failures, pending, covered, request['minimum']):
            return covered
    return None


def _catalog(requests):
    """Merge the volume lists of every shift into one deduplicated catalog."""
    catalog = {}
    for request in requests:
        for volume in request['volumes']:
            known = catalog.get(volume['volume'])
            if known is None:
                catalog[volume['volume']] = {**volume, 'owners': [request['shift']]}
                continue
            if (known['minutes'], known['cost'], tuple(known['calls'])) != (
                    volume['minutes'], volume['cost'], tuple(volume['calls'])):
                raise PlanError(f"volume {volume['volume']} is described inconsistently")
            if request['shift'] not in known['owners']:
                known['owners'].append(request['shift'])
    return catalog


def _settled(request, heard):
    """Would this shift be decided whatever the heard calls reveal?"""
    return stop_decision.guaranteed(request['successes'], request['failures'],
                                    len(request['pending']), heard, request['minimum'])


def _evaluate(requests, sequence, at, already_heard, pinned, prior, playing=()):
    """Score one set of volumes to hear; return a feasible plan or ``None``.

    A set keeps the promise when, after hearing every volume in it, each
    shift's verdict is decided for *every* possible outcome of the calls heard
    (with the unheard calls left pending, as if no receipt ever arrives).

    Volumes in ``playing`` are already on the headset: their calls will be
    known, their fees are already committed (so they add no cost here), and the
    remaining volumes cannot start until the last of them ends.  Their calls
    also count toward coverage, because by handover their results are known.
    """
    pinned, prior = pinned or {}, prior or {}
    seen = {request['request']: {call for call in request['pending'] if call in already_heard}
            for request in requests}
    for entry in playing:
        for request in requests:
            seen[request['request']] |= {call for call in entry['calls']
                                         if call in request['pending']}
    clock = max([at] + [entry['end'] for entry in playing])
    entries = []
    for volume in sequence:
        clock += volume['minutes']
        entries.append({'volume': volume['volume'], 'calls': list(volume['calls']),
                        'minutes': volume['minutes'], 'cost': volume['cost'],
                        'start': clock - volume['minutes'], 'end': clock,
                        'owners': sorted(volume['owners'])})
        for request in requests:
            seen[request['request']] |= {call for call in volume['calls']
                                         if call in request['pending']}
    if not all(_settled(request, len(seen[request['request']])) for request in requests):
        return None
    settle = {request['request']: prior.get(request['request'], clock) for request in requests}
    if any(settle[request['request']] > request['deadline'] for request in requests):
        return None
    best = None
    committed = {}
    for entry in playing:
        if entry.get('payer'):
            committed[entry['payer']] = committed.get(entry['payer'], 0) + entry.get('cost', 0)
    for payers in _payer_assignments(entries, requests, pinned):
        charges = dict(committed)
        for entry, payer in zip(entries, payers):
            charges[payer] = charges.get(payer, 0) + entry['cost']
        if any(charges.get(request['shift'], 0) > request['budget'] for request in requests):
            continue
        score = (max(settle.values()), sum(charges.values()),
                 tuple(entry['volume'] for entry in entries), tuple(payers))
        if best is None or score < best[0]:
            best = (score, payers, charges)
    if best is None:
        return None
    score, payers, charges = best
    for entry, payer in zip(entries, payers):
        entry['payer'] = payer
    return {'volumes': entries, 'max_settle_at': score[0], 'total_cost': sum(charges.values()),
            'charges': charges, 'requests': [
                {'request': request['request'], 'shift': request['shift'],
                 'required': required_coverage(request),
                 'covered': len(seen[request['request']]),
                 'settle_at': settle[request['request']],
                 'charged': charges.get(request['shift'], 0),
                 'budget': request['budget'], 'deadline': request['deadline']}
                for request in requests]}


def _payer_assignments(entries, requests, pinned):
    """Assign each volume to one of the shifts that listed it.

    A shared volume is fixed to a payer while the schedule is accepted, so the
    ticket names who pays before playback.  ``pinned`` carries payers already
    fixed for volumes on file; those cannot be reassigned.
    """
    options = []
    for entry in entries:
        fixed = pinned.get(entry['volume'])
        owners = entry['owners'] or [requests[0]['shift']]
        options.append([fixed] if fixed in owners else owners)
    if len(options) > 8:
        return [tuple(option[0] for option in options)]
    def walk(index, chosen):
        if index == len(options):
            yield tuple(chosen)
            return
        for payer in options[index]:
            chosen.append(payer)
            yield from walk(index + 1, chosen)
            chosen.pop()
    return list(walk(0, []))


def best_plan(requests, heard_volumes=(), at=0, pinned=None, prior=None,
              playing=(), exact_limit=12):
    """Return the dominating feasible plan, or ``None`` when none exists.

    ``heard_volumes`` name volumes already heard; their calls are already known
    and their fees already paid, so they add no time or cost.  ``playing`` are
    the volumes on the headset right now, as ``{'volume', 'calls', 'minutes',
    'end'}``; their calls will be known and their fees are committed, and the
    rest of the schedule waits for the last of them to finish.  ``pinned`` maps
    an already-ticketed volume to its fixed payer, and ``prior`` maps a request
    to the settle time already achieved.

    Since the headset is serial and the promise depends only on the set of
    volumes heard, the plan is a subset.  The earliest-and-cheapest subset is
    picked exactly up to ``exact_limit`` volumes, which fits the duty room's
    catalogs; a larger catalog falls back to a greedy search.
    """
    pinned, prior = pinned or {}, prior or {}
    playing = tuple(playing or ())
    if not requests:
        return {'volumes': [], 'max_settle_at': at, 'total_cost': 0,
                'charges': {}, 'requests': []}
    catalog = _catalog(requests)
    heard = set(heard_volumes)
    already_heard = set()
    for key in heard:
        if key in catalog:
            already_heard.update(catalog[key]['calls'])
    candidates = [volume for key, volume in catalog.items()
                  if key not in heard and key not in {item['volume'] for item in playing}]
    if len(candidates) <= exact_limit:
        return _subset_search(requests, candidates, at, already_heard, pinned, prior, playing)
    return _greedy_search(requests, candidates, at, already_heard, pinned, prior, playing)


def _score(plan):
    return (plan['max_settle_at'], plan['total_cost'],
            tuple(sorted(entry['volume'] for entry in plan['volumes'])),
            tuple(sorted(entry['payer'] for entry in plan['volumes'])))


def _subset_search(requests, candidates, at, already_heard, pinned, prior, playing):
    best = None
    for size in range(len(candidates) + 1):
        for subset in combinations(candidates, size):
            plan = _evaluate(requests, list(subset), at, already_heard, pinned, prior, playing)
            if plan is None:
                continue
            score = _score(plan)
            if best is None or score < best[0]:
                best = (score, plan)
    return best[1] if best else None


def _greedy_search(requests, candidates, at, already_heard, pinned, prior, playing):
    """Add volumes in increasing finish time until every shift is settled."""
    chosen, best = [], None
    for volume in sorted(candidates, key=lambda item: (item['minutes'], item['cost'], item['volume'])):
        chosen.append(volume)
        plan = _evaluate(requests, chosen, at, already_heard, pinned, prior, playing)
        if plan is not None:
            best = plan
            break
    return best
