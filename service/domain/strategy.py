"""Decision inputs, operator previews, and the service-specific policy."""
import unicodedata
from .editions import identifier, identifiers, integer, switch


def text(value, label, limit=120):
    if not isinstance(value, str):
        raise ValueError(f'{label} must be text')
    clean = ' '.join(unicodedata.normalize('NFKC', value).strip().casefold().split())
    if not 1 <= len(clean) <= limit:
        raise ValueError(f'{label} must contain 1–{limit} characters')
    return clean


def integer_field(record, key, maximum, minimum=0):
    return integer(record[key], key, minimum, maximum)


def window(data):
    start = integer_field(data, 'from', 86400)
    end = integer_field(data, 'until', 86400)
    if start >= end:
        raise ValueError('until must follow from')
    return start, end


def settings(data):
    return {'holdout_bp': integer(data.get('holdout_bp', 0), 'holdout_bp', 0, 10000),
            'min_sample': integer(data.get('min_sample', 3), 'min_sample', 1, 500),
            'budget': integer(data.get('budget', 180), 'budget', 1, 3600),
            'scope_floor': integer(data.get('scope_floor', 2), 'scope_floor', 1, 30),
            'shift_size': integer(data.get('shift_size', 12), 'shift_size', 1, 500)}


def assignment_key(request):
    ctx = request['input']
    return request['scope'] + ':' + ctx.get('subject', request['receipt'])


def segment(request):
    return request['segment']


def choice(key, score, reason, **details):
    return {'key': key, 'score': round(score, 5), 'reason': reason, **details}


def score_order(options):
    return sorted(options, key=lambda row: (-row['score'], row['key']))


def key_and_label(data):
    return {'key': identifier(data['key'], 'key'), 'label': text(data['label'], 'label')}


def preview(data):
    """Compare inputs without recording real exposures or traffic leases."""
    context_values = context(data['context'])
    options = data['entries']
    if not isinstance(options, list) or not 1 <= len(options) <= 40:
        raise ValueError('entries must contain 1–40 candidate objects')
    candidates, observation_states = {}, {}
    for item in options:
        if not isinstance(item, dict):
            raise ValueError('Each entry must be an object')
        normalized = option(item)
        key = normalized['key']
        if key in candidates:
            raise ValueError('Candidate key is duplicated')
        candidates[key] = normalized
        proposed = item.get('frame')
        if proposed is None:
            observation_states[key] = {'state': 'missing', 'values': {}}
            continue
        if not isinstance(proposed, dict) or not isinstance(proposed.get('payload'), dict):
            raise ValueError('A frame needs a schema version and payload')
        schema = integer(proposed['schema'], 'schema', 1, 99)
        try:
            values = observation(schema, proposed['payload'])
        except (KeyError, TypeError, ValueError):
            observation_states[key] = {'state': 'invalid', 'values': {}}
        else:
            observation_states[key] = {'state': 'fresh', 'values': values, 'schema': schema}
    baseline = identifier(data['baseline'], 'baseline')
    if baseline not in candidates:
        raise ValueError('baseline must identify a candidate')
    config = {'settings': settings(data), 'baseline': baseline, 'entries': candidates}
    order = select(config, context_values, observation_states, {}, integer(data.get('bucket', 0), 'bucket', 0, 9999))
    return {'results': order, 'missing': sorted(set(candidates) - {item['key'] for item in order}),
            'states': {key: frame['state'] for key, frame in observation_states.items()}}


LABELS = ('ride_reserved', 'call_overrun', 'caller_abandoned')
WINDOW = 240
SHADOW = False
ACTIONS = dict(stage='stage-callback-question-sets', publish='activate-callback-question-sets',
               bind='bind-fleet-timer', observe='ingest-line-utilization',
               decide='assign-callback-question-set', feedback='record-callback-result')


def option(data):
    return {**key_and_label(data), 'zones': identifiers(data['zones'], 'zones'),
            'max_party': integer_field(data, 'max_party', 12, 1),
            'response': integer_field(data, 'expected_seconds', 600, 1)}


def observation(schema, data):
    elapsed = integer_field(data, 'period_seconds', 100000, 1)
    capacity = elapsed * integer_field(data, 'lines', 60, 1)
    if schema == 1:
        talking = integer_field(data, 'talk_seconds', 6000000)
        return {'capacity': capacity, 'talk': talking, 'wrap': 0, 'idle': capacity - talking}
    if schema != 2:
        raise ValueError('Unsupported timer version')
    return {'capacity': capacity, 'talk': integer_field(data, 'talk_seconds', 6000000),
            'wrap': integer_field(data, 'wrap_seconds', 6000000), 'idle': integer_field(data, 'idle_seconds', 6000000)}


def context(data):
    return {'segment': identifier(data['depot'], 'depot'), 'subject': identifier(data['caller'], 'caller'),
            'family': 'callback-question', 'party': integer_field(data, 'party', 12, 1),
            'remaining': integer_field(data, 'remaining_seconds', 600, 1)}


def lease(request, assignment, current):
    if assignment['selected'] in (None, current['baseline']):
        return None
    return request['input']['subject'], request['input']['family'], WINDOW


def invariant(item, frame, query):
    if frame['state'] != 'fresh':
        return ['fleet_timer_late']
    value = frame['values']
    if value['capacity'] != value['talk'] + value['wrap'] + value['idle'] or value['idle'] < 0:
        return ['line_time_balance']
    return []


def eligible(row, ask):
    return ask['segment'] in row['zones'] and ask['party'] <= row['max_party'] and row['response'] <= ask['remaining']


def apply_verdict(active, ask, ranked, verdict):
    """Withhold the short question unless the whole shift permits it.

    A settled stop or a pending review both fall back to the original question.
    The caller still receives a question and a receipt; only the treatment
    question is withheld, so the shift verdict governs the next call.
    """
    if verdict is None or verdict['serve_treatment']:
        return ranked
    baseline = active['baseline']
    reason = 'shift_pending_review' if verdict['verdict'] == 'pending_review' else 'shift_stop'
    kept = [row for row in ranked if row['key'] == baseline]
    if kept:
        return [{**kept[0], 'reason': reason}]
    # The short question was withheld and the baseline cannot serve this caller
    # (zone, party size or remaining time).  Offer the baseline anyway: the
    # caller needs a question, and the stop verdict outranks the eligibility
    # filter that only ever guarded the treatment.
    if active['entries'][baseline]['response'] <= ask['remaining']:
        return [choice(baseline, 0, reason, depot=ask['segment'], bucket=ask['bucket'])]
    return []


def select(active, ask, sources, history, bucket, verdict=None):
    baseline = active['baseline']
    candidates = []
    fallback = 'control_cohort'
    if bucket >= active['settings']['holdout_bp']:
        for key, row in active['entries'].items():
            if key == baseline or not eligible(row, ask):
                continue
            frame = sources[key]
            faults = invariant(row, frame, ask)
            counters = history.get(key, {}).get('segments', {}).get(ask['segment'], {})
            failures = counters.get('call_overrun', 0) + counters.get('caller_abandoned', 0)
            attempts = failures + counters.get('ride_reserved', 0)
            if faults:
                fallback = faults[0]
                continue
            spare = frame['values']['idle'] / frame['values']['capacity']
            if spare < 0.15 or attempts >= active['settings']['min_sample'] and failures * 3 >= attempts:
                fallback = 'depot_circuit_open'
                continue
            candidates.append(choice(key, 100 * spare - row['response'] / 10, 'question_treatment', idle_fraction=round(spare, 3)))
    if candidates:
        ranked = score_order(candidates)
    elif eligible(active['entries'][baseline], ask) and sources[baseline]['state'] != 'disabled':
        ranked = [choice(baseline, 0, fallback, depot=ask['segment'], bucket=bucket)]
    else:
        return []
    return apply_verdict(active, {**ask, 'bucket': bucket}, ranked, verdict)
