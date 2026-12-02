"""Parsing and evaluation for covered-hole (masked original hole) evidence.

The module is shared by the cutting bench (which records the raw site events) and
the workshop (which decides whether the retained original reading may be reused).
It performs no I/O of its own.
"""

from pattern.measurements import PointMm, parse_point_mm
from workshop_http import BusinessError, fields, identifier, integer, sequence

POLICIES = ('seal', 'trace')
BASE_EVENT_FIELDS = ('evidence_id', 'intake_id', 'n', 'kind')


def _rect(value, field):
    if not isinstance(value, list) or len(value) != 4:
        raise BusinessError(400, 'invalid_rect', field=field)
    values = [integer(item, field) for item in value]
    if values[0] > values[2] or values[1] > values[3]:
        raise BusinessError(400, 'invalid_rect', field=field)
    return tuple(values)


def _pair(value, field):
    return parse_point_mm(value, field)


def _seal(value, field):
    if value is None:
        return None
    return identifier(value, field)


def parse_covered_block(value):
    """Validate the `covered_hole` object carried by a return."""
    fields(value, ('evidence_id', 'decision_id', 'parent_handoff_id', 'hole',
                   'translation', 'events'))
    translation = _pair(value['translation'], 'translation')
    return {
        'evidence_id': identifier(value['evidence_id'], 'evidence_id'),
        'decision_id': identifier(value['decision_id'], 'decision_id'),
        'parent_handoff_id': identifier(value['parent_handoff_id'], 'parent_handoff_id'),
        'hole': identifier(value['hole'], 'hole'),
        'translation': translation.payload(),
        'events': [parse_event(item) for item in sequence(value['events'], 'events')],
    }


def parse_event(record):
    """Validate one raw site record; return it in canonical form."""
    if not isinstance(record, dict):
        raise BusinessError(400, 'expected_object')
    missing = sorted(set(BASE_EVENT_FIELDS) - record.keys())
    if missing:
        raise BusinessError(400, 'invalid_fields', missing=missing, extra=[])
    base = {key: record[key] for key in BASE_EVENT_FIELDS}
    kind = base['kind']
    if not isinstance(kind, str):
        raise BusinessError(400, 'invalid_covered_event', field='kind')
    n = integer(base['n'], 'n', 1)
    evidence = identifier(base['evidence_id'], 'evidence_id')
    intake = identifier(base['intake_id'], 'intake_id')
    if kind == 'start':
        _event_fields(record, ('datum',), ('seal', 'hole_cell'))
        if 'seal' not in record and 'hole_cell' not in record:
            raise BusinessError(400, 'invalid_covered_event', kind='start')
        datum = _pair(record['datum'], 'datum').payload()
        result = {**base, 'datum': datum}
        if 'seal' in record:
            seal = _seal(record['seal'], 'seal')
            if seal is None:
                raise BusinessError(400, 'invalid_covered_event', field='seal')
            result['seal'] = seal
        if 'hole_cell' in record:
            result['hole_cell'] = _pair(record['hole_cell'], 'hole_cell').payload()
        return result
    if kind == 'cover':
        _event_fields(record, ('datum',), ('seal', 'retained'))
        if 'seal' not in record and 'retained' not in record:
            raise BusinessError(400, 'invalid_covered_event', kind='cover')
        result = {**base, 'datum': _pair(record['datum'], 'datum').payload()}
        if 'seal' in record:
            result['seal'] = _seal(record['seal'], 'seal')
        if 'retained' in record:
            result['retained'] = list(_rect(record['retained'], 'retained'))
        return result
    if kind == 'remove':
        _event_fields(record, ('rect',), ())
        return {**base, 'rect': list(_rect(record['rect'], 'rect'))}
    if kind == 'drill':
        _event_fields(record, ('at',), ())
        return {**base, 'at': _pair(record['at'], 'at').payload()}
    raise BusinessError(400, 'invalid_covered_event', kind=kind)


def _event_fields(record, required, optional):
    extra = sorted(record.keys() - set(BASE_EVENT_FIELDS) - set(required) - set(optional))
    missing = sorted(set(required) - record.keys())
    if missing or extra:
        raise BusinessError(400, 'invalid_fields', missing=missing, extra=extra)


def bound_event(record, evidence_id, intake_id):
    """Reject evidence that belongs to another piece or another evidence bundle."""
    if record.get('evidence_id') != evidence_id:
        raise BusinessError(409, 'covered_evidence_mismatch', evidence_id=record.get('evidence_id'))
    if record.get('intake_id') != intake_id:
        raise BusinessError(409, 'covered_intake_mismatch', intake_id=record.get('intake_id'))
    return record


def event_policy(record):
    if record['kind'] in ('remove', 'drill'):
        return 'trace'
    if 'hole_cell' in record or 'retained' in record:
        return 'trace'
    if 'seal' in record:
        return 'seal'
    return None


def _inside(point, rect):
    return rect[0] <= point[0] <= rect[2] and rect[1] <= point[1] <= rect[3]


def _overlap(rect, other):
    return (rect[0] <= other[2] and other[0] <= rect[2]
            and rect[1] <= other[3] and other[1] <= rect[3])


def _block(center):
    return [center[0] - 1, center[1] - 1, center[0] + 1, center[1] + 1]


def check_translation(records, claimed_translation):
    """Reject a claimed translation that contradicts visible datum readings.

    Only the two datum records are consulted, so a partial bundle can still be
    checked early without judging the rest of the evidence.
    """
    starts = [record for record in records if record['kind'] == 'start']
    covers = [record for record in records if record['kind'] == 'cover']
    if len(starts) != 1 or len(covers) != 1:
        return
    actual = (PointMm(*covers[0]['datum']) - PointMm(*starts[0]['datum'])).payload()
    if actual != list(claimed_translation):
        raise BusinessError(409, 'covered_translation_mismatch',
                            expected=list(claimed_translation), observed=actual)


def events_policy(records):
    policies = {event_policy(record) for record in records} - {None}
    if len(policies) > 1:
        raise BusinessError(400, 'mixed_covered_policy', policies=sorted(policies))
    return next(iter(policies), None)


def assess_coverage(records, claimed_translation):
    """Return a coverage verdict.

    Raises BusinessError(400/409) for malformed or disqualifying evidence.  An
    incomplete bundle is reported as ``sufficient: False`` so the caller can
    return 202 while the fixture stays occupied.
    """
    policy = events_policy(records)
    result = {'policy': policy, 'sufficient': False, 'reason': 'incomplete',
              'translation': None, 'parent_datum': None, 'child_datum': None,
              'hole_cell': None}
    starts = [record for record in records if record['kind'] == 'start']
    covers = [record for record in records if record['kind'] == 'cover']
    if len(starts) > 1 or len(covers) > 1:
        raise BusinessError(400, 'invalid_covered_sequence')
    if not starts or not covers:
        return result
    start = starts[0]
    cover = covers[0]
    if start['n'] != 1:
        raise BusinessError(400, 'invalid_covered_sequence', field='start')
    if policy == 'seal':
        if cover['n'] != 2 or any(record['kind'] not in ('start', 'cover') for record in records):
            raise BusinessError(400, 'invalid_covered_sequence', policy='seal')
    elif policy == 'trace':
        wanted = set(range(1, cover['n'] + 1))
        present = {record['n'] for record in records}
        if cover['n'] in present and present - wanted:
            raise BusinessError(400, 'invalid_covered_sequence', policy='trace')
        if any(record['n'] > cover['n'] for record in records):
            raise BusinessError(400, 'invalid_covered_sequence', policy='trace')
        if present != wanted:
            result['reason'] = 'sequence_gap'
            return result
    else:
        return result
    parent_datum = PointMm(*start['datum'])
    child_datum = PointMm(*cover['datum'])
    actual = child_datum - parent_datum
    result['parent_datum'] = parent_datum.payload()
    result['child_datum'] = child_datum.payload()
    result['translation'] = actual.payload()
    if actual.payload() != list(claimed_translation):
        raise BusinessError(409, 'covered_translation_mismatch',
                            expected=list(claimed_translation), observed=actual.payload())
    if policy == 'seal':
        if cover.get('seal') is None:
            result['reason'] = 'seal_unverified'
            return result
        if cover['seal'] != start['seal']:
            raise BusinessError(409, 'covered_seal_broken', seal=cover['seal'])
        result['sufficient'] = True
        return result
    center = start.get('hole_cell')
    if center is None:
        raise BusinessError(400, 'invalid_covered_event', field='hole_cell')
    result['hole_cell'] = list(center)
    block = _block(center)
    for record in records:
        if record['kind'] == 'remove' and _overlap(block, record['rect']):
            raise BusinessError(409, 'covered_hole_material_removed', rect=record['rect'])
        if record['kind'] == 'drill' and _inside(record['at'], block):
            raise BusinessError(409, 'covered_hole_redrilled', at=record['at'])
    retained = cover.get('retained')
    if retained is None:
        raise BusinessError(400, 'invalid_covered_event', field='retained')
    if not _inside((block[0], block[1]), retained) or not _inside((block[2], block[3]), retained):
        raise BusinessError(409, 'covered_hole_outside_retained', retained=retained)
    result['sufficient'] = True
    return result


