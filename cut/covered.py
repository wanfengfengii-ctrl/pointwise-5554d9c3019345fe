from dataclasses import asdict

from cut.execution import check_production_record
from cut.intake import get_intake
from cut.store import (load_covered_event_digest, load_covered_events, load_covered_meta,
                       load_covered_meta_by_set, load_covered_request, load_covered_return,
                       load_handoff, save_covered_event, save_covered_meta,
                       save_covered_request, save_covered_return, save_handoff, save_production)
from covered_evidence import bound_event, check_translation, parse_covered_block, parse_event
from workshop_http import BusinessError, fields, fingerprint, identifier, sequence


def _covered_view(db, set_id, piece_id):
    meta = load_covered_meta(db, set_id, piece_id)
    if meta is None:
        return None
    meta['events'] = load_covered_events(db, set_id, piece_id)
    return meta


def _handoff_payload(db, set_id, piece_id):
    value = load_handoff(db, set_id, piece_id)
    if value is None:
        raise BusinessError(404, 'piece_not_returned', set_id=set_id, piece_id=piece_id)
    view = _covered_view(db, set_id, piece_id)
    if view is not None:
        value = {**value, 'covered_hole': view}
    return value


def handoff_view(db, set_id, piece_id):
    return _handoff_payload(db, set_id, piece_id)


def _bind_events(records, evidence_id, intake_id):
    for record in records:
        bound_event(record, evidence_id, intake_id)
    numbers = [record['n'] for record in records]
    if len(numbers) != len(set(numbers)):
        raise BusinessError(400, 'duplicate_covered_event')
    return records


def _merge_events(db, set_id, piece_id, records):
    for record in records:
        digest = fingerprint(record)
        prior = load_covered_event_digest(db, set_id, piece_id, record['n'])
        if prior is not None:
            if prior != digest:
                raise BusinessError(409, 'covered_event_conflict', n=record['n'])
            continue
        save_covered_event(db, set_id, piece_id, record['n'], digest, record)


def return_covered_piece(db, value):
    fields(value, ('intake_id', 'set_id', 'piece_id', 'production', 'covered_hole'))
    intake = get_intake(db, identifier(value['intake_id'], 'intake_id'))
    set_id = identifier(value['set_id'], 'set_id')
    piece_id = identifier(value['piece_id'], 'piece_id')
    production = check_production_record(intake, set_id, piece_id, value['production'])
    covered = parse_covered_block(value['covered_hole'])
    if covered['hole'] not in {rule['name'] for rule in value['production']['holes']}:
        raise BusinessError(409, 'covered_hole_not_in_production', hole=covered['hole'])
    duty = intake.duty
    if duty['parent_piece_id'] is None or duty['decision_id'] != covered['decision_id']:
        raise BusinessError(409, 'covered_not_direct_child', piece_id=piece_id)
    if covered['hole'] not in (duty['anchors'] or {}).values():
        raise BusinessError(409, 'covered_hole_not_anchored', hole=covered['hole'])
    records = _bind_events(covered['events'], covered['evidence_id'], intake.intake_id)
    check_translation(load_covered_events(db, set_id, piece_id) + records, covered['translation'])
    replay = fingerprint({
        'intake_id': intake.intake_id, 'set_id': set_id, 'piece_id': piece_id,
        'production': value['production'],
        'covered_hole': {**{key: item for key, item in covered.items() if key != 'events'},
                         'events': sorted(records, key=lambda row: row['n'])},
    })
    prior_return = load_covered_return(db, set_id, piece_id)
    if prior_return is not None:
        if prior_return[0] != replay:
            raise BusinessError(409, 'handoff_conflict', piece_id=piece_id)
        return prior_return[1], False
    his = load_handoff(db, set_id, piece_id)
    if his is not None:
        raise BusinessError(409, 'handoff_conflict', piece_id=piece_id)
    claimed = load_covered_meta_by_set(db, set_id)
    if claimed is not None:
        raise BusinessError(409, 'covered_hole_already_claimed', set_id=set_id, piece_id=claimed)
    record = {**asdict(production)}
    receipt = {'handoff_id': f'handoff-{intake.intake_id}', 'intake_id': intake.intake_id,
               'duty': duty, 'production': record}
    save_production(db, intake.intake_id, record)
    save_handoff(db, receipt)
    save_covered_meta(db, set_id, piece_id, {
        'evidence_id': covered['evidence_id'], 'intake_id': intake.intake_id,
        'parent_handoff_id': covered['parent_handoff_id'], 'decision_id': covered['decision_id'],
        'hole': covered['hole'], 'translation': covered['translation'],
    })
    _merge_events(db, set_id, piece_id, records)
    first = _handoff_payload(db, set_id, piece_id)
    save_covered_return(db, set_id, piece_id, replay, first)
    return first, True


def supplement_evidence(db, value):
    fields(value, ('request_id', 'set_id', 'piece_id', 'evidence_id', 'events'))
    request_id = identifier(value['request_id'], 'request_id')
    set_id = identifier(value['set_id'], 'set_id')
    piece_id = identifier(value['piece_id'], 'piece_id')
    evidence_id = identifier(value['evidence_id'], 'evidence_id')
    records = [parse_event(item) for item in sequence(value['events'], 'events')]
    signature = fingerprint([set_id, piece_id, evidence_id, records])
    prior_request = load_covered_request(db, request_id)
    if prior_request is not None:
        if prior_request[0] != signature:
            raise BusinessError(409, 'covered_request_conflict', request_id=request_id)
        return prior_request[1], False
    meta = load_covered_meta(db, set_id, piece_id)
    if meta is None:
        raise BusinessError(409, 'covered_evidence_not_bound', set_id=set_id, piece_id=piece_id)
    if meta['evidence_id'] != evidence_id:
        raise BusinessError(409, 'covered_evidence_mismatch', evidence_id=evidence_id)
    records = _bind_events(records, evidence_id, meta['intake_id'])
    check_translation(load_covered_events(db, set_id, piece_id) + records, meta['translation'])
    _merge_events(db, set_id, piece_id, records)
    payload = _handoff_payload(db, set_id, piece_id)
    save_covered_request(db, request_id, signature, payload)
    return payload, True
