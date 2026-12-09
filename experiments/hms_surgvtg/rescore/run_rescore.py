#!/usr/bin/env python3
"""Run the documented numeric evaluator without generating new predictions."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time


PROJECT = Path(os.environ.get('SURGICAL_PROJECT_ROOT', Path(__file__).resolve().parents[3])).expanduser().resolve()
OUT = Path(__file__).resolve().parent
SOURCE = Path(os.environ.get('GEMINI_RUN', PROJECT / 'benchmark/outputs/hms_surgvtg_argon_eval_20261208_v1'))
PYTHON = Path(sys.executable)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> None:
    preflight = json.loads((OUT / 'preflight.json').read_text())
    assert len(preflight) == 2 and all(r['exit_code'] == 0 for r in preflight), 'Preflight failed or incomplete'
    expected = json.loads((OUT / 'snapshot_source_sha256.json').read_text())
    remote_fingerprints = json.loads((OUT / 'evaluator_source_sha256.json').read_text())
    assert expected == remote_fingerprints, 'Downloaded evaluator snapshot differs from remote source'
    for name, sha in expected.items():
        assert digest(PROJECT / 'benchmark' / name) == sha, 'Evaluator changed: ' + name
    original_hash = digest(SOURCE / 'all_predictions.json')
    subprocess.run([str(PYTHON), str(OUT / 'adapt_predictions.py'), '--source', str(SOURCE),
                    '--spec', str(PROJECT / 'benchmark/schemas/cholect50_spec.json'), '--out', str(OUT)], check=True)
    converted = json.loads((OUT / 'pred_case.json').read_text())
    queries = json.loads((SOURCE / 'queries.json').read_text())
    gt_root = PROJECT / 'benchmark/gt_formatted/cholect50'
    gt = json.loads((gt_root / 'gt_case.json').read_text())
    duration_map = {v['video_id']: float(v['duration_sec']) for v in gt['videos']}
    for q in queries:
        assert float(q['duration_sec']) == duration_map[q['video']], 'Timeline mismatch: ' + q['video']
    gt_files = [gt_root / 'gt_case.json', gt_root / gt.get('frames_manifest_file', 'gt_frames_1hz.jsonl')]
    gt_hashes = {str(p.relative_to(PROJECT)): digest(p) for p in gt_files}
    (OUT / 'gt_source_sha256.json').write_text(json.dumps(gt_hashes, indent=2) + '\n')
    pred_hash = digest(OUT / 'pred_case.json')
    results = {}
    commands = []
    for split in ['test', 'val', 'val_test']:
        dest = OUT / split
        assert not (dest / 'eval_report.json').exists(), 'Do not overwrite an existing result: ' + split
        command = [str(PYTHON), 'benchmark/tools/evaluate.py', '--case', 'cholect50',
                   '--pred', str(OUT / 'pred_case.json'), '--out-dir', str(dest),
                   '--split', split, '--mode', 'cholect50', '--action-mode', 'numeric',
                   '--hallucination-lambda', '0.5']
        commands.append(command)
        start = time.monotonic()
        with (OUT / (split + '.eval.log')).open('w') as log:
            result = subprocess.run(command, cwd=PROJECT, stdout=log, stderr=subprocess.STDOUT, timeout=180)
        if result.returncode:
            print((OUT / (split + '.eval.log')).read_text()[-6000:], flush=True)
            raise RuntimeError('Evaluation failed: ' + split)
        report = json.loads((dest / 'eval_report.json').read_text())
        assert report['diagnostics']['judge_api_usage']['calls'] == 0
        assert report['diagnostics']['invalid_segments_dropped'] == 0
        assert report['diagnostics']['overlap_trimmed_count'] == 0
        assert report['diagnostics']['invalid_actions_dropped'] == 0
        assert report['action_metrics']['map_metrics'] is None, 'Do not fabricate confidence-based mAP'
        assert set(report['evaluated_videos']) <= set(converted['target_videos'])
        assert (dest / 'eval_scores.png').is_file()
        result_summary = {k: report[k] for k in ['evaluation_split', 'evaluated_videos', 'overall_score',
                          'temporal_score', 'action_score', 'hallucination_score', 'score_std', 'temporal_metrics', 'diagnostics']}
        result_summary['elapsed_sec'] = round(time.monotonic() - start, 3)
        result_summary['action_metrics'] = report['action_metrics']
        results[split] = result_summary
        print(json.dumps({'split': split, 'overall_score': report['overall_score'],
                          'temporal_score': report['temporal_score'], 'action_score': report['action_score'],
                          'hallucination_score': report['hallucination_score'],
                          'api_calls': 0, 'elapsed_sec': result_summary['elapsed_sec']}, ensure_ascii=False), flush=True)
    assert digest(SOURCE / 'all_predictions.json') == original_hash
    assert digest(OUT / 'pred_case.json') == pred_hash
    for name, sha in expected.items():
        assert digest(PROJECT / 'benchmark' / name) == sha, 'Evaluator changed during scoring: ' + name
    for name, sha in gt_hashes.items():
        assert digest(PROJECT / name) == sha, 'GT changed during scoring: ' + name
    combined = json.loads((OUT / 'val_test/eval_report.json').read_text())
    separate = [json.loads((OUT / split / 'eval_report.json').read_text()) for split in ['val', 'test']]
    combined_rows = {r['video_id']: r for r in combined['per_video_summary']}
    for report in separate:
        for row in report['per_video_summary']:
            assert row == combined_rows[row['video_id']], 'Split-dependent per-video score'
    verification = {'status': 'passed', 'original_predictions_unchanged': True,
                    'converted_predictions_unchanged_during_scoring': True, 'all_source_intervals_preserved': True,
                    'evaluator_and_gt_unchanged_during_scoring': True, 'split_scores_consistent_per_video': True,
                    'new_inference_api_calls': 0, 'judge_api_calls': 0,
                    'source_prediction_bytes_sha256': original_hash, 'converted_prediction_bytes_sha256': pred_hash,
                    'evaluated_splits': list(results), 'commands': commands}
    (OUT / 'rescore_summary.json').write_text(json.dumps(results, ensure_ascii=False, indent=2) + '\n')
    (OUT / 'verification.json').write_text(json.dumps(verification, ensure_ascii=False, indent=2) + '\n')
    print('RESCORE_VERIFIED', flush=True)


if __name__ == '__main__':
    main()
