"""Persist accepted listening applications, tickets and heard volume results.

The duty room has one headset, so the accepted applications on file form one
schedule.  Accepting a new application only succeeds while every accepted
application can still be honoured together: a stop/continue verdict for each
shift inside its own deadline and budget, even if no further callback result
arrives and whatever the recordings reveal.

Tickets are issued when the schedule is accepted and are keyed by volume id.
Starting a ticket charges its payer in full once; retrying returns the same
ticket and never charges twice.  A ticket that is no longer needed because late
receipts settled every accepted shift is waived before it starts, and a waived
ticket is never charged.  A started ticket keeps its charge even if the
receipts arrive later; the ticket readback still shows who paid.
"""
import json

from ..codec import encode
from ..errors import ServiceError
from . import listening, stop_decision


def configure(db):
    db.execute('''CREATE TABLE IF NOT EXISTS listening_request(
        request TEXT PRIMARY KEY, shift TEXT NOT NULL, deadline INTEGER NOT NULL,
        budget INTEGER NOT NULL, successes INTEGER NOT NULL, failures INTEGER NOT NULL,
        pending TEXT NOT NULL, minimum INTEGER NOT NULL, volumes TEXT NOT NULL,
        status TEXT NOT NULL, at INTEGER NOT NULL, plan TEXT
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS listening_ticket(
        ticket TEXT PRIMARY KEY, volume TEXT NOT NULL, calls TEXT NOT NULL,
        minutes INTEGER NOT NULL, cost INTEGER NOT NULL, payer TEXT NOT NULL,
        status TEXT NOT NULL, charged INTEGER NOT NULL, started_at INTEGER,
        heard_at INTEGER, results TEXT
    )''')


def _requests(db, accepted_only=True):
    sql = 'SELECT * FROM listening_request'
    if accepted_only:
        sql += " WHERE status='accepted'"
    result = []
    for row in db.execute(sql + ' ORDER BY at, request'):
        result.append({'request': row['request'], 'shift': row['shift'],
                       'deadline': row['deadline'], 'budget': row['budget'],
                       'successes': row['successes'], 'failures': row['failures'],
                       'pending': json.loads(row['pending']), 'minimum': row['minimum'],
                       'volumes': json.loads(row['volumes']), 'status': row['status'],
                       'at': row['at']})
    return result


def _tickets(db):
    tickets = {}
    for row in db.execute('SELECT * FROM listening_ticket ORDER BY ticket'):
        tickets[row['ticket']] = _ticket_view(row)
    return tickets


def _heard_volumes(db):
    return [row['volume'] for row in db.execute(
        "SELECT volume FROM listening_ticket WHERE heard_at IS NOT NULL ORDER BY heard_at, volume")]


def _playing(db):
    """Volumes on the headset now, with the fee already committed and payer."""
    rows = db.execute("SELECT * FROM listening_ticket WHERE status='started' "
                      "ORDER BY started_at, ticket").fetchall()
    return [{'volume': row['volume'], 'calls': json.loads(row['calls']),
             'minutes': row['minutes'], 'cost': row['charged'], 'payer': row['payer'],
             'end': (row['started_at'] or 0) + row['minutes']}
            for row in rows]


def _require(value, label):
    if not isinstance(value, str) or not value:
        raise listening.PlanError(f'{label} must be non-empty text')
    return value


def _integer(value, label):
    if type(value) is not int or value < 0:
        raise listening.PlanError(f'{label} must be a non-negative integer')
    return value


def _ticket_view(row):
    return {'ticket': row['ticket'], 'volume': row['volume'],
            'calls': json.loads(row['calls']), 'minutes': row['minutes'],
            'cost': row['cost'], 'payer': row['payer'], 'status': row['status'],
            'charged': row['charged'], 'started_at': row['started_at'],
            'heard_at': row['heard_at'],
            'results': None if row['results'] is None else json.loads(row['results'])}


def _ticket_row(db, ticket):
    return db.execute('SELECT * FROM listening_ticket WHERE ticket=?', (ticket,)).fetchone()


def _plan(db, at):
    requests = _requests(db)
    if not requests:
        return {'volumes': [], 'max_settle_at': at, 'total_cost': 0,
                'charges': {}, 'requests': []}
    return listening.best_plan(requests, _heard_volumes(db), at=at,
                               pinned=_pinned(db), prior=_settled_prior(db),
                               playing=_playing(db))


def _issue(db, plan):
    """Create or refresh planned tickets and waive the ones off the plan."""
    for entry in plan['volumes']:
        row = _ticket_row(db, entry['volume'])
        if row is None:
            db.execute('''INSERT INTO listening_ticket
                VALUES(?,?,?,?,?,?,'planned',0,NULL,NULL,NULL)''',
                (entry['volume'], entry['volume'], encode(entry['calls']),
                 entry['minutes'], entry['cost'], entry['payer']))
        elif row['status'] not in ('started', 'heard'):
            db.execute('''UPDATE listening_ticket SET payer=?, calls=?, minutes=?, cost=?,
                status='planned', charged=0 WHERE ticket=?''',
                (entry['payer'], encode(entry['calls']), entry['minutes'],
                 entry['cost'], entry['volume']))
    planned = {entry['volume'] for entry in plan['volumes']}
    for row in db.execute("SELECT ticket FROM listening_ticket WHERE status='planned'"):
        if row['ticket'] not in planned:
            db.execute("UPDATE listening_ticket SET status='waived' WHERE ticket=?", (row['ticket'],))


def _store(db, plan):
    for request in _requests(db):
        detail = next((item for item in plan['requests'] if item['request'] == request['request']), None)
        view = {'max_settle_at': plan['max_settle_at'], 'total_cost': plan['total_cost'],
                'volumes': plan['volumes'], 'detail': detail}
        db.execute('UPDATE listening_request SET plan=? WHERE request=?',
                   (encode(view), request['request']))


def _accepted_plan_or_none(db, at):
    requests = _requests(db)
    if not requests:
        return None
    # A volume already playing will definitely finish and its calls will be
    # known, and its fee is already committed.  Counting it as playing (not as
    # heard) keeps it in the schedule and prevents a second charge, while the
    # remaining volumes wait for it to end.
    return listening.best_plan(requests, _heard_volumes(db), at=at,
                               pinned=_pinned(db), prior=_settled_prior(db),
                               playing=_playing(db))


def _pinned(db):
    """Payers already fixed by tickets issued when a schedule was accepted."""
    return {row['volume']: row['payer'] for row in db.execute(
        "SELECT volume, payer FROM listening_ticket WHERE status IN ('planned','started','heard')")}


def _settled_prior(db):
    """Settle times already achieved, so a re-plan never pushes them later."""
    prior = {}
    for row in db.execute("SELECT * FROM listening_request WHERE status='accepted'"):
        state = stop_decision.verdict(row['successes'], row['failures'],
                                      len(json.loads(row['pending'])), row['minimum'])
        if state['settled']:
            prior[row['request']] = row['at']
    return prior


def apply(db, data):
    """Accept a shift's application when both shifts can still be honoured."""
    request = listening.normalise_request(data)
    at = _integer(data.get('at'), 'at')
    if db.execute('SELECT 1 FROM listening_request WHERE request=?', (request['request'],)).fetchone():
        raise ServiceError(409, 'request_exists', 'This listening request is already on file')
    if db.execute("SELECT 1 FROM listening_request WHERE shift=? AND status='accepted'",
                  (request['shift'],)).fetchone():
        raise ServiceError(409, 'shift_committed', 'This shift already has an accepted application')
    db.execute('''INSERT INTO listening_request
        VALUES(?,?,?,?,?,?,?,?,?,'accepted',?,NULL)''',
        (request['request'], request['shift'], request['deadline'], request['budget'],
         request['successes'], request['failures'], encode(request['pending']),
         request['minimum'], encode(request['volumes']), at))
    plan = _accepted_plan_or_none(db, at)
    if plan is None:
        # Raising rolls the whole transaction back: the refusal commits nothing.
        raise ServiceError(409, 'listening_unavailable',
                           'The duty room cannot promise both shifts inside their limits')
    _issue(db, plan)
    _store(db, plan)
    return {'accepted': True, 'request': request['request'], 'shift': request['shift'],
            'plan': plan, 'tickets': list(_tickets(db).values())}


def update(db, data):
    """Record late callback results for one accepted shift and re-plan."""
    request = _require(data.get('request'), 'request')
    at = _integer(data.get('at'), 'at')
    row = db.execute('SELECT * FROM listening_request WHERE request=?', (request,)).fetchone()
    if row is None:
        raise ServiceError(404, 'unknown_request', 'No such listening request')
    counts = data.get('counts') or {}
    if not isinstance(counts, dict):
        raise listening.PlanError('counts must be an object')
    successes = _integer(int(counts.get('successes', row['successes'])), 'successes')
    failures = _integer(int(counts.get('failures', row['failures'])), 'failures')
    pending = data.get('pending')
    if pending is None:
        pending = json.loads(row['pending'])
    elif not isinstance(pending, list) or any(not isinstance(c, str) or not c for c in pending):
        raise listening.PlanError('pending must be a list of call ids')
    if len(pending) != len(set(pending)):
        raise listening.PlanError('pending must contain unique call ids')
    db.execute('UPDATE listening_request SET successes=?, failures=?, pending=? WHERE request=?',
               (successes, failures, encode(pending), request))
    plan = _accepted_plan_or_none(db, at)
    if plan is None:
        raise ServiceError(409, 'listening_unavailable',
                           'The remaining receipts leave no arrangement that keeps the promise')
    _issue(db, plan)
    _store(db, plan)
    return {'request': request, 'plan': plan, 'tickets': list(_tickets(db).values())}


def start(db, data):
    """Begin hearing one volume, charging its payer in full once."""
    ticket = _require(data.get('ticket'), 'ticket')
    at = _integer(data.get('at'), 'at')
    row = _ticket_row(db, ticket)
    if row is None:
        raise ServiceError(404, 'unknown_ticket', 'No such listening ticket')
    if row['status'] in ('started', 'heard'):
        return {'ticket': _ticket_view(row), 'charged': False, 'reused': True}
    if row['status'] == 'waived':
        # Receipts arrived first and settled every shift, so the volume is not
        # needed: report the waiver as a free outcome rather than an error.
        return {'ticket': _ticket_view(row), 'charged': False, 'waived': True,
                'reused': False}
    if _all_settled(db):
        db.execute("UPDATE listening_ticket SET status='waived' WHERE ticket=?", (ticket,))
        return {'ticket': _ticket_view(_ticket_row(db, ticket)), 'charged': False,
                'waived': True, 'reused': False}
    db.execute("UPDATE listening_ticket SET status='started', charged=?, started_at=? WHERE ticket=?",
               (row['cost'], at, ticket))
    plan = _plan(db, at)
    if plan is not None:
        _store(db, plan)
    return {'ticket': _ticket_view(_ticket_row(db, ticket)), 'charged': True,
            'reused': False, 'plan': plan}


def _all_settled(db):
    """Have the late receipts already settled every accepted shift?"""
    requests = _requests(db)
    if not requests:
        return False
    return all(stop_decision.verdict(request['successes'], request['failures'],
                                     len(request['pending']), request['minimum'])['settled']
               for request in requests)


def record(db, data):
    """Record the outcome of every call on a heard volume."""
    ticket = _require(data.get('ticket'), 'ticket')
    at = _integer(data.get('at'), 'at')
    outcomes = data.get('results')
    if not isinstance(outcomes, list) or not outcomes:
        raise listening.PlanError('results must list the heard calls')
    row = _ticket_row(db, ticket)
    if row is None:
        raise ServiceError(404, 'unknown_ticket', 'No such listening ticket')
    calls = set(json.loads(row['calls']))
    normalised, seen = [], set()
    for item in outcomes:
        if not isinstance(item, dict) or not isinstance(item.get('call'), str):
            raise listening.PlanError('Each result needs a call id')
        call = item['call']
        if call not in calls or call in seen or type(item.get('abnormal')) is not bool:
            raise listening.PlanError('Each result must name one call on this volume once')
        seen.add(call)
        normalised.append({'call': call, 'abnormal': item['abnormal']})
    if seen != calls:
        raise listening.PlanError('A volume result must cover every call on the volume')
    if row['status'] == 'heard':
        if json.loads(row['results']) != normalised:
            raise ServiceError(409, 'results_clash', 'Only the first heard result is accepted')
        return {'ticket': _ticket_view(row), 'reused': True,
                'plan': _plan(db, at)}
    if row['status'] == 'waived':
        raise ServiceError(409, 'ticket_waived', 'This volume was waived and cannot be heard')
    if row['status'] != 'started':
        raise ServiceError(409, 'ticket_not_started', 'Start the volume before recording results')
    db.execute("UPDATE listening_ticket SET status='heard', heard_at=?, results=? WHERE ticket=?",
               (at, encode(normalised), ticket))
    _apply_heard(db, normalised)
    plan = _accepted_plan_or_none(db, at)
    if plan is not None:
        _issue(db, plan)
        _store(db, plan)
    return {'ticket': _ticket_view(_ticket_row(db, ticket)), 'reused': False, 'plan': plan}


def _apply_heard(db, outcomes):
    """Move each heard call out of every accepted request's pending list."""
    lookup = {item['call']: item['abnormal'] for item in outcomes}
    for row in db.execute("SELECT request, pending FROM listening_request WHERE status='accepted'"):
        pending = json.loads(row['pending'])
        heard = [call for call in pending if call in lookup]
        if not heard:
            continue
        remaining = [call for call in pending if call not in lookup]
        db.execute('''UPDATE listening_request SET pending=?, successes=successes+?,
            failures=failures+? WHERE request=?''',
                   (encode(remaining), sum(1 for call in heard if not lookup[call]),
                    sum(1 for call in heard if lookup[call]), row['request']))


def read(db, data):
    """Read back a request, a ticket or the whole duty-room schedule."""
    request, ticket = data.get('request'), data.get('ticket')
    if ticket is not None:
        row = _ticket_row(db, _require(ticket, 'ticket'))
        if row is None:
            raise ServiceError(404, 'unknown_ticket', 'No such listening ticket')
        return {'ticket': _ticket_view(row)}
    if request is not None:
        row = db.execute('SELECT * FROM listening_request WHERE request=?',
                         (_require(request, 'request'),)).fetchone()
        if row is None:
            raise ServiceError(404, 'unknown_request', 'No such listening request')
        return {'request': row['request'], 'shift': row['shift'], 'status': row['status'],
                'deadline': row['deadline'], 'budget': row['budget'],
                'successes': row['successes'], 'failures': row['failures'],
                'pending': json.loads(row['pending']),
                'plan': None if row['plan'] is None else json.loads(row['plan'])}
    return {'requests': [{'request': row['request'], 'shift': row['shift'],
                          'status': row['status'], 'deadline': row['deadline'],
                          'budget': row['budget'], 'successes': row['successes'],
                          'failures': row['failures'], 'pending': row['pending'],
                          'plan': _request_plan(db, row['request'])}
                         for row in _requests(db, accepted_only=False)],
            'tickets': list(_tickets(db).values())}


def _request_plan(db, request):
    row = db.execute('SELECT plan FROM listening_request WHERE request=?', (request,)).fetchone()
    return None if row is None or row['plan'] is None else json.loads(row['plan'])
