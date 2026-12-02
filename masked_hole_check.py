"""Exercise the workshop's covered-hole requests through the public API."""

import argparse
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from assembly.service import build_workshop_server
from cut.service import build_cut_server
from demo import WorkshopSession, serve
from tests.support import RelayHandler, build_relay
from workshop_http import PeerUnavailable, request_json, server_url


RELEASE = {'request_id': 'Q', 'set_id': 'rehearsal'}
USE_PATH = '/bench/uses/trial-A'
HANDOFF_PATH = '/handoffs/rehearsal/A'
NEW_OFFSET = [7, 3]


def expect(actual, expected):
    if actual != expected:
        raise AssertionError({'expected': expected, 'actual': actual})


class CutRelay(RelayHandler):
    def _relay(self, method):
        if self.server.unavailable.is_set():
            self.close_connection = True
            return
        super()._relay(method)


class ReleaseRelay(RelayHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers['Content-Length']))
        self.server.reply = request_json(self.server.upstream, 'POST', self.path, json.loads(data))
        self.close_connection = True


def relay_for_cut(upstream):
    relay = build_relay(upstream)
    relay.RequestHandlerClass = CutRelay
    relay.unavailable = Event()
    return relay


def prepare(shop, covered=False, vertical_shift=0):
    if covered:
        shop.sample['set']['configuration']['covered_hole'] = True
    shop.prepare()
    parent = shop.finish(shop.accept('R'))
    shop.use('R', 'trial-R')
    split = {'kind': 'split', 'children': [
        {'piece_id': 'A', 'slot': 'A', 'anchors': {'hinge': 'hinge'}},
        {'piece_id': 'B', 'slot': 'B', 'anchors': {'tail': 'hinge'}},
    ]}
    trial = shop.trial_message('R', 'trial-R', shift=1, decision=split)
    trial['readings']['p1'][0] += 2
    decision = shop.fit('/trials', trial, 201)
    expect(decision['outcome'], 'split')
    expect(decision['observation']['corrected']['hinge'], [4, 7])
    child = shop.delivered(decision, 'A')
    other = shop.delivered(decision, 'B')
    shop.finish(other)
    shop.use('B', 'trial-B')
    trial_b = shop.trial_message('B', 'trial-B', shift=1)
    trial_b['readings']['hinge'][1] += vertical_shift
    expect(shop.fit('/trials', trial_b, 201)['outcome'], 'passed')
    shop.fit('/bench/calibrations', {
        'calibration_id': 'cal-2', 'fixture_id': 'frame', 'offset': NEW_OFFSET,
    }, 201)
    return parent, child, other


def pending(shop):
    release = shop.fit('/releases', RELEASE, 202)
    expect((release['state'], release['first_receipt']), ('pending', None))
    expect(shop.fit('/releases/Q')['first_receipt'], None)
    expect(shop.fit(USE_PATH)['return'], None)


def trial_a(shop):
    trial = shop.trial_message('A', 'trial-A')
    trial['readings'] = shop.readings('A', offset=NEW_OFFSET)
    return trial


def baseline():
    with TemporaryDirectory(prefix='covered-hole-v1-') as directory, WorkshopSession(directory) as shop:
        _, child, _ = prepare(shop)
        shop.finish(child)
        shop.use('A', 'trial-A')
        trial = trial_a(shop)
        actual_reading = trial['readings'].pop('hinge')
        shop.fit('/trials', trial, 400)
        pending(shop)
        trial['readings']['hinge'] = actual_reading
        expect(shop.fit('/trials', trial, 201)['outcome'], 'passed')
        rejected = shop.fit('/releases', RELEASE, 409)
        expect(rejected['joints'][0]['actual'], [11, 0])
        shop.restart()
        expect(shop.fit('/releases/Q')['first_receipt'], None)
        print(json.dumps({'case': 'ordinary_measured_joint', 'displacement': [11, 0], 'first_receipt': None}))


def site_events(policy, intake_id, evidence_id, case, vertical_shift):
    def record(number, kind, **details):
        return {'n': number, 'kind': kind, 'intake_id': intake_id,
                'evidence_id': evidence_id, **details}

    child_datum = [1, 1 + vertical_shift]
    if policy == 'seal':
        observed_seal = 'mark-7'
        if case == 'redrilled':
            observed_seal = 'mark-8'
        if case == 'seal-lost':
            observed_seal = None
        return [record(1, 'start', datum=[1, 1], seal='mark-7'),
                record(2, 'cover', datum=child_datum, seal=observed_seal)]
    records = [record(1, 'start', datum=[1, 1], hole_cell=[4, 7])]
    if case == 'redrilled':
        records.extend([record(2, 'remove', rect=[3, 6, 5, 8]), record(3, 'drill', at=[4, 7])])
    else:
        records.append(record(2, 'remove', rect=[8, 0, 20, 12]))
    records.append(record(len(records) + 1, 'cover', datum=child_datum, retained=[0, 0, 7, 9]))
    return records


def sign_with_lost_reply(shop):
    relay = build_relay(shop.fit_url)
    relay.RequestHandlerClass = ReleaseRelay
    with serve(relay):
        try:
            request_json(server_url(relay), 'POST', '/releases', RELEASE)
        except PeerUnavailable:
            status, first = relay.reply
            expect(status, 201)
        else:
            raise AssertionError('The signing reply reached the caller')
    expect(shop.fit('/releases/Q'), first)
    return first


def feature_case(policy, case):
    with TemporaryDirectory(prefix='covered-hole-') as directory, WorkshopSession(directory, relay_for_cut) as shop:
        dy = int(case == 'translated')
        parent, child, other = prepare(shop, covered=True, vertical_shift=dy)
        evidence_id = 'covered-A'
        records = site_events(policy, child['intake_id'], evidence_id, case, dy)
        hold_back = case in ('late', 'foreign') or (policy, case) == ('trace', 'trace-gap')
        omitted = records[1:2] if hold_back else []
        first_records = records[:1] + records[2:] if hold_back else records
        covered = {
            'evidence_id': evidence_id, 'decision_id': 'trial-R',
            'parent_handoff_id': parent['handoff_id'], 'hole': 'hinge',
            'translation': [0, dy], 'events': first_records,
        }
        return_request = {
            'intake_id': child['intake_id'], 'set_id': 'rehearsal', 'piece_id': 'A',
            'production': child['plan'], 'covered_hole': covered,
        }
        returned = shop.cut('/cuts/return', return_request, 201)
        shop.use('A', 'trial-A')
        trial = trial_a(shop)
        del trial['readings']['hinge']
        trial['covered_evidence_id'] = evidence_id

        if case == 'redrilled':
            shop.fit('/trials', trial, 409)
            pending(shop)
            return {'trial_status': 409, 'first_receipt': None}

        if hold_back or (policy, case) == ('seal', 'seal-lost'):
            shop.fit('/trials', trial, 202)
            pending(shop)
        if case == 'foreign':
            shop.cut('/cuts/covered-evidence', {
                'request_id': 'wrong-intake', 'set_id': 'rehearsal', 'piece_id': 'A',
                'evidence_id': evidence_id, 'events': [dict(omitted[0], intake_id=other['intake_id'])],
            }, 409)
            shop.fit('/trials', dict(trial, covered_evidence_id='another-evidence'), 409)
            shop.fit('/trials', trial, 202)
            pending(shop)
            return {'foreign_status': 409, 'trial_status': 202, 'first_receipt': None}
        if case == 'late':
            supplement = {
                'request_id': 'late-original', 'set_id': 'rehearsal', 'piece_id': 'A',
                'evidence_id': evidence_id, 'events': omitted,
            }
            added = shop.cut('/cuts/covered-evidence', supplement, 201)
            expect(shop.cut('/cuts/covered-evidence', supplement), added)
            expect(shop.cut('/cuts/return', return_request), returned)
            current = shop.cut(HANDOFF_PATH)
            expect(sorted(record['n'] for record in current['covered_hole']['events']),
                   list(range(1, len(records) + 1)))
        if case != 'late' and (hold_back or (policy, case) == ('seal', 'seal-lost')):
            return {'trial_status': 202, 'first_receipt': None}

        if case == 'retained':
            shop.relay.unavailable.set()
        passed = shop.fit('/trials', trial, 201)
        expect(passed['outcome'], 'passed')
        expect(passed['observation']['corrected']['hinge'], [4, 7 + dy])
        expect(passed['observation']['corrected']['p0'], [0, 0])
        expect(passed['observation']['raw'], trial['readings'])
        source = passed['observation']['covered_hole_source']
        expected_source = {
            'parent_trial_id': 'trial-R', 'parent_handoff_id': parent['handoff_id'],
            'handoff_id': returned['handoff_id'], 'evidence_id': evidence_id,
            'parent_hole': 'hinge', 'hole': 'hinge', 'translation': [0, dy],
        }
        expect({key: source[key] for key in expected_source}, expected_source)
        signed = sign_with_lost_reply(shop) if case == 'retained' else shop.fit('/releases', RELEASE, 201)
        expect(signed['state'], 'signed')
        if not signed['first_receipt']:
            raise AssertionError('The signed set is missing its first receipt')
        expect(signed['joints'][0]['actual'], [10, 0])
        saved_a = next(piece for piece in signed['pieces'] if piece['piece_id'] == 'A')
        expect(saved_a['observation']['covered_hole_source'], source)
        if case in ('retained', 'late'):
            shop.restart()
            shop.relay.unavailable.set()
            expect(shop.fit('/trials', trial), passed)
            expect(shop.fit('/releases', RELEASE), signed)
            expect(shop.fit('/releases/Q'), signed)
            amended = dict(trial, readings=dict(trial['readings'], p0=[8, 3]))
            shop.fit('/trials', amended, 409)
        return {'trial_status': 201, 'displacement': signed['joints'][0]['actual'],
                'first_receipt': signed['first_receipt'], 'source': source}


def launch(host, port):
    if host != '127.0.0.1':
        raise ValueError('Only the loopback address 127.0.0.1 is supported')
    state_dir = Path(os.environ.get('POINTWISE_STATE_DIR', '.workshop-state'))
    state_dir.mkdir(parents=True, exist_ok=True)
    with build_workshop_server(state_dir / 'workshop.sqlite', port=port) as workshop:
        base_handler = workshop.RequestHandlerClass

        class RuntimeHandler(base_handler):
            def route(self, method, path, query, body):
                if method == 'GET' and path == ('healthz',) and not query:
                    return 200, {'workshop': server_url(self.server), 'cut': self.server.peer}
                return super().route(method, path, query, body)

        workshop.RequestHandlerClass = RuntimeHandler
        with serve(build_cut_server(state_dir / 'cut.sqlite', server_url(workshop))) as cut:
            workshop.peer = server_url(cut)
            print(server_url(workshop), flush=True)
            try:
                workshop.serve_forever()
            except KeyboardInterrupt:
                return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('baseline')
    feature = commands.add_parser('feature')
    feature.add_argument('policy', choices=('seal', 'trace'))
    server = commands.add_parser('serve')
    server.add_argument('host')
    server.add_argument('port', type=int)
    args = parser.parse_args()
    if args.command == 'serve':
        launch(args.host, args.port)
    elif args.command == 'baseline':
        baseline()
    else:
        for case in ('retained', 'redrilled', 'late', 'foreign', 'translated', 'trace-gap', 'seal-lost'):
            result = feature_case(args.policy, case)
            print(json.dumps({'case': case, 'policy': args.policy, **result}, ensure_ascii=False))


if __name__ == '__main__':
    main()
