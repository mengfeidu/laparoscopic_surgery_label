#!/usr/bin/env python3
"""Evaluate frozen predictions only; never feeds GT or scores back to inference."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parent
PROJECT = Path(os.environ.get('SURGICAL_PROJECT_ROOT', Path(__file__).resolve().parents[3])).expanduser().resolve()
BENCH=PROJECT/'benchmark'


def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()


def hashes():
    expected=json.loads((ROOT/'expected_benchmark_sha256.json').read_text())
    current={p:sha(BENCH/p) for p in expected}
    assert current==expected,'Benchmark changed since Gemini scoring; must rescore all models identically'
    gt_expected=json.loads((ROOT/'expected_gt_sha256.json').read_text())
    gt_current={p:sha(PROJECT/p) for p in gt_expected}
    assert gt_current==gt_expected,'Ground truth changed since Gemini scoring; comparison requires a common GT snapshot'
    current.update({'GT:'+p:s for p,s in gt_current.items()})
    return current


def save(p,x):
    p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(x,ensure_ascii=False,indent=2)+'\n')


def compare():
    names={'gemini':'gemini-4-argon','astra':'gpt-6-astra','opus':'claude-opus-5-5'}
    roots={'gemini':BENCH/'outputs/cholect50_rescore_20261209_v1',
           'astra':ROOT/'astra/benchmark','opus':ROOT/'opus/benchmark'}
    comparison={'generated_unix':time.time(),'protocol':json.loads((ROOT/'protocol.json').read_text()),'scores':{}}
    for model,root in roots.items():
        comparison['scores'][model]={}
        for split in ['test','val','val_test']:
            path=root/split/'eval_report.json'
            if not path.exists():continue
            r=json.loads(path.read_text())
            comparison['scores'][model][split]={k:r[k] for k in ['overall_score','temporal_score','action_score','hallucination_score']}
            comparison['scores'][model][split].update(temporal_metrics=r['temporal_metrics'],
                ivt_macro_f1=r['action_metrics']['macro_f1_ivt'],
                disentangled_f1=r['action_metrics']['disentangled_f1'],
                evaluated_videos=r['evaluated_videos'],source=str(path),source_sha256=sha(path))
    save(ROOT/'comparison.json',comparison)
    if all(len(x)==3 for x in comparison['scores'].values()):
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        fig,axes=plt.subplots(1,3,figsize=(15,4.8),sharey=True)
        colors=['#87939d','#087b7d','#e97a31']
        keys=['overall_score','temporal_score','action_score','hallucination_score']
        labels=['Overall','Phase','Action','Safety']
        for ax,split in zip(axes,['test','val','val_test']):
            for i,model in enumerate(names):
                vals=[comparison['scores'][model][split][k] for k in keys]
                xx=[j+(i-1)*.24 for j in range(4)]
                ax.bar(xx,vals,width=.23,label=names[model],color=colors[i])
                for x,y in zip(xx,vals):ax.text(x,y+1.1,f'{y:.1f}',ha='center',va='bottom',fontsize=8)
            ax.set_xticks(range(4),labels)
            ax.set_ylim(0,105)
            ax.set_title({'test':'Test (10 videos)','val':'Validation (5 videos)','val_test':'Combined (15 videos)'}[split])
            ax.spines[['top','right']].set_visible(False)
            ax.grid(axis='y',alpha=.15)
            ax.set_axisbelow(True)
        axes[0].set_ylabel('Benchmark score (0–100)')
        axes[1].legend(loc='upper center',bbox_to_anchor=(.5,-.13),ncol=3,frameon=False)
        fig.suptitle('CholecT50 — frozen HMS queries, complete 1 FPS timelines',fontsize=14)
        fig.text(.5,.01,'Gemini: MP4 (640 px). Astra / Opus: full 1 FPS image grids (512 px per frame), with different grid layouts.',ha='center',fontsize=9)
        fig.tight_layout(rect=(0,.08,1,.94))
        fig.savefig(ROOT/'comparison.png',dpi=180,bbox_inches='tight')
        plt.close(fig)


def main(model):
    out=ROOT/model
    before=hashes()
    manifest=json.loads((out/'inference_manifest.json').read_text())
    preds=json.loads((out/'all_predictions.json').read_text())
    assert hashlib.sha256(json.dumps(preds,sort_keys=True).encode()).hexdigest()==manifest['prediction_sha256']
    shutil.copy2(ROOT/'queries.json',out/'queries.json')
    dest=out/'benchmark'
    dest.mkdir(exist_ok=True)
    subprocess.run([sys.executable,str(ROOT/'adapt_predictions.py'),'--source',str(out),
        '--spec',str(BENCH/'schemas/cholect50_spec.json'),'--out',str(dest)],check=True)
    for split in ['test','val','val_test']:
        with (dest/(split+'.log')).open('w') as f:
            subprocess.run([sys.executable,str(BENCH/'tools/evaluate.py'),'--case','cholect50',
                '--pred',str(dest/'pred_case.json'),'--out-dir',str(dest/split),'--split',split,
                '--mode','cholect50','--action-mode','numeric','--hallucination-lambda','0.5'],
                cwd=PROJECT,stdout=f,stderr=subprocess.STDOUT,check=True)
    after=hashes()
    assert before==after
    save(dest/'verification.json',{'status':'passed','benchmark_sha256':after,
        'prediction_canonical_sha256':manifest['prediction_sha256'],'inference_frozen_unix':manifest['frozen_unix'],
        'evaluation_completed_unix':time.time(),'evaluation_api_calls':0,
        'numeric_action_mode':True,'no_inference_changes_after_scoring':True})
    compare()
    print(json.dumps({'event':'evaluation_complete','model':model,'path':str(dest)}),flush=True)


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--model',required=True,choices=['astra','opus'])
    main(ap.parse_args().model)
