"""Reuse of an original joint-hole reading when the hole is hidden under a backing.

The cutting bench binds the raw site evidence; this module decides whether that
evidence still permits the original reading to stand for the hidden hole.
"""

from dataclasses import dataclass

from covered_evidence import assess_coverage
from fit.followup import get_replacement_duty
from fit.store import load_children, load_trial_by_request
from pattern.measurements import PointMm
from pattern.pieces import get_piece_spec
from pattern.revisions import get_frozen_revision
from workshop_http import BusinessError

PENDING = 'covered_evidence_pending'


def covered_enabled(config):
    return bool(config.configuration.get('covered_hole'))


@dataclass(frozen=True)
class EvidenceBundle:
    meta: dict
    handoff_id: str


def _choose(snapshot, live, evidence_id):
    """Pick the authoritative handoff record for this evidence bundle."""
    snapshot_meta = None if snapshot is None else snapshot.get('covered_hole')
    if live is not None:
        live_meta = live.get('covered_hole')
        if live_meta is None:
            raise BusinessError(409, 'covered_evidence_unbound', evidence_id=evidence_id)
        if live_meta.get('evidence_id') != evidence_id:
            if snapshot_meta is not None and snapshot_meta.get('evidence_id') == evidence_id:
                raise BusinessError(409, 'covered_evidence_conflict', evidence_id=evidence_id)
            raise BusinessError(409, 'covered_evidence_mismatch', evidence_id=evidence_id)
        return EvidenceBundle(live_meta, live.get('handoff_id'))
    if snapshot_meta is None:
        raise BusinessError(202, PENDING, reason='peer_unavailable', evidence_id=evidence_id)
    if snapshot_meta.get('evidence_id') != evidence_id:
        raise BusinessError(409, 'covered_evidence_mismatch', evidence_id=evidence_id)
    return EvidenceBundle(snapshot_meta, snapshot.get('handoff_id'))


def resolve(db, config, duty, piece, snapshot, live, evidence_id):
    if not covered_enabled(config):
        raise BusinessError(409, 'covered_hole_not_enabled', set_id=duty.set_id)
    bundle = _choose(snapshot, live, evidence_id)
    meta = bundle.meta
    if meta.get('intake_id') != (live if live is not None else snapshot).get('intake_id'):
        raise BusinessError(409, 'covered_evidence_wrong_handoff', piece_id=duty.piece_id)
    if meta.get('decision_id') != duty.decision_id:
        raise BusinessError(409, 'covered_evidence_wrong_decision', decision_id=meta.get('decision_id'))
    if duty.parent_piece_id is None:
        raise BusinessError(409, 'covered_not_direct_child', piece_id=duty.piece_id)
    parent = get_replacement_duty(db, duty.set_id, duty.parent_piece_id)
    if parent.decision_id is not None or parent.parent_piece_id is not None:
        raise BusinessError(409, 'covered_not_from_split', decision_id=duty.decision_id)
    parent_trial = _parent_trial(db, duty, meta, parent)
    hole = meta['hole']
    if hole not in {rule.name for rule in piece.holes}:
        raise BusinessError(409, 'covered_hole_not_in_piece', hole=hole)
    parent_hole = _parent_hole(duty, hole)
    revision = get_frozen_revision(db, duty.revision_id)
    parent_piece = get_piece_spec(revision.pieces, parent.slot)
    reading = _original_reading(parent_trial, parent_hole, parent_piece)
    verdict = assess_coverage(meta.get('events') or [], meta.get('translation') or [0, 0])
    if not verdict['sufficient']:
        raise BusinessError(202, PENDING, reason=verdict['reason'], evidence_id=evidence_id)
    corrected = reading + PointMm(*verdict['translation'])
    return {
        'hole': hole, 'corrected': corrected.payload(),
        'source': {
            'parent_trial_id': meta['decision_id'],
            'parent_handoff_id': meta['parent_handoff_id'],
            'handoff_id': bundle.handoff_id,
            'evidence_id': evidence_id,
            'parent_hole': parent_hole,
            'hole': hole,
            'translation': verdict['translation'],
        },
        'parent_hole': parent_hole, 'parent_piece_id': parent.piece_id,
    }


def _parent_trial(db, duty, meta, parent):
    row = load_trial_by_request(db, meta['decision_id'])
    if row is None:
        raise BusinessError(409, 'covered_parent_decision_unknown', decision_id=meta['decision_id'])
    payload = row[1]
    if payload.get('outcome') != 'split':
        raise BusinessError(409, 'covered_not_from_split', decision_id=meta['decision_id'])
    children = load_children(db, meta['decision_id'])
    if len(children) != 2:
        raise BusinessError(409, 'covered_not_from_split', decision_id=meta['decision_id'])
    if not any(child.get('piece_id') == duty.piece_id and child.get('set_id') == duty.set_id
               for child in children):
        raise BusinessError(409, 'covered_not_from_split', decision_id=meta['decision_id'])
    if parent.piece_id is None:
        raise BusinessError(409, 'covered_not_direct_child', piece_id=duty.piece_id)
    observation = payload.get('observation') or {}
    if (observation.get('handoff') or {}).get('handoff_id') != meta.get('parent_handoff_id'):
        raise BusinessError(409, 'covered_parent_handoff_mismatch',
                            parent_handoff_id=meta.get('parent_handoff_id'))
    return payload


def _parent_hole(duty, child_hole):
    matches = [origin for origin, local in (duty.anchors or {}).items() if local == child_hole]
    if len(matches) != 1:
        raise BusinessError(409, 'covered_hole_not_anchored', hole=child_hole)
    return matches[0]


def _original_reading(parent_trial, parent_hole, parent_piece):
    observation = parent_trial.get('observation') or {}
    corrected = observation.get('corrected') or {}
    if parent_hole not in corrected:
        raise BusinessError(409, 'covered_parent_reading_missing', hole=parent_hole)
    rule = next((item for item in parent_piece.holes if item.name == parent_hole), None)
    if rule is None:
        raise BusinessError(409, 'covered_parent_hole_unknown', hole=parent_hole)
    reading = PointMm(*corrected[parent_hole])
    if (reading - rule.point).magnitude() > rule.tolerance:
        raise BusinessError(409, 'covered_parent_reading_failed', hole=parent_hole)
    return reading
