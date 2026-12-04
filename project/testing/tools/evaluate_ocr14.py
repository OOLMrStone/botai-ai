#!/usr/bin/env python3
"""Prepare an OCR-only review or score saved judgments for a FIPI 2026 snapshot."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path


REFERENCES = Path(__file__).resolve().parents[1] / 'evals/14/fipi/ocr-review.json'
VERDICTS = ('yes', 'almost', 'no')
JUDGE_INSTRUCTIONS = (
    'Review each candidate against the photo and approved OCR reference. '
    'Judge what the student wrote, including errors in their math. '
    'Missing or wrong digits, exponents, mathematical signs, grouping with a different meaning, '
    'missing steps and misread arcs are material. Harmless punctuation or equivalent layout '
    'are not material. Note minor transcription issues separately. '
    'Use historical comments for context. Decide independently for the current candidate. '
    'If the photo and reference conflict, flag the conflict and explain your reading. '
    'Return yes, almost or no for each candidate, with a comment.'
)


def load(path):
    data = path.read_bytes()
    return json.loads(data), sha256(data).hexdigest()


def candidate_cases(reference_path, references, snapshot):
    cases = {}
    for case_id, result in snapshot['cases'].items():
        if case_id not in references:
            raise ValueError(f'Unknown FIPI case: {case_id}')
        reference = references[case_id]
        hashes = reference['photo_sha256']
        photos = [reference_path.parent / case_id / name for name in reference['photos']]
        if ([sha256(photo.read_bytes()).hexdigest() for photo in photos] != hashes
                or result['image_sha256'] != hashes):
            raise ValueError(f'Photo mismatch for {case_id}')
        case = {
            'photos': [str(photo.resolve()) for photo in photos],
            'reference_lines': reference['reference_lines'],
            'ocr_status': result['status'],
        }
        if result['status'] == 'ok':
            lines = [row['text'] for row in result['lines']]
            if not lines or not all(isinstance(line, str) and line.strip() for line in lines):
                raise ValueError(f'Missing OCR text for {case_id}')
            astra = reference.get('astra') or {}
            case.update({
                'candidate_lines': lines,
                'historical_human_comment': reference['human']['comment'],
                'historical_astra_notes': {
                    key: astra[key] for key in ('material_mismatches', 'minor_notes', 'reference_corrections')
                    if key in astra
                },
            })
        cases[case_id] = case
    if not cases:
        raise ValueError('OCR snapshot is empty')
    return cases


def score(cases, judgments):
    completed = {case_id for case_id, case in cases.items() if case['ocr_status'] == 'ok'}
    if set(judgments) != completed:
        raise ValueError('Judgments must cover exactly the cases with completed OCR')
    for case_id, judgment in judgments.items():
        if judgment['verdict'] not in VERDICTS or not isinstance(judgment['comment'], str):
            raise ValueError(f'Invalid judgment for {case_id}')
    counts = Counter(judgment['verdict'] for judgment in judgments.values())
    return {
        'total': len(cases),
        **{verdict: counts[verdict] for verdict in VERDICTS},
        'ocr_failed': len(cases) - len(completed),
        'strict_accuracy': counts['yes'] / len(cases),
    }


def evaluate(reference_path, snapshot_path, *, baseline=False, judgments_path=None):
    references, reference_digest = load(reference_path)
    snapshot, snapshot_digest = load(snapshot_path)
    metadata = {'reference_sha256': reference_digest, 'ocr_snapshot_sha256': snapshot_digest}
    cases = candidate_cases(reference_path, references['cases'], snapshot)
    if not baseline and judgments_path is None:
        return {**metadata, 'instructions': JUDGE_INSTRUCTIONS, 'cases': cases}

    if baseline:
        if snapshot_digest != references['ocr_snapshot_sha256']:
            raise ValueError('Historical judgments only apply to the recorded baseline snapshot')
        judgments = {case_id: reference['human'] for case_id, reference in references['cases'].items()}
        source = 'historical human review'
    else:
        review, _ = load(judgments_path)
        if any(review.get(key) != value for key, value in metadata.items()):
            raise ValueError('Judgments were recorded for a different snapshot or reference set')
        judgments = review['cases']
        source = 'submitted judgments'
    return {**metadata, 'source': source, 'summary': score(cases, judgments), 'cases': judgments}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path, help='Saved OCR snapshot')
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--baseline', action='store_true', help='Report the recorded human baseline')
    modes.add_argument('--judgments', type=Path, help='Score judgments bound to this snapshot and reference set')
    args = parser.parse_args()
    try:
        result = evaluate(REFERENCES, args.snapshot, baseline=args.baseline, judgments_path=args.judgments)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
