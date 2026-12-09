#!/usr/bin/env python3
"""Frozen, independent multi-segment temporal-grounding evaluator; no API calls."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import statistics
import time


def union(intervals, inclusive=False):
    output=[]
    for a,b in sorted((a,b+int(inclusive)) for a,b in intervals):
        if b<=a:
            continue
        if output and a<=output[-1][1]:
            output[-1][1]=max(b,output[-1][1])
        else:
            output.append([a,b])
    return output


def intersection_length(a,b):
    i=j=0
    total=0
    while i<len(a) and j<len(b):
        total+=max(0,min(a[i][1],b[j][1])-max(a[i][0],b[j][0]))
        if a[i][1]<b[j][1]:
            i+=1
        else:
            j+=1
    return total


def set_iou(pred,gt,inclusive=False):
    a,b=union(pred,inclusive),union(gt,inclusive)
    intersection=intersection_length(a,b)
    denominator=sum(e-s for s,e in a)+sum(e-s for s,e in b)-intersection
    return intersection/denominator if denominator else 1.0


def gt_best(pred,gt):
    values=[max((set_iou([p],[g]) for p in pred),default=0.) for g in gt]
    return {'iou':statistics.mean(values) if values else float(not pred),
        'r03':statistics.mean(x>=.3 for x in values) if values else float(not pred),
        'r05':statistics.mean(x>=.5 for x in values) if values else float(not pred)}


def aggregate(rows,variant='temporal_union'):
    if not rows:
        return {'queries':0,'mIoU':None,'R1@0.3':None,'R1@0.5':None}
    values=[r[variant] for r in rows]
    return {'queries':len(rows),'mIoU':100*statistics.mean(v['iou'] for v in values),
        'R1@0.3':100*statistics.mean(v['r03'] for v in values),
        'R1@0.5':100*statistics.mean(v['r05'] for v in values),
        'empty_predictions':sum(r['predicted_segments']==0 for r in rows)}


def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2)+'\n')


def plot(out,report):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import numpy as np
    levels=['phase','instrument','triplet','overall']
    metrics=['mIoU','R1@0.3','R1@0.5']
    matrix=np.array([[report['scores']['combined'][l][m] for m in metrics] for l in levels])
    fig=plt.figure(figsize=(13,8),layout='constrained')
    grid=fig.add_gridspec(2,2,width_ratios=[1,1.15],height_ratios=[1,.35])
    ax=fig.add_subplot(grid[0,0])
    ax.imshow(matrix,vmin=0,vmax=100,cmap='YlGnBu',aspect='auto')
    ax.set_xticks(range(3),metrics)
    ax.set_yticks(range(4),['Phase (100)','Instrument (220)','Triplet (488)','Overall (808)'])
    for i in range(4):
        for j in range(3):
            ax.text(j,i,f'{matrix[i,j]:.2f}',ha='center',va='center',fontsize=16,
                color='white' if matrix[i,j]>55 else '#142d3c',fontweight='bold')
    ax.set_title('Query-level temporal union scores (%)',pad=14,fontweight='bold')
    bx=fig.add_subplot(grid[0,1])
    videos=sorted(report['per_video'],key=lambda v:report['per_video'][v]['overall']['mIoU'])
    vals=[report['per_video'][v]['overall']['mIoU'] for v in videos]
    colors=['#e58b42' if report['per_video'][v]['split']=='val' else '#18868a' for v in videos]
    bx.barh(videos,vals,color=colors)
    for i,v in enumerate(vals): bx.text(v+.5,i,f'{v:.1f}',va='center',fontsize=9)
    bx.set_xlim(0,min(100,max(vals+[1])*1.2+3))
    bx.set_xlabel('mIoU (%)')
    bx.set_title('All 15 complete videos',pad=14,fontweight='bold')
    bx.spines[['top','right']].set_visible(False)
    cx=fig.add_subplot(grid[1,:]);cx.axis('off')
    summary=report['run_summary']
    cx.text(0,1,
        f"Gemini Argon | {report['query_count']} queries | 1 FPS, complete-video input | predicted parent scopes\n"
        f"Empty answers: {summary['empty_predictions']}; API attempts: {summary['api_attempts']}; "
        f"source duration: {report['source_duration_sec']/3600:.2f} hours\n\n"
        "Independent reproduction: multi-segment union IoU, query-macro aggregation.\n"
        "The official evaluator is unavailable; these scores are not certified metric parity with paper Table 1.\n"
        "Orange = validation videos; teal = test videos. Prompt fixed before inference; no held-out GT in model inputs.",
        va='top',fontsize=10,linespacing=1.5)
    fig.suptitle('HMS-SurgVTG: Gemini full-video evaluation',fontsize=19,fontweight='bold')
    fig.savefig(out/'eval_scores.png',dpi=160)
    fig.savefig(out/'eval_scores.pdf')
    plt.close(fig)


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--out',type=Path,default=Path(__file__).resolve().parent)
    args=ap.parse_args();out=args.out
    truth=[]
    for split in ['val','test']:
        for line in (out/'gt'/f'{split}.jsonl').read_text().splitlines():
            r=json.loads(line);r['split']=split;truth.append(r)
    assert len(truth)==808 and len({r['id'] for r in truth})==808
    prediction={}
    for video in sorted({r['video'] for r in truth}):
        p=out/'predictions'/video/'all.json'
        if not p.exists(): raise RuntimeError(f'Missing complete predictions for {video}; refusing to score API failure as empty')
        for row in json.loads(p.read_text())['predictions']:
            if row['id'] in prediction: raise ValueError('Duplicate prediction')
            prediction[row['id']]=row['segments']
    assert set(prediction)=={r['id'] for r in truth}
    details=[]
    for r in truth:
        pred=prediction[r['id']];gt=r['segments']
        item={'id':r['id'],'video':r['video'],'level':r['query_type'],'split':r['split'],
            'predicted_segments':len(pred),'gt_segments':len(gt)}
        for name,inclusive in [('temporal_union',False),('frame_union',True)]:
            score=set_iou(pred,gt,inclusive)
            item[name]={'iou':score,'r03':int(score>=.3),'r05':int(score>=.5)}
        item['gt_best_segment_diagnostic']=gt_best(pred,gt)
        details.append(item)
    levels=['phase','instrument','triplet','overall']
    variants=['temporal_union','frame_union','gt_best_segment_diagnostic']
    scores={}
    for scope in ['combined','val','test']:
        rows=[r for r in details if scope=='combined' or r['split']==scope]
        scores[scope]={level:aggregate([r for r in rows if level=='overall' or r['level']==level]) for level in levels}
    secondary={variant:{level:aggregate([r for r in details if level=='overall' or r['level']==level],variant)
        for level in levels} for variant in variants[1:]}
    per_video={}
    for video in sorted({r['video'] for r in truth}):
        rows=[r for r in details if r['video']==video]
        per_video[video]={level:aggregate([r for r in rows if level=='overall' or r['level']==level]) for level in levels}
        per_video[video]['split']=rows[0]['split']
    attempts=[json.loads(p.read_text()) for p in (out/'requests').glob('*/*.meta.json')]
    usage=Counter()
    for m in attempts:
        for key,value in (m.get('usage') or {}).items():
            if type(value) in (int,float): usage[key]+=value
    durations={r['video']:r['video_duration'] for r in truth}
    protocol=json.loads((out/'protocol.json').read_text())
    summary={'api_attempts':len(attempts),'successful_attempts':sum(x['status']=='complete' for x in attempts),
        'failed_attempts':sum(x['status']=='failed' for x in attempts),'reported_token_usage':dict(usage),
        'interrupted_attempts':sum(x['status']=='interrupted' for x in attempts),
        'empty_predictions':sum(not prediction[r['id']] for r in truth),
        'response_models':dict(Counter(x.get('response_model','unreported') for x in attempts)),
        'normalization_modified_queries':sum(len(x.get('normalized_query_ids',[])) for x in attempts),
        'api_wall_span_sec':max((x.get('started_unix',0)+x.get('elapsed_sec',0) for x in attempts),default=0)
            -min((x['started_unix'] for x in attempts),default=0)}
    summary['video_tokens_per_source_frame']=dict(Counter(
        str(round(x.get('usage',{}).get('video_tokens',0)/x['expected_video_frames'],6))
        for x in attempts if x['status']=='complete'))
    if (out/'run_status.json').exists():
        run_state=json.loads((out/'run_status.json').read_text())
        summary['annotation_wall_sec']=run_state.get('elapsed_sec')
        summary['final_video_workers']=run_state.get('workers')
    summary['transport_recoveries']=[json.loads(p.read_text()) for p in
        [out/'buffered_upload_enabled.json',out/'three_workers_enabled.json',
         out/'persistent_http_enabled.json'] if p.exists()]
    if (out/'video_size_recovery.json').exists():
        summary['video_size_recovery']=json.loads((out/'video_size_recovery.json').read_text())
    if (out/'transport_audit.json').exists():
        summary['excluded_transport_attempts']=json.loads((out/'transport_audit.json').read_text())
    assert all(x.get('usage',{}).get('video_tokens',0)>0 for x in attempts if x['status']=='complete'), 'Unverified media response'
    report={'status':'complete','completed_unix':time.time(),'query_count':len(details),'videos':len(durations),
        'source_duration_sec':sum(durations.values()),'protocol':protocol,
        'prediction_sha256':hashlib.sha256(json.dumps(prediction,sort_keys=True).encode()).hexdigest(),
        'scores':scores,'secondary_diagnostics':secondary,'per_video':per_video,'run_summary':summary}
    save(out/'eval_report.json',report);save(out/'per_query_scores.json',details)
    save(out/'all_predictions.json',prediction)
    try:
        plot(out,report)
    except ImportError as exc:
        save(out/'plot_pending.json',{'reason':str(exc),'scores_complete':True})
    print(json.dumps({'status':'complete','scores':scores['combined'],'run_summary':summary},ensure_ascii=False),flush=True)


if __name__=='__main__': main()
