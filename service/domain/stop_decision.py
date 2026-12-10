"""Whole-shift stop/continue verdict for the short callback question.

A shift is judged as a whole.  Every call dispatched in the shift has a
receipt, but its callback result (``ride_reserved``, ``call_overrun`` or
``caller_abandoned``) may arrive late.  Calls whose result has not arrived are
*pending*: they are part of the shift cohort, but their outcome is still
unknown.

The decision reads the shift in two steps:

``continue``
    ``3 * failures < labelled``.  Failures are below one third of the results
    actually received.  Missing results are not presumed to be failures, so a
    shift with eight bookings received and four overrun receipts in flight
    keeps offering the short question; once those four arrive, the received
    ratio reaches one third and the shift flips.
``stop``
    ``3 * failures >= cohort``.  Received failures already reach one third of
    the whole shift, so the verdict does not wait for receipts that can only
    keep the ratio at or above one third.  That is how a few missing receipts
    can already be enough to settle a stop.
``pending_review``
    the received results alone would stop (``3 * failures >= labelled``) but
    the whole shift need not (``3 * failures < cohort``).  Both conclusions are
    possible: the dispatch receipt is marked for review and the caller is
    served the original question.

``minimum`` mirrors the edition's ``min_sample``: a stop needs at least that
many received results, so a fresh shift cannot trip on one stale receipt.
"""

SUCCESS = 'ride_reserved'
FAILURES = ('call_overrun', 'caller_abandoned')
PENDING = 'pending'
STOP = 'stop'
CONTINUE = 'continue'
PENDING_REVIEW = 'pending_review'
SETTLED = (STOP, CONTINUE)


def verdict(successes, failures, pending, minimum=1):
    """Return the whole-shift verdict for the supplied receipt counts."""
    cohort = successes + failures + pending
    labelled = successes + failures
    detail = {'successes': successes, 'failures': failures, 'pending': pending,
              'labelled': labelled, 'cohort': cohort}

    def answer(name, settled, treatment):
        return {'verdict': name, 'settled': settled, 'serve_treatment': treatment, **detail}

    if cohort == 0:
        # No call has been placed in the shift yet; nothing to judge.
        return answer(CONTINUE, True, True)
    if labelled == 0:
        # Calls exist but no result has arrived: stop and continue are both
        # still possible, so this is a review case, not a free continue.
        return answer(PENDING_REVIEW, False, False)
    if failures * 3 < labelled:
        return answer(CONTINUE, True, True)
    if failures * 3 >= cohort and labelled >= max(1, minimum):
        return answer(STOP, True, False)
    return answer(PENDING_REVIEW, False, False)


def from_counts(counts, minimum=1):
    """Assess a label-count mapping shaped like ``events.current`` buckets."""
    successes = counts.get(SUCCESS, 0)
    failures = sum(counts.get(label, 0) for label in FAILURES)
    pending = counts.get(PENDING, 0)
    return verdict(successes, failures, pending, minimum)


def guaranteed(successes, failures, pending, covered, minimum=1):
    """Can hearing ``covered`` pending results settle the shift for good?

    The heard outcomes are unknown until the recording is played, so the check
    walks every possible number of newly observed failures among the covered
    calls.  Receipts that are never heard stay pending and are not assumed to
    fail, matching the promise: even if the remaining receipts never arrive and
    whatever the recordings reveal, the shift gets a stop or continue verdict.
    """
    covered = max(0, min(covered, pending))
    for added in range(covered + 1):
        state = verdict(successes + covered - added, failures + added,
                        pending - covered, minimum)
        if not state['settled']:
            return False
    return True


def review_state(state):
    """Operator-facing label: stopped, awaiting review or decided."""
    if state['verdict'] == STOP:
        return 'stopped'
    if state['verdict'] == PENDING_REVIEW:
        return 'pending_review'
    return 'decided'
