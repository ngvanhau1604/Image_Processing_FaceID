from smartdoor.access import _group_visits

def event(i, time, decision='DENIED', reason='unknown', person=None, faces=None):
    return {'id': i, 'device': 'door-kit', 'boot': 'b', 'time': time, 'decision': decision,
            'reason': reason, 'person': person, 'name': 'An' if person else None,
            'code': 'a' if person else None, 'faces': faces or []}

def test_short_awaiting_stop_after_grant_is_not_technical_visit():
    rows = [event(1, 0, 'GRANTED', 'authorized', 1),
            event(2, 4500, reason='awaiting_stop', person=1),
            event(3, 5000, reason='cooldown', person=1)]
    visits = _group_visits(rows)
    assert [(v['outcome'], v['cause']) for v in visits] == [('success', 'success')]

def test_long_awaiting_stop_is_technical_visit():
    rows = [event(1, 0, reason='awaiting_stop', person=1),
            event(2, 16000, reason='awaiting_stop', person=1)]
    visits = _group_visits(rows)
    assert [(v['outcome'], v['cause']) for v in visits] == [('failed', 'technical')]

def test_error_terminal_wins_over_unknown():
    rows = [event(1, 0), event(2, 500, 'ERROR', 'processing_timeout')]
    visits = _group_visits(rows)
    assert visits[0]['cause'] == 'technical'
