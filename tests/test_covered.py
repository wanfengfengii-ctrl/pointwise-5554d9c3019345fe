from threading import Event

from tests.support import RelayHandler, WorkshopTestCase, build_relay

NEW_OFFSET = [7, 3]


class SwitchableRelay(RelayHandler):
    def _relay(self, method):
        if self.server.unavailable.is_set():
            self.close_connection = True
            return
        super()._relay(method)


def switchable_relay(upstream):
    relay = build_relay(upstream)
    relay.RequestHandlerClass = SwitchableRelay
    relay.unavailable = Event()
    return relay


def records(policy, intake_id, evidence_id, case='retained', dy=0):
    def record(n, kind, **details):
        return {'n': n, 'kind': kind, 'intake_id': intake_id, 'evidence_id': evidence_id, **details}

    child_datum = [1, 1 + dy]
    if policy == 'seal':
        seal = 'mark-8' if case == 'redrilled' else ('mark-7' if case != 'seal-lost' else None)
        return [record(1, 'start', datum=[1, 1], seal='mark-7'),
                record(2, 'cover', datum=child_datum, seal=seal)]
    rows = [record(1, 'start', datum=[1, 1], hole_cell=[4, 7])]
    if case == 'redrilled':
        rows += [record(2, 'remove', rect=[3, 6, 5, 8]), record(3, 'drill', at=[4, 7])]
    else:
        rows.append(record(2, 'remove', rect=[8, 0, 20, 12]))
    rows.append(record(len(rows) + 1, 'cover', datum=child_datum, retained=[0, 0, 7, 9]))
    return rows


class CoveredHoleTests(WorkshopTestCase):
    def setUp(self):
        super().setUp()
        self.shop.stop()
        from tempfile import TemporaryDirectory
        directory = TemporaryDirectory(prefix='covered-tests-')
        self.addCleanup(directory.cleanup)
        from demo import WorkshopSession
        self.shop = WorkshopSession(directory.name, switchable_relay)
        self.shop.start()
        self.addCleanup(self.shop.stop)

    def _split(self, covered=True, pass_b=True):
        if covered:
            self.shop.sample['set']['configuration']['covered_hole'] = True
        self.shop.prepare()
        self.parent = self.shop.finish(self.shop.accept('R'))
        self.shop.use('R', 'trial-R')
        split = {'kind': 'split', 'children': [
            {'piece_id': 'A', 'slot': 'A', 'anchors': {'hinge': 'hinge'}},
            {'piece_id': 'B', 'slot': 'B', 'anchors': {'tail': 'hinge'}},
        ]}
        trial = self.shop.trial_message('R', 'trial-R', shift=1, decision=split)
        trial['readings']['p1'][0] += 2
        decision = self.shop.fit('/trials', trial, 201)
        self.assertEqual(decision['outcome'], 'split')
        child = self.shop.delivered(decision, 'A')
        self.other = self.shop.delivered(decision, 'B')
        if pass_b:
            self.shop.pass_piece(self.other, 'trial-B', shift=1)
        return child

    def _return(self, child, policy='seal', case='retained', dy=0, omit=None):
        events = records(policy, child['intake_id'], 'covered-A', case, dy)
        if omit is not None:
            events = [row for row in events if row['n'] != omit]
        return self.shop.cut('/cuts/return', {
            'intake_id': child['intake_id'], 'set_id': 'rehearsal', 'piece_id': 'A',
            'production': child['plan'],
            'covered_hole': {'evidence_id': 'covered-A', 'decision_id': 'trial-R',
                             'parent_handoff_id': self.parent['handoff_id'], 'hole': 'hinge',
                             'translation': [0, dy], 'events': events},
        }, 201)

    def _covered_trial(self, dy=0):
        self.shop.fit('/bench/calibrations', {
            'calibration_id': 'cal-2', 'fixture_id': 'frame', 'offset': NEW_OFFSET}, 201)
        self.shop.use('A', 'trial-A')
        message = self.shop.trial_message('A', 'trial-A')
        message['readings'] = self.shop.readings('A', offset=NEW_OFFSET)
        del message['readings']['hinge']
        message['covered_evidence_id'] = 'covered-A'
        return message

    def test_seal_retained_passes_and_signs(self):
        child = self._split()
        self._return(child)
        message = self._covered_trial()
        result = self.shop.fit('/trials', message, 201)
        self.assertEqual(result['outcome'], 'passed')
        self.assertEqual(result['observation']['corrected']['hinge'], [4, 7])
        source = result['observation']['covered_hole_source']
        self.assertEqual((source['parent_hole'], source['translation']), ('hinge', [0, 0]))
        signed = self.shop.fit('/releases', self.release_message(), 201)
        self.assertEqual(signed['joints'][0]['actual'], [10, 0])
        self.assertEqual(signed['first_receipt'], 'release-Q')
        saved = next(piece for piece in signed['pieces'] if piece['piece_id'] == 'A')
        self.assertEqual(saved['observation']['covered_hole_source'], source)
        self.shop.restart()
        self.assertEqual(self.shop.fit('/releases', self.release_message()), signed)

    def test_translated_hole(self):
        child = self._split()
        self._return(child, dy=1)
        message = self._covered_trial(dy=1)
        result = self.shop.fit('/trials', message, 201)
        self.assertEqual(result['observation']['corrected']['hinge'], [4, 8])
        self.assertEqual(result['observation']['covered_hole_source']['translation'], [0, 1])

    def test_seal_redrill_cannot_borrow(self):
        child = self._split()
        self._return(child, case='redrilled')
        rejected = self.shop.fit('/trials', self._covered_trial(), 409)
        self.assertEqual(rejected['error'], 'covered_seal_broken')
        release = self.shop.fit('/releases', self.release_message(), 202)
        self.assertIsNone(release['first_receipt'])
        self.assertIsNone(self.shop.fit('/bench/uses/trial-A')['return'])

    def test_trace_redrill_or_removal_cannot_borrow(self):
        child = self._split()
        self._return(child, policy='trace', case='redrilled')
        rejected = self.shop.fit('/trials', self._covered_trial(), 409)
        self.assertIn(rejected['error'], ('covered_hole_redrilled', 'covered_hole_material_removed'))

    def test_trace_retained(self):
        child = self._split()
        self._return(child, policy='trace')
        result = self.shop.fit('/trials', self._covered_trial(), 201)
        self.assertEqual(result['observation']['corrected']['hinge'], [4, 7])

    def test_lost_seal_waits_and_cannot_be_rewritten(self):
        child = self._split()
        self._return(child, case='seal-lost')
        message = self._covered_trial()
        waiting = self.shop.fit('/trials', message, 202)
        self.assertEqual(waiting['error'], 'covered_evidence_pending')
        self.assertIsNone(self.shop.fit('/bench/uses/trial-A')['return'])
        rewrite = {'request_id': 'fix-seal', 'set_id': 'rehearsal', 'piece_id': 'A',
                   'evidence_id': 'covered-A',
                   'events': [{'n': 2, 'kind': 'cover', 'intake_id': child['intake_id'],
                               'evidence_id': 'covered-A', 'datum': [1, 1], 'seal': 'mark-7'}]}
        self.assertEqual(self.shop.cut('/cuts/covered-evidence', rewrite, 409)['error'],
                         'covered_event_conflict')
        self.assertEqual(self.shop.fit('/trials', message, 202)['error'], 'covered_evidence_pending')

    def test_late_evidence_with_bench_down_signs(self):
        child = self._split()
        self._return(child, omit=2)
        message = self._covered_trial()
        self.assertEqual(self.shop.fit('/trials', message, 202)['error'], 'covered_evidence_pending')
        supplement = {'request_id': 'late', 'set_id': 'rehearsal', 'piece_id': 'A',
                      'evidence_id': 'covered-A',
                      'events': [{'n': 2, 'kind': 'cover', 'intake_id': child['intake_id'],
                                  'evidence_id': 'covered-A', 'datum': [1, 1], 'seal': 'mark-7'}]}
        added = self.shop.cut('/cuts/covered-evidence', supplement, 201)
        self.assertEqual(self.shop.cut('/cuts/covered-evidence', supplement), added)
        handoff = self.shop.cut('/handoffs/rehearsal/A')
        self.assertEqual([row['n'] for row in handoff['covered_hole']['events']], [1, 2])
        # Retrying the same formal request id now finds the completed bundle.
        result = self.shop.fit('/trials', message, 201)
        self.assertEqual(result['outcome'], 'passed')
        # The pass has been obtained, so the bench going down no longer blocks
        # the signed set.
        self.shop.relay.unavailable.set()
        signed = self.shop.fit('/releases', self.release_message(), 201)
        self.assertEqual(signed['first_receipt'], 'release-Q')

    def test_trace_gap_waits(self):
        child = self._split()
        self._return(child, policy='trace', omit=2)
        self.assertEqual(self.shop.fit('/trials', self._covered_trial(), 202)['error'],
                         'covered_evidence_pending')

    def test_foreign_evidence_rejected(self):
        child = self._split()
        self._return(child, omit=2)
        message = self._covered_trial()
        wrong = dict(message, covered_evidence_id='another-evidence')
        self.assertEqual(self.shop.fit('/trials', wrong, 409)['error'], 'covered_evidence_mismatch')
        stray = {'request_id': 'stray', 'set_id': 'rehearsal', 'piece_id': 'A',
                 'evidence_id': 'covered-A',
                 'events': [{'n': 2, 'kind': 'cover', 'intake_id': 'not-the-intake',
                             'evidence_id': 'covered-A', 'datum': [1, 1], 'seal': 'mark-7'}]}
        self.assertEqual(self.shop.cut('/cuts/covered-evidence', stray, 409)['error'],
                         'covered_intake_mismatch')
        self.assertEqual(self.shop.fit('/trials', message, 202)['error'], 'covered_evidence_pending')

    def test_ordinary_set_unaffected(self):
        self.shop.prepare()
        self.shop.finish(self.shop.accept('R'))
        self.shop.use('R', 'trial-R')
        message = self.shop.trial_message('R', 'trial-R', shift=1)
        del message['readings']['hinge']
        message['covered_evidence_id'] = 'covered-R'
        self.assertEqual(self.shop.fit('/trials', message, 409)['error'], 'covered_hole_not_enabled')

    def test_bench_down_after_complete_evidence(self):
        child = self._split()
        self._return(child)
        message = self._covered_trial()
        # Fixture use happens while the bench is up, so the workshop's own copy
        # already carries the complete bundle.
        self.shop.relay.unavailable.set()
        result = self.shop.fit('/trials', message, 201)
        self.assertEqual(result['outcome'], 'passed')
        signed = self.shop.fit('/releases', self.release_message(), 201)
        self.assertEqual(signed['joints'][0]['actual'], [10, 0])
        self.assertEqual(signed['first_receipt'], 'release-Q')

    def test_translation_must_match_datum(self):
        child = self._split()
        events = records('trace', child['intake_id'], 'covered-A')
        body = {
            'intake_id': child['intake_id'], 'set_id': 'rehearsal', 'piece_id': 'A',
            'production': child['plan'],
            'covered_hole': {'evidence_id': 'covered-A', 'decision_id': 'trial-R',
                             'parent_handoff_id': self.parent['handoff_id'], 'hole': 'hinge',
                             'translation': [0, 1], 'events': events},
        }
        self.assertEqual(self.shop.cut('/cuts/return', body, 409)['error'],
                         'covered_translation_mismatch')

    def test_bad_event_fields(self):
        child = self._split()
        body = {
            'intake_id': child['intake_id'], 'set_id': 'rehearsal', 'piece_id': 'A',
            'production': child['plan'],
            'covered_hole': {'evidence_id': 'covered-A', 'decision_id': 'trial-R',
                             'parent_handoff_id': self.parent['handoff_id'], 'hole': 'hinge',
                             'translation': [0, 0],
                             'events': [{'kind': 'start', 'datum': [1, 1], 'seal': 'm'}]},
        }
        self.assertEqual(self.shop.cut('/cuts/return', body, 400)['error'], 'invalid_fields')

    def test_one_covered_claim_per_set(self):
        child = self._split(pass_b=False)
        self._return(child)
        body = {
            'intake_id': self.other['intake_id'], 'set_id': 'rehearsal', 'piece_id': 'B',
            'production': self.other['plan'],
            'covered_hole': {'evidence_id': 'covered-B', 'decision_id': 'trial-R',
                             'parent_handoff_id': self.parent['handoff_id'], 'hole': 'hinge',
                             'translation': [0, 0], 'events': []},
        }
        self.assertEqual(self.shop.cut('/cuts/return', body, 409)['error'],
                         'covered_hole_already_claimed')

    def test_covered_return_replays_first_reply(self):
        child = self._split()
        first = self._return(child, omit=2)
        base = {
            'intake_id': child['intake_id'], 'set_id': 'rehearsal', 'piece_id': 'A',
            'production': child['plan'],
            'covered_hole': {'evidence_id': 'covered-A', 'decision_id': 'trial-R',
                             'parent_handoff_id': self.parent['handoff_id'], 'hole': 'hinge',
                             'translation': [0, 0],
                             'events': [records('seal', child['intake_id'], 'covered-A')[0]]},
        }
        self.assertEqual(self.shop.cut('/cuts/return', base), first)
        changed = {**base, 'covered_hole': {**base['covered_hole'], 'events': [
            {'n': 1, 'kind': 'start', 'intake_id': child['intake_id'],
             'evidence_id': 'covered-A', 'datum': [1, 1], 'seal': 'mark-9'}]}}
        self.assertEqual(self.shop.cut('/cuts/return', changed, 409)['error'], 'handoff_conflict')
