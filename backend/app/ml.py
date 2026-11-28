import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from sklearn.metrics.pairwise import cosine_similarity
from sklearn.pipeline import make_pipeline

from .seed import LABELS

ARTIFACT_SCHEMA_VERSION = 1
CONFIDENCE_THRESHOLD = 0.30
SIMILARITY_THRESHOLD = 0.20
FALLBACK_LABEL = 'Другое транспортное происшествие'


def _norm(text):
    return ' '.join(re.findall(r'[а-яёa-z0-9]+', str(text).lower()))


def _groups(frame):
    """Join supplied scenario IDs and near duplicates into connected components."""
    texts = frame.text.map(_norm).tolist()
    vectorizer = TfidfVectorizer(analyzer='char', ngram_range=(3, 5))
    similarity = cosine_similarity(vectorizer.fit_transform(texts))
    parents = list(range(len(texts)))

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    def merge(a, b):
        parents[root(a)] = root(b)

    by_id = {}
    for i, row in frame.iterrows():
        group = str(row.get('scenario_group', '')).strip()
        if group and group.lower() != 'nan':
            if group in by_id:
                merge(i, by_id[group])
            by_id[group] = i
    for i in range(len(texts)):
        for j in range(i):
            if similarity[i, j] >= .78 or texts[i] == texts[j]:
                merge(i, j)
    return [root(i) for i in range(len(texts))]


class Classifier:
    """Versioned TF-IDF + logistic-regression artifact with safe degradation."""

    def __init__(self, data: Path, model: Path, meta: Path, load_existing: bool = True):
        self.data, self.model_path, self.meta_path = data, model, meta
        self.pipeline = None
        self.meta = {}
        self.reference = None
        self.load_error = None
        if load_existing and model.exists():
            try:
                self.load()
            except Exception as exc:  # A corrupt or incompatible local artifact must not crash the API.
                self.pipeline = None
                self.reference = None
                self.meta = {}
                self.load_error = f'{type(exc).__name__}: {exc}'

    @property
    def available(self):
        return self.pipeline is not None and self.reference is not None

    def load(self):
        bundle = joblib.load(self.model_path)
        if not isinstance(bundle, dict) or bundle.get('schema_version') != ARTIFACT_SCHEMA_VERSION:
            raise ValueError('Неподдерживаемая версия ML-артефакта')
        if bundle.get('sklearn_version') != sklearn.__version__:
            raise ValueError('Версия scikit-learn не совпадает с версией артефакта')
        if bundle.get('labels') != LABELS:
            raise ValueError('Набор или порядок категорий в артефакте не совпадает')
        pipeline, reference, metadata = bundle.get('pipeline'), bundle.get('reference'), bundle.get('metadata')
        if pipeline is None or reference is None or not isinstance(metadata, dict):
            raise ValueError('ML-артефакт неполон')
        if metadata.get('thresholds') != {'confidence': CONFIDENCE_THRESHOLD, 'similarity': SIMILARITY_THRESHOLD}:
            raise ValueError('Пороги уверенности в артефакте не совпадают с версией сервиса')
        if set(map(str, pipeline.classes_)) != set(LABELS):
            raise ValueError('Классы модели не совпадают с категориями сервиса')
        self.pipeline, self.reference, self.meta = pipeline, reference, metadata
        self.load_error = None

    def _atomic_dump(self, bundle):
        self.model_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.model_path.with_name(f'.{self.model_path.name}.{os.getpid()}.tmp')
        try:
            joblib.dump(bundle, temporary)
            os.replace(temporary, self.model_path)
        finally:
            temporary.unlink(missing_ok=True)

    def _atomic_metadata(self):
        temporary = self.meta_path.with_name(f'.{self.meta_path.name}.{os.getpid()}.tmp')
        temporary.write_text(json.dumps(self.meta, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temporary, self.meta_path)

    def train(self):
        frame = pd.read_csv(self.data, encoding='utf-8-sig').fillna('')
        if not {'text', 'label'}.issubset(frame):
            raise ValueError('В CSV нужны столбцы text и label')
        frame = frame[frame.text.astype(str).str.strip().str.len().between(8, 5000)].reset_index(drop=True)
        if set(frame.label) != set(LABELS):
            raise ValueError('Для обучения нужны примеры каждой из пяти категорий')
        groups = np.array(_groups(frame))
        group_labels = {}
        for group, label in zip(groups, frame.label):
            if group in group_labels and group_labels[group] != label:
                raise ValueError('Одинаковые или перефразированные сообщения имеют разные категории')
            group_labels[group] = label
        counts = {label: len({groups[i] for i in frame.index if frame.label[i] == label}) for label in LABELS}
        if min(counts.values()) < 3:
            raise ValueError('Нужно не менее трёх независимых сценариев каждой категории')

        rng = np.random.default_rng(42)
        test_groups = set()
        for label in LABELS:
            owned = np.array([g for g, value in group_labels.items() if value == label])
            rng.shuffle(owned)
            test_groups.update(owned[:max(1, round(len(owned) * .25))].tolist())
        test = np.array([g in test_groups for g in groups])
        train = ~test

        def build():
            return make_pipeline(
                TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, min_df=1),
                LogisticRegression(max_iter=1600, class_weight='balanced', random_state=42),
            )

        check = build().fit(frame.text[train], frame.label[train])
        prediction = check.predict(frame.text[test])
        matrix = confusion_matrix(frame.label[test], prediction, labels=LABELS).tolist()
        report = classification_report(frame.label[test], prediction, labels=LABELS, output_dict=True, zero_division=0)
        pipeline = build().fit(frame.text, frame.label)
        reference = pipeline.named_steps['tfidfvectorizer'].transform(frame.text)
        version = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        metadata = dict(
            version=version,
            artifact_schema_version=ARTIFACT_SCHEMA_VERSION,
            sklearn_version=sklearn.__version__,
            count=len(frame),
            train_count=int(train.sum()),
            test_count=int(test.sum()),
            groups=len(set(groups)),
            test_groups=len(test_groups),
            accuracy=float(accuracy_score(frame.label[test], prediction)),
            macro_f1=float(report['macro avg']['f1-score']),
            matrix=matrix,
            labels=LABELS,
            thresholds={'confidence': CONFIDENCE_THRESHOLD, 'similarity': SIMILARITY_THRESHOLD},
            caution='Синтетические данные. Отложенная проверка разделяет сценарии и близкие перефразирования; качество на реальных происшествиях не доказано. Небольшая проверочная выборка не даёт надёжной оценки эксплуатации.',
        )
        bundle = dict(
            schema_version=ARTIFACT_SCHEMA_VERSION,
            sklearn_version=sklearn.__version__,
            labels=LABELS,
            metadata=metadata,
            pipeline=pipeline,
            reference=reference,
        )
        self._atomic_dump(bundle)
        self.pipeline, self.reference, self.meta = pipeline, reference, metadata
        self.load_error = None
        self._atomic_metadata()
        return self.meta

    def predict(self, text):
        # Keep a consistent immutable snapshot if a retrain publishes a new model concurrently.
        pipeline, reference = self.pipeline, self.reference
        if pipeline is None or reference is None:
            raise ValueError('Модель классификации временно недоступна')
        normalized = _norm(text)
        vectorizer = pipeline.named_steps['tfidfvectorizer']
        vec = vectorizer.transform([text])
        probabilities = pipeline.predict_proba([text])[0]
        scores = dict(zip(map(str, pipeline.classes_), map(float, probabilities)))
        if set(scores) != set(LABELS):
            raise ValueError('Классы модели не совпадают с категориями сервиса')
        raw_label = max(scores, key=scores.get)
        confidence = scores[raw_label]
        similarity = float(cosine_similarity(vec, reference).max()) if vec.nnz else 0.0
        empty_features = not normalized or vec.nnz == 0
        low = empty_features or similarity < SIMILARITY_THRESHOLD or confidence < CONFIDENCE_THRESHOLD
        reasons = []
        if empty_features:
            reasons.append('после предобработки не найдено известных текстовых признаков')
        if confidence < CONFIDENCE_THRESHOLD:
            reasons.append(f'уверенность {confidence:.2f} ниже порога {CONFIDENCE_THRESHOLD:.2f}')
        if similarity < SIMILARITY_THRESHOLD:
            reasons.append(f'сходство {similarity:.2f} ниже порога {SIMILARITY_THRESHOLD:.2f}')
        return dict(
            label=FALLBACK_LABEL if low else raw_label,
            raw_label=raw_label,
            scores=scores,
            confidence=confidence,
            low_confidence=low,
            fallback_applied=low,
            fallback_reason='; '.join(reasons) if low else None,
            closest_training_similarity=similarity,
            thresholds={'confidence': CONFIDENCE_THRESHOLD, 'similarity': SIMILARITY_THRESHOLD},
            confidence_note=(
                'Надёжной категории нет: применён безопасный fallback «Другое транспортное происшествие»; требуется уточнение и проверка специалиста.'
                if low else
                'Оценки классов не являются подтверждённой точностью на реальных сообщениях.'
            ),
        )
