import json
import random
import string
import tempfile
import unittest
from pathlib import Path

import joblib
from fastapi.testclient import TestClient

from app import main
from app.ml import Classifier, FALLBACK_LABEL
from app.seed import LABELS
from app.service import Repository


class ResilienceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.original_repo = main.repo
        main.repo = Repository(Path(self.temp.name) / 'test.sqlite3')
        self.client = TestClient(main.app, raise_server_exceptions=False)

    def tearDown(self):
        main.repo = self.original_repo
        self.client.close()
        self.temp.cleanup()

    @staticmethod
    def payload(description, **updates):
        result = dict(
            description=description,
            place='',
            time='',
            routes='',
            duration_minutes=None,
            details='',
            safety_confirmed=False,
            detour_confirmed=False,
            stops_known=False,
            turnaround_confirmed=False,
            reserve_available=False,
            release_adjustment_confirmed=False,
        )
        result.update(updates)
        return result

    def test_invalid_and_oversized_descriptions_are_controlled_4xx(self):
        values = ['', '        ', 'я', '😀🚧🚌🔥😀🚧🚌🔥', '!@#$%^&*()_+', 'а' * 10_000, 'б' * 100_000]
        for value in values:
            with self.subTest(length=len(value), preview=value[:10]):
                response = self.client.post('/api/analyze', json=self.payload(value))
                self.assertEqual(response.status_code, 422)
                self.assertIsInstance(response.json().get('detail'), str)
                self.assertNotIn('Traceback', response.text)

    def test_mixed_markup_sql_typos_and_multiple_incidents_never_return_500(self):
        values = [
            '<script>alert(1)</script> SELECT * FROM incidents WHERE 1=1; --',
            'Автобуз сломалса на route 12 🚧 engine fault, нужна помошь',
            'Автобус сломался, одновременно улица перекрыта, но диспетчер сообщает, что проезд открыт',
            '{"event":"ДТП","route":12,"note":"<b>test</b>"}',
        ]
        for value in values:
            with self.subTest(value=value):
                response = self.client.post('/api/analyze', json=self.payload(value))
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertIn(result['analysis']['classification']['label'], LABELS)
                self.assertEqual(len(result['analysis']['actions']), 5)
                self.assertGreater(len(result['analysis']['clarifying_questions']), 0)
                self.assertNotIn('Traceback', response.text)

    def test_empty_vector_and_unknown_words_use_explicit_fallback(self):
        for value in ['', '😀🚧🔥', '!@#$%^&*', 'abracadabra quux xyzzy']:
            with self.subTest(value=value):
                result = main.model.predict(value)
                self.assertEqual(result['label'], FALLBACK_LABEL)
                self.assertTrue(result['fallback_applied'])
                self.assertTrue(result['low_confidence'])
                self.assertTrue(result['fallback_reason'])

    def test_low_confidence_always_requires_specialist_and_clarification(self):
        payload = self.payload(
            '<script>alert(1)</script> SELECT value FROM unknown_table',
            place='Улица Проверочная',
            routes='12',
            duration_minutes=30,
            safety_confirmed=True,
        )
        result = self.client.post('/api/analyze', json=payload).json()['analysis']
        self.assertTrue(result['classification']['fallback_applied'])
        self.assertTrue(result['specialist_required'])
        self.assertIn('Уточните тип события, его влияние на движение и источник сообщения.', result['clarifying_questions'])

    def test_prediction_is_deterministic_and_class_mapping_is_named(self):
        text = 'На линии у автобуса отказал двигатель, машина остановилась'
        first = main.model.predict(text)
        for _ in range(10):
            self.assertEqual(main.model.predict(text), first)
        self.assertEqual(set(first['scores']), set(LABELS))
        self.assertAlmostEqual(sum(first['scores'].values()), 1.0, places=7)

    def test_seeded_fuzz_property_for_arbitrary_text(self):
        rng = random.Random(42)
        alphabet = string.ascii_letters + string.digits + ' абвгдеёжзийклмнопрстуфхцчшщъыьэюя😀🚧<>/{}[];\n\t'
        for _ in range(250):
            value = ''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 350)))
            result = main.model.predict(value)
            self.assertIn(result['label'], LABELS)
            self.assertEqual(set(result['scores']), set(LABELS))
            self.assertTrue(all(0 <= score <= 1 for score in result['scores'].values()))
            self.assertAlmostEqual(sum(result['scores'].values()), 1.0, places=7)

    def test_corrupt_model_degrades_to_health_and_controlled_503(self):
        base = Path(self.temp.name) / 'broken'
        base.mkdir()
        artifact = base / 'classifier.joblib'
        artifact.write_bytes(b'not a joblib artifact')
        broken = Classifier(main.model.data, artifact, base / 'meta.json')
        self.assertFalse(broken.available)
        self.assertTrue(broken.load_error)
        original_model = main.model
        main.model = broken
        try:
            health = self.client.get('/api/health')
            self.assertEqual(health.status_code, 200)
            self.assertFalse(health.json()['ok'])
            response = self.client.post('/api/analyze', json=self.payload('Автобус сломался на маршруте'))
            self.assertEqual(response.status_code, 503)
            self.assertNotIn('Traceback', response.text)
        finally:
            main.model = original_model

    def test_versioned_artifact_is_self_contained(self):
        base = Path(self.temp.name) / 'artifact'
        base.mkdir()
        data = base / 'training.csv'
        data.write_bytes(main.model.data.read_bytes())
        artifact = base / 'classifier.joblib'
        metadata = base / 'metadata.json'
        trained = Classifier(data, artifact, metadata, load_existing=False)
        expected = trained.train()
        metadata.unlink()
        loaded = Classifier(data, artifact, metadata)
        self.assertTrue(loaded.available)
        self.assertEqual(loaded.meta['version'], expected['version'])
        self.assertEqual(loaded.meta['labels'], LABELS)

    def test_incompatible_version_and_label_order_are_rejected(self):
        base = Path(self.temp.name) / 'incompatible'
        base.mkdir()
        data = base / 'training.csv'
        data.write_bytes(main.model.data.read_bytes())
        artifact = base / 'classifier.joblib'
        metadata = base / 'metadata.json'
        Classifier(data, artifact, metadata, load_existing=False).train()
        bundle = joblib.load(artifact)
        bundle['sklearn_version'] = '0.0-incompatible'
        joblib.dump(bundle, artifact)
        incompatible = Classifier(data, artifact, metadata)
        self.assertFalse(incompatible.available)
        self.assertIn('scikit-learn', incompatible.load_error)

        bundle['sklearn_version'] = main.model.meta['sklearn_version']
        bundle['labels'] = list(reversed(LABELS))
        joblib.dump(bundle, artifact)
        wrong_labels = Classifier(data, artifact, metadata)
        self.assertFalse(wrong_labels.available)
        self.assertIn('порядок категорий', wrong_labels.load_error)

    def test_rules_are_reproducible_and_ask_explicit_questions(self):
        payload = self.payload('На улице столкнулись автомобили, движение затруднено')
        analogs = main.repo.analogs(payload['description'])
        first = main.repo.rank(payload, analogs)
        second = main.repo.rank(payload, analogs)
        self.assertEqual(first, second)
        self.assertEqual(len(first['clarifying_questions']), 4)
        self.assertTrue(first['specialist_required'])

    def test_malformed_json_and_long_decision_fields_are_controlled(self):
        malformed = self.client.post('/api/analyze', content=b'{oops', headers={'Content-Type': 'application/json'})
        self.assertEqual(malformed.status_code, 422)
        created = self.client.post('/api/analyze', json=self.payload('На маршруте сломался автобус, рейс остановлен')).json()
        decision = {'action': 'Ожидание восстановления движения', 'notes': 'x' * 6000}
        response = self.client.put(f'/api/incidents/{created["id"]}/decision', json=decision)
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('Traceback', response.text)


if __name__ == '__main__':
    unittest.main()
