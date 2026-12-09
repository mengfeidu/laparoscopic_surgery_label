#!/usr/bin/env python3
"""Matched, whole-timeline image inference. No GT is read by this program."""
from __future__ import annotations

import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import random
import re
import secrets
import subprocess
import sys
import threading
import time

import requests
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
PROJECT = Path(os.environ.get('SURGICAL_PROJECT_ROOT', Path(__file__).resolve().parents[3])).expanduser().resolve()
FRAMES = Path(os.environ.get('CHOLECT50_ROOT', PROJECT.parent / 'medical_dataset/CholecT50/CholecT50')) / 'videos'
OLD = Path(os.environ.get('GEMINI_RUN', PROJECT / 'benchmark/outputs/hms_surgvtg_argon_eval_20261208_v1'))
MODEL_IDS = {'astra': 'gpt-6-astra', 'opus': 'claude-opus-5-5'}
LOCK = threading.Lock()
spec = importlib.util.spec_from_file_location('frozen_validation', ROOT/'frozen_validation.py')
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)
save = validation.save


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def event(out, name, **fields):
    out.mkdir(parents=True, exist_ok=True)
    data = {'event': name, 'unix': time.time(), **fields}
    with LOCK:
        with (out/'events.jsonl').open('a') as f:
            f.write(json.dumps(data, ensure_ascii=False)+'\n')
        print(json.dumps(data, ensure_ascii=False), flush=True)


def key():
    cfg = {}
    for line in ((PROJECT / '.env').read_text() if (PROJECT / '.env').is_file() else '').splitlines():
        if line.strip() and not line.lstrip().startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            cfg[k.strip()] = v.strip().strip('"').strip("'")
    cfg.update(os.environ)
    return cfg['XHUB_API_KEY']


def font(size=20):
    for p in ['/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
              '/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf']:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default(size=size)


def rows():
    result = json.loads((ROOT/'queries.json').read_text())
    assert all(set(r) == {'id','video','level','query','parent_id','duration_sec','split'} for r in result)
    return result


def make_sheets(video, n, per_sheet=16):
    assert per_sheet in (16,80)
    grid_rows=per_sheet//4
    dest = ROOT/('media' if per_sheet==16 else 'media_astra')/video
    manifest_path = dest/'manifest.json'
    if manifest_path.exists():
        m = json.loads(manifest_path.read_text())
        assert m['frames'] == n and sum(x['frame_count'] for x in m['sheets']) == n
        assert all(sha(dest/s['file']) == s['sha256'] for s in m['sheets'])
        return m
    dest.mkdir(parents=True, exist_ok=True)
    src = FRAMES/video
    names = sorted(p.name for p in src.glob('*.png'))
    assert names == [f'{i:06d}.png' for i in range(n)], f'Incomplete original timeline: {video}'
    started = time.time()
    event(ROOT, 'media_start', video=video, frames=n)
    sheets, frame_hashes = [], []
    for start in range(0,n,per_sheet):
        im = Image.new('RGB', (2048,312*grid_rows), '#131b22')
        draw = ImageDraw.Draw(im)
        count = min(per_sheet,n-start)
        for j in range(per_sheet):
            x, y = (j%4)*512, (j//4)*312
            if j >= count:
                draw.text((x+8,y+4), 'PAD / NO FRAME', font=font(), fill='#999999')
                continue
            t = start+j
            data = (src/f'{t:06d}.png').read_bytes()
            frame_hashes.append({'t':t,'sha256':hashlib.sha256(data).hexdigest()})
            with Image.open(io.BytesIO(data)) as frame:
                frame = frame.convert('RGB')
                frame.thumbnail((512,288),Image.Resampling.LANCZOS)
                im.paste(frame,(x+(512-frame.width)//2,y+24+(288-frame.height)//2))
            draw.text((x+8,y+1), f't={t:04d}s', font=font(), fill='white')
        path = dest/f'{start//per_sheet:04d}.jpg'
        im.save(path,quality=80,subsampling=2,optimize=True)
        sheets.append({'file':path.name,'first_second':start,'last_second':start+count-1,
                       'frame_count':count,'sha256':sha(path),'bytes':path.stat().st_size})
    m = {'video':video,'frames':n,'fps':1,'duration_sec':n,'sheets':sheets,
         'sheet_width':2048,'sheet_height':312*grid_rows,'tile_width':512,'tile_height':288,
         'grid_rows':grid_rows,'grid_columns':4,'frames_per_sheet':per_sheet,
         'label_height':24,'layout':f'{grid_rows} rows x 4 columns; {per_sheet} consecutive original seconds per image',
         'jpeg_quality':80,'subsampling':2,'source':str(src),
         'total_jpeg_bytes':sum(s['bytes'] for s in sheets),
         'all_original_frames_present_exactly_once':True,'temporal_subsampling':False,
         'temporal_inference_windows':False,'encoding_sec':round(time.time()-started,2)}
    save(dest/'source_frame_sha256.json',frame_hashes)
    save(manifest_path,m)
    event(ROOT,'media_complete',video=video,frames=n,sheets=len(sheets),jpeg_bytes=m['total_jpeg_bytes'])
    return m


def prepare(workers):
    durations = {q['video']:q['duration_sec'] for q in rows()}
    # Short and longest videos finish early to validate both ends of context range.
    order = ['VID78','VID42']+[v for v in sorted(durations,key=durations.get) if v not in ['VID78','VID42']]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(make_sheets,v,durations[v]):v for v in order}
        for f in as_completed(futures):
            f.result()
    save(ROOT/'media_complete.json',{'videos':durations,'frames':sum(durations.values()),
                                    'completed_unix':time.time()})


def load_media(video,model=None):
    folder = ROOT/'media'/video
    if model=='astra' and len(json.loads((folder/'manifest.json').read_text())['sheets'])>50:
        folder=ROOT/'media_astra'/video
    m = json.loads((folder/'manifest.json').read_text())
    images = []
    for s in m['sheets']:
        raw = (folder/s['file']).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == s['sha256']
        images.append(base64.b64encode(raw).decode())
    m['manifest_path']=str(folder/'manifest.json')
    if model=='astra':assert len(images)<=50,'Astra gateway image count limit'
    return m,images


def payload(model, system, images, text, budget, cache=False):
    if model == 'astra':
        content = [{'type':'input_image','image_url':'data:image/jpeg;base64,'+x,'detail':'original'} for x in images]
        content.append({'type':'input_text','text':text})
        return 'https://api3.xhub.chat/v1/responses', {
            'model':MODEL_IDS[model],'instructions':system,'input':[{'role':'user','content':content}],
            'reasoning':{'effort':'high'},'max_output_tokens':budget,'stream':True}
    content = [{'type':'image','source':{'type':'base64','media_type':'image/jpeg','data':x}} for x in images]
    if cache and content:
        content[-1]['cache_control'] = {'type':'ephemeral','ttl':'1h'}
    content.append({'type':'text','text':text})
    return 'https://api3.xhub.chat/v1/messages', {
        'model':MODEL_IDS[model],'system':system,'messages':[{'role':'user','content':content}],
        'max_tokens':budget,'thinking':{'type':'adaptive'},'output_config':{'effort':'high'},
        'stream':True}


class ApiFailure(RuntimeError):
    def __init__(self,msg,meta):
        super().__init__(msg)
        self.meta = meta


def call(model, system, images, text, budget, stem, cache=False):
    endpoint, body_obj = payload(model,system,images,text,budget,cache)
    body = json.dumps(body_obj,ensure_ascii=False,separators=(',',':')).encode()
    assert len(body) < 128*1024*1024, 'Complete request exceeds gateway 128 MiB; no truncation allowed'
    credential = key()
    headers = {'Authorization':'Bearer '+credential,'Content-Type':'application/json',
               'anthropic-version':'2023-06-01','Content-Length':str(len(body))}
    if model == 'opus':
        headers['x-api-key'] = credential
    meta = {'status':'running','worker_pid':os.getpid(),'requested_model':MODEL_IDS[model],'started_unix':time.time(),
            'endpoint':endpoint,'request_bytes':len(body),'request_sha256':hashlib.sha256(body).hexdigest(),
            'image_count':len(images),'max_output_tokens':budget,'reasoning_effort':'high',
            'upload_mode':'buffered fixed-length byte stream, 1800-second total upload deadline',
            'cache_requested_1h':cache,'transport':'native_anthropic_sse' if model=='opus' else 'openai_responses_sse'}
    save(str(stem)+'.meta.json',meta)
    started = time.monotonic()
    output, usage, finish, response_model, response_id = [], {}, None, None, None
    try:
        with validation.UploadStream(body) as upload, requests.post(endpoint,data=upload,headers=headers,stream=True,timeout=(90,1200)) as response:
            response.encoding = 'utf-8'
            meta['http_status'] = response.status_code
            meta['request_ids'] = {k:v for k,v in response.headers.items() if 'request-id' in k.lower() or 'request_id' in k.lower()}
            save(str(stem)+'.meta.json',meta)
            if not response.ok:
                error = response.text.replace(credential,'[REDACTED]')[:6000]
                Path(str(stem)+'.error.txt').write_text(error)
                raise RuntimeError(f'HTTP {response.status_code}: {error}')
            with Path(str(stem)+'.response.sse').open('w') as raw:
                for line in response.iter_lines(chunk_size=65536,decode_unicode=True):
                    if time.monotonic()-started > 3600:
                        raise TimeoutError('Overall 3600-second response deadline')
                    if not line:
                        continue
                    if isinstance(line,bytes):
                        line=line.decode('utf-8')
                    raw.write(line+'\n')
                    raw.flush()
                    if not line.startswith('data:'):
                        continue
                    data = line[5:].strip()
                    if data == '[DONE]':
                        break
                    obj = json.loads(data)
                    if obj.get('error'):
                        raise RuntimeError(str(obj['error']))
                    if model=='astra':
                        typ = obj.get('type')
                        response_obj = obj.get('response',{})
                        response_model = response_obj.get('model',response_model)
                        response_id = response_obj.get('id',response_id)
                        if response_obj.get('usage'):
                            usage.update(response_obj['usage'])
                        if typ=='response.output_text.delta':
                            output.append(obj['delta'])
                        elif typ=='response.completed':
                            finish='completed'
                            break
                        elif typ in ('response.failed','response.incomplete'):
                            raise ValueError('Responses API did not complete: '+str(response_obj.get('error') or response_obj.get('incomplete_details')))
                    else:
                        typ = obj.get('type')
                        if typ=='message_start':
                            message=obj['message']
                            response_model=message.get('model')
                            response_id=message.get('id')
                            usage.update(message.get('usage',{}))
                        elif typ=='content_block_delta' and obj.get('delta',{}).get('type')=='text_delta':
                            output.append(obj['delta']['text'])
                        elif typ=='message_delta':
                            usage.update(obj.get('usage',{}))
                            finish=obj.get('delta',{}).get('stop_reason') or finish
                        elif typ=='message_stop':
                            break
        result=''.join(output)
        Path(str(stem)+'.output.txt').write_text(result)
        meta.update(status='received',response_model=response_model,response_id=response_id,
                    finish_reason=finish,usage=usage,output_chars=len(result),elapsed_sec=round(time.monotonic()-started,3))
        save(str(stem)+'.meta.json',meta)
        if not result:
            raise ValueError('No visible text in response')
        if finish in ('length','max_tokens'):
            raise ValueError('Response truncated; complete JSON required')
        if not finish:
            raise ValueError('SSE ended without a completion stop reason')
        return result,meta
    except Exception as exc:
        meta.update(status='failed',error=str(exc).replace(credential,'[REDACTED]')[:2000],
                    response_model=response_model,response_id=response_id,finish_reason=finish,
                    usage=usage,output_chars=sum(map(len,output)),elapsed_sec=round(time.monotonic()-started,3))
        Path(str(stem)+'.output.txt').write_text(''.join(output))
        save(str(stem)+'.meta.json',meta)
        raise ApiFailure(meta['error'],meta) from exc


def vision_probe(model):
    out=ROOT/'probes'/model
    out.mkdir(parents=True,exist_ok=True)
    result_path=out/'result.json'
    if result_path.exists() and json.loads(result_path.read_text()).get('passed'):
        return
    # Random visual-only nonce, absent from the accompanying prompt.
    codes=[''.join(secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ23456789') for _ in range(6)) for _ in range(4)]
    im=Image.new('RGB',(1000,400),'white')
    draw=ImageDraw.Draw(im)
    for i,code in enumerate(codes):
        draw.text((30+(i%2)*500,40+(i//2)*200),code,font=font(52),fill='black')
    im.save(out/'image.jpg',quality=95)
    save(out/'expected.json',{'codes':codes})
    data=base64.b64encode((out/'image.jpg').read_bytes()).decode()
    prompt='Read the four six-character codes visible in the attached image, in row-major order. Return only JSON {"codes":["...","...","...","..."]}.'
    for attempt in range(1,4):
        stem=out/f'attempt{attempt}'
        try:
            content,meta=call(model,'You accurately read images and return valid JSON.',[data],prompt,4096,stem)
            doc,_=validation.parse_response(content)
            passed=doc.get('codes')==codes
            save(result_path,{'passed':passed,'response':doc,'response_model':meta['response_model'],
                              'image_sha256':sha(out/'image.jpg'),'completed_unix':time.time()})
            if not passed:
                raise RuntimeError('Image nonce probe failed')
            event(ROOT,'vision_probe_passed',model=model,response_model=meta['response_model'])
            return
        except Exception as exc:
            event(ROOT,'vision_probe_failed',model=model,attempt=attempt,error=str(exc)[:1000])
            if attempt==3:
                raise
            time.sleep(5)


def level(model, video, n, which, queries, parents, media, images):
    out=ROOT/model
    dest=out/'predictions'/video/(which+'.json')
    if dest.exists():
        return {x['id']:x['segments'] for x in json.loads(dest.read_text())['predictions']}
    active_rows=[{'id':q['id'],'query':q['query'],'parent_id':q['parent_id'],
                  'parent_predicted_segments':None if which=='phase' else parents[q['parent_id']]}
                 for q in queries if q['level']==which]
    active=[q for q in active_rows if q['parent_predicted_segments'] is None or q['parent_predicted_segments']]
    result={q['id']:[] for q in active_rows if q not in active}
    reqdir=out/'requests'/video
    reqdir.mkdir(parents=True,exist_ok=True)
    safe={'video_id':video,'duration_sec':n,'annotation_fps':1,'level':which,'queries':active}
    save(reqdir/(which+'.input.json'),safe)
    system=(ROOT/'system_prompt.txt').read_text()
    wrapper=(f'Attached is ONE COMPLETE surgical video represented by {len(images)} ordered contact-sheet images. '
             f'ALL {n} original 1-FPS frames are included exactly once, from t=0 to t={n-1}; no temporal cuts or subsampling. '
             f'Each image has {media.get("grid_rows",4)} rows and {media.get("grid_columns",4)} columns: read left to right then top to bottom. Each tile shows its original integer-second '
             'timestamp in the top label. Images are consecutive in time; the last image may have PAD cells which are not frames. '
             'The grid is only a media encoding: infer using the entire video timeline together. '
             'Output interval timestamps in original seconds, never sheet indices. Apply the unchanged system annotation rules.\n')
    save(reqdir/(which+'.media.json'),{'manifest_sha256':sha(media['manifest_path']),
                                      'manifest_path':media['manifest_path'],
                                      'frames':n,'images':len(images),'wrapper':wrapper})
    correction=''
    previous=len(list(reqdir.glob(which+'.attempt*.meta.json')))
    for offset in range(3) if active else []:
        attempt=previous+offset+1
        stem=reqdir/f'{which}.attempt{attempt}'
        budget=min(96000,{'phase':16384,'instrument':32768,'triplet':65536}[which]+offset*8192)
        event(out,'api_start',video=video,level=which,attempt=attempt,images=len(images),frames=n)
        try:
            content,meta=call(model,system,images,wrapper+json.dumps(safe,ensure_ascii=False)+correction,
                              budget,stem,cache=(model=='opus'))
            doc,repair=validation.parse_response(content)
            preds,changed=validation.validate(doc,video,active,n,which)
            result.update(preds)
            meta.update(status='complete',video=video,level=which,format_repair=repair,
                        normalized_query_ids=changed,expected_frames=n,active_queries=len(active))
            save(str(stem)+'.meta.json',meta)
            break
        except Exception as exc:
            p=Path(str(stem)+'.meta.json')
            meta=json.loads(p.read_text()) if p.exists() else {}
            meta.update(status='failed',video=video,level=which,error=str(exc)[:2000])
            save(p,meta)
            event(out,'api_failed',video=video,level=which,attempt=attempt,error=str(exc)[:1000])
            if isinstance(exc,ValueError):
                correction='\nFORMAT CORRECTION: '+str(exc)+'\nReturn the complete JSON, including every requested ID.'
            if offset==2:
                raise
            time.sleep(10*(offset+1))
    assert len(result)==len(active_rows)
    save(dest,{'video_id':video,'predictions':[{'id':q['id'],'segments':result[q['id']]} for q in active_rows]})
    event(out,'level_complete',video=video,level=which,queries=len(active_rows),segments=sum(map(len,result.values())))
    return result


def process(model,video,which_levels):
    out=ROOT/model
    qr=[q for q in rows() if q['video']==video]
    n=qr[0]['duration_sec']
    parents={}
    try:
        m,images=load_media(video,model)
        for which in ['phase','instrument','triplet']:
            if which not in which_levels:
                break
            parents.update(level(model,video,n,which,qr,parents,m,images))
        if len(parents)==len(qr):
            save(out/'predictions'/video/'all.json',{'video_id':video,
                 'predictions':[{'id':q['id'],'segments':parents[q['id']]} for q in qr]})
            (out/'predictions'/video/'failure.json').unlink(missing_ok=True)
            event(out,'video_complete',video=video,queries=len(qr))
        return video,'complete'
    except Exception as exc:
        save(out/'predictions'/video/'failure.json',{'error':str(exc)[:2000],'unix':time.time()})
        event(out,'video_failed',video=video,error=str(exc)[:1000])
        return video,'failed'


def run(model,workers,videos=None,levels=None):
    out=ROOT/model
    out.mkdir(exist_ok=True)
    assert json.loads((ROOT/'probes'/model/'result.json').read_text())['passed']
    all_rows=rows()
    durations={q['video']:q['duration_sec'] for q in all_rows}
    levels=levels or ['phase','instrument','triplet']
    videos=videos or sorted(durations,key=lambda v:(durations[v]*sum(not (out/'predictions'/v/(x+'.json')).exists() for x in levels)),reverse=True)
    previous=json.loads((out/'run_status.json').read_text()) if (out/'run_status.json').exists() else {}
    status={'model':MODEL_IDS[model],'status':'running','workers':workers,'videos':videos,
            'started_unix':previous.get('started_unix',time.time()),'session_started_unix':time.time(),
            'levels':levels,'outcomes':{}}
    save(out/'run_status.json',status)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for f in as_completed([pool.submit(process,model,v,levels) for v in videos]):
            v,state=f.result()
            status['outcomes'][v]=state
            save(out/'run_status.json',status)
    status.update(status='annotation_complete' if all(v=='complete' for v in status['outcomes'].values()) else 'incomplete',
                  finished_unix=time.time())
    save(out/'run_status.json',status)
    if len(videos)==15 and levels==['phase','instrument','triplet'] and status['status']=='annotation_complete':
        predictions={}
        for v in videos:
            for q in json.loads((out/'predictions'/v/'all.json').read_text())['predictions']:
                predictions[q['id']]=q['segments']
        assert set(predictions)=={q['id'] for q in all_rows}
        save(out/'all_predictions.json',predictions)
        save(out/'inference_manifest.json',{'model':MODEL_IDS[model],
            'prediction_sha256':hashlib.sha256(json.dumps(predictions,sort_keys=True).encode()).hexdigest(),
            'prompt_sha256':sha(ROOT/'system_prompt.txt'),'queries_sha256':sha(ROOT/'queries.json'),
            'frozen_unix':time.time(),'queries':len(predictions),'video_count':15,
            'selection':'first complete schema-valid response before any evaluation',
            'inference_read_gt':False})
        subprocess.run([sys.executable,str(ROOT/'evaluate_new.py'),'--model',model],check=True)
    if status['status']=='incomplete':
        raise RuntimeError('Some annotations failed; retained valid results, no incomplete benchmark emitted')


def protocol():
    assert sha(ROOT/'system_prompt.txt')==sha(OLD/'system_prompt.txt')
    assert sha(ROOT/'queries.json')==sha(OLD/'queries.json')
    qr=rows()
    durations={q['video']:q['duration_sec'] for q in qr}
    save(ROOT/'protocol.json',{'version':1,'created_unix':time.time(),'models':MODEL_IDS,
        'original_gemini_run':str(OLD),'videos':durations,'total_seconds':sum(durations.values()),
        'query_count':len(qr),'system_prompt_sha256':sha(ROOT/'system_prompt.txt'),
        'queries_sha256':sha(ROOT/'queries.json'),'validation_sha256':sha(ROOT/'frozen_validation.py'),
        'whole_timeline_in_every_request':True,'original_fps':1,'temporal_subsampling':False,
        'temporal_inference_windows':False,'grid':{'rows':4,'columns':4,'frame_pixels':[512,288],'label_pixels':24,
        'sheet_pixels':[2048,1248],'jpeg_quality':80},
        'astra_large_video_grid':{'rows':20,'columns':4,'frames_per_image':80,'frame_pixels':[512,288],
                                 'used_when_default_sheet_count_exceeds':50},
        'media_difference':'Gemini received one MP4, max640-pixel width. Opus uses 4x4 grids; Astra uses 20x4 grids when 4x4 would exceed 50 images. Every original frame is retained at max512-pixel width. Not an input-equivalent model-only comparison.',
        'query_protocol':'Frozen video-specific HMS phase/instrument/triplet query names; no GT intervals or GT parents. Not pure-video exhaustive annotation.',
        'layers':['phase','instrument','triplet'],'parent_source':'same model own previous layer prediction',
        'reasoning_effort':'high','selection':'first complete schema-valid response; no GT-dependent selection',
        'max_output_tokens':{'phase':16384,'instrument':32768,'triplet':65536},
        'retry_rule':'at most three attempts per invocation; format corrections only, never evaluation-driven',
        'normalization':'original frozen merge, own-parent/timeline clip, >=4 closed frames',
        'benchmark_timestamp_rule':'Same as previous Gemini rescore: preserve endpoint numbers exactly; scorer interprets [s,e).',
        'evaluation':'current tools/evaluate.py, numeric, lambda0.5, test/val/val_test, same source hashes as Gemini rescore'})


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('command',choices=['prepare','probe','run','protocol'])
    parser.add_argument('--model',choices=list(MODEL_IDS))
    parser.add_argument('--workers',type=int,default=3)
    parser.add_argument('--videos',nargs='+')
    parser.add_argument('--levels',nargs='+')
    args=parser.parse_args()
    if args.command=='prepare': prepare(args.workers)
    elif args.command=='probe': vision_probe(args.model)
    elif args.command=='protocol': protocol()
    elif args.command=='run': run(args.model,args.workers,args.videos,args.levels)
