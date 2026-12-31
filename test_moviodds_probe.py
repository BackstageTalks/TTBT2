import io
import json
import unittest
from pathlib import Path
from urllib.error import HTTPError

import moviodds_probe as M

ROW = dict(fixture_id='1', sport='table_tennis', league='Example League', home='A B', away='C D', final_score='3-1',
           status='finished', periods=[dict(name='1', score='11-7', extra={'x': 1})], finished_at='2026-01-01T10:00:00Z',
           odds={'home': 1.5})


class Reply(io.BytesIO):
    def __init__(self, data, status=200):
        super().__init__(data)
        self.status = status


class Opener:
    def __init__(self, answer):
        self.answer, self.requests = answer, []

    def open(self, request, timeout):
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def answer(*found):
    return Reply(json.dumps(dict(sport='table_tennis', count=len(found), source='postgres', results=found)).encode())


class Probe(unittest.TestCase):
    def test_one_results_request_without_prices(self):
        opener = Opener(answer(ROW, dict(ROW, fixture_id='2', status='unknown', periods=None)))
        report = M.probe('2026-01-01', 'secret-key', opener)
        request, = opener.requests
        self.assertEqual(request.full_url, 'https://moviodds.com/results?sport=table_tennis&date=2026-01-01')
        self.assertEqual(request.get_header('X-api-key'), 'secret-key')
        self.assertEqual(report['state'], 'complete')
        self.assertEqual(report['leagues'], {'Example League': dict(rows=2, finished=1, unknown=1, with_periods=1, repeated_id=0)})
        self.assertEqual(report['results'][0]['periods'], [dict(name='1', score='11-7')])
        self.assertNotIn('odds', json.dumps(report).replace('moviodds', ''))
        self.assertNotIn('secret-key', json.dumps(report))

    def test_refusal_and_failure_stop_after_one_request(self):
        for code in (401, 403, 429, 503, 302):
            opener = Opener(HTTPError('u', code, 'secret-key', {}, None))
            report = M.probe('2026-01-01', 'secret-key', opener)
            self.assertEqual((report['state'], report['http_status'], len(opener.requests)), ('refused', code, 1))
        for bad in (Reply(b'{'), Reply(b'[]'), Reply(b'{"results":[1]}'), Reply(b'{}', 204), OSError('secret-key')):
            opener = Opener(bad)
            report = M.probe('2026-01-01', 'secret-key', opener)
            self.assertEqual((report['state'], len(opener.requests)), ('failed', 1))
            self.assertNotIn('secret-key', json.dumps(report))

    def test_no_request_without_a_key_or_a_valid_day(self):
        for day, key in (('2026-01-01', ''), ('2026-01-01', None), ('2026-13-01', 'k'), ('x&sport=soccer', 'k')):
            opener = Opener(answer(ROW))
            with self.assertRaises(ValueError):
                M.probe(day, key, opener)
            self.assertFalse(opener.requests)

    def test_workflow_is_manual_and_keeps_the_key_in_one_step(self):
        text = Path('.github/workflows/moviodds-manual.yml').read_text(encoding='utf8')
        self.assertNotIn('schedule', text)
        self.assertNotIn('upload-artifact', text)
        self.assertEqual(text.count('secrets.MOV'), 1)
        self.assertEqual(text.count('moviodds_probe.py'), 1)


if __name__ == '__main__':
    unittest.main()
