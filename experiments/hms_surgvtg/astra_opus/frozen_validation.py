#!/usr/bin/env python3
"""Full-video inference only. This program never reads gt/ or source labels."""
import argparse
import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

import requests

PROJECT = Path(os.environ.get('SURGICAL_PROJECT_ROOT', Path(__file__).resolve().parents[3])).expanduser().resolve()
FRAMES = Path(os.environ.get('CHOLECT50_ROOT', PROJECT.parent / 'medical_dataset/CholecT50/CholecT50')) / 'videos'
FFMPEG = os.environ.get('FFMPEG', 'ffmpeg')
FFPROBE = os.environ.get('FFPROBE', 'ffprobe')
MODEL = 'gemini-4-argon'
UPLOAD_TIMEOUT_SEC = 45
UPLOAD_DEADLINE_SEC = 1800
RESPONSE_TIMEOUT_SEC = 900
LOCK = threading.Lock()
HTTP_CLIENT = threading.local()


def http_session():
    if not hasattr(HTTP_CLIENT, 'session'):
        HTTP_CLIENT.session = requests.Session()
    return HTTP_CLIENT.session


class UploadStream(io.BytesIO):
    """Send identical JSON in small HTTP write buffers, keeping one request/video."""
    def __init__(self, body):
        super().__init__(body)
        self.deadline = time.monotonic() + UPLOAD_DEADLINE_SEC

    def read(self, size=-1):
        if time.monotonic() > self.deadline:
            raise TimeoutError('Complete JSON upload exceeded the 1800-second deadline')
        return super().read(size)


def save(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + '\n')
    tmp.replace(path)


def event(out, name, **kw):
    record = dict(event=name, unix=time.time(), **kw)
    with LOCK:
        with (out / 'events.jsonl').open('a') as f:
            f.write(json.dumps(record, ensure_ascii=False) + '\n')
        print(json.dumps(record, ensure_ascii=False), flush=True)


def configuration():
    cfg = {}
    for line in ((PROJECT / '.env').read_text() if (PROJECT / '.env').is_file() else '').splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, value = line.split('=', 1)
            cfg[key.strip()] = value.strip().strip('"').strip("'")
    cfg.update(os.environ)
    key = cfg.get('XHUB_API_KEY')
    if not key:
        raise RuntimeError('Missing configured API credential')
    base = cfg.get('ANNOTATION_BASE_URL', 'https://api3.xhub.chat/v1').rstrip('/')
    if base.endswith('/chat/completions'):
        base = base[:-len('/chat/completions')]
    if not base.endswith('/v1'):
        base += '/v1'
    parsed = urlparse(base)
    if parsed.scheme != 'https' or parsed.hostname != 'api3.xhub.chat':
        raise RuntimeError('Unapproved API host')
    return 'https://' + parsed.netloc + '/v1beta/models/' + MODEL + ':generateContent', key


def probe(path):
    raw = subprocess.check_output([FFPROBE, '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height,nb_frames,r_frame_rate:format=duration,size',
        '-of', 'json', str(path)], timeout=30)
    return json.loads(raw)


def encode(out, video, n):
    target = out / 'videos' / (video + '.mp4')
    meta_path = target.with_suffix('.meta.json')
    if target.exists() and meta_path.exists():
        meta = json.loads(meta_path.read_text())
        if meta['frames'] == n and meta['bytes'] == target.stat().st_size:
            return target, meta
    source = FRAMES / video
    names = sorted(x.name for x in source.glob('*.png'))
    if names != [f'{i:06d}.png' for i in range(n)]:
        raise RuntimeError(f'{video}: source frames not complete 0..N-1')
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(video + '.partial.mp4')
    started = time.monotonic()
    event(out, 'encoding_start', video=video, frames=n)
    # All original 1-FPS frames retained; spatial resolution capped at 640 px.
    cmd = [FFMPEG, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y',
        '-framerate', '1', '-start_number', '0', '-i', str(source / '%06d.png'),
        '-frames:v', str(n), '-vf', "scale='min(640,iw)':-2", '-an',
        '-c:v', 'libx264', '-preset', 'medium', '-crf', '24', '-pix_fmt', 'yuv420p',
        '-threads', '2', '-movflags', '+faststart', str(tmp)]
    subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
    p = probe(tmp)
    stream = p['streams'][0]
    if int(stream['nb_frames']) != n or abs(float(p['format']['duration']) - n) > .01:
        raise RuntimeError(f'{video}: encoded timeline mismatch')
    tmp.replace(target)
    meta = {'video': video, 'frames': n, 'duration_sec': n, 'fps': 1,
        'width': stream['width'], 'height': stream['height'], 'crf': 24,
        'bytes': target.stat().st_size, 'sha256': hashlib.sha256(target.read_bytes()).hexdigest(),
        'input_kind': 'single complete MP4 from every original 1-FPS frame',
        'encoding_sec': round(time.monotonic() - started, 3)}
    save(meta_path, meta)
    event(out, 'encoding_complete', **meta)
    return target, meta


def merge(segments):
    result = []
    for start, end in sorted(segments):
        if result and start <= result[-1][1] + 1:
            result[-1][1] = max(end, result[-1][1])
        else:
            result.append([start, end])
    return result


def normalize(segments, n, parent):
    if not isinstance(segments, list):
        raise ValueError('segments is not an array')
    for pair in segments:
        if not isinstance(pair, list) or len(pair) != 2 or any(type(v) is not int for v in pair):
            raise ValueError('Each segment must contain exactly two integer seconds')
        if pair[0] > pair[1]:
            raise ValueError('Reversed segment')
    continuous = merge(segments)
    scope = [[0, n-1]] if parent is None else parent
    clipped = [[max(s,a),min(e,b)] for s,e in continuous for a,b in scope if max(s,a) <= min(e,b)]
    clipped = merge(clipped)
    return [[s,e] for s,e in clipped if e-s >= 3]


def parse_response(text):
    text = text.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*|\s*```$', '', text).strip()
    try:
        return json.loads(text), 'none'
    except json.JSONDecodeError:
        # Known gateway issue: literal CR/LF can appear inside otherwise complete JSON keys.
        return json.loads(text.replace('\r', '').replace('\n', '')), 'removed_literal_CR_LF'


def validate(doc, video, queries, n, level):
    if not isinstance(doc, dict) or set(doc) != {'video_id', 'predictions'} or doc['video_id'] != video:
        raise ValueError('Return exactly video_id and predictions for this video')
    if not isinstance(doc['predictions'], list):
        raise ValueError('predictions must be an array')
    expected = {q['id']: q for q in queries}
    result, changed = {}, []
    for item in doc['predictions']:
        if not isinstance(item, dict) or set(item) != {'id', 'segments'}:
            raise ValueError('Each prediction must have only id and segments')
        qid = item['id']
        if qid not in expected or qid in result:
            raise ValueError('Unexpected or duplicated query id')
        segs = normalize(item['segments'], n, expected[qid]['parent_predicted_segments'])
        result[qid] = segs
        if segs != item['segments']:
            changed.append(qid)
    if set(result) != set(expected):
        raise ValueError('Missing query IDs: ' + ','.join(sorted(set(expected)-set(result))))
    if level == 'phase':
        occupied = {}
        for qid, segs in result.items():
            for s,e in segs:
                for t in range(s,e+1):
                    if t in occupied and occupied[t] != qid:
                        raise ValueError(f'Phase intervals overlap at second {t}; closed intervals must not share an endpoint')
                    occupied[t] = qid
    return result, changed


def annotate_level(out, video, n, level, rows, parent_predictions, video_data, prompt, endpoint, key):
    dest = out / 'predictions' / video / (level + '.json')
    if dest.exists():
        return {x['id']:x['segments'] for x in json.loads(dest.read_text())['predictions']}
    queries = [{'id':r['id'], 'query':r['query'], 'parent_id':r['parent_id'],
        'parent_predicted_segments':None if level == 'phase' else parent_predictions[r['parent_id']]}
        for r in rows if r['level'] == level]
    active = [q for q in queries if q['parent_predicted_segments'] is None or q['parent_predicted_segments']]
    final = {q['id']:[] for q in queries if q not in active}
    request_dir = out / 'requests' / video
    request_dir.mkdir(parents=True, exist_ok=True)
    safe_input = dict(video_id=video,duration_sec=n,annotation_fps=1,level=level,queries=active)
    save(request_dir / (level + '.input.json'), safe_input)
    if not active:
        save(dest, {'video_id':video,'predictions':[{'id':q['id'],'segments':[]} for q in queries]})
        event(out,'level_complete',video=video,level=level,queries=len(queries),api_calls=0,empty_parent=len(final))
        return final
    correction = ''
    attempts = len(list(request_dir.glob(level + '.attempt*.meta.json')))
    for offset in range(3):
        attempt = attempts + offset + 1
        stem = request_dir / f'{level}.attempt{attempt}'
        text = ('Attached is ONE complete video, with every original 1-FPS frame and no temporal cuts. '
            f'Its duration is {n} seconds; integer frame timestamps run from 0 through {n-1}.\n'
            + json.dumps(safe_input, ensure_ascii=False) + correction)
        budget = min(32768, {'phase':8192,'instrument':16384,'triplet':24576}[level] + offset*4096)
        payload = {
            'systemInstruction': {'parts':[{'text':prompt}]},
            'contents':[{'role':'user','parts':[{'text':text},
                {'inlineData':{'mimeType':'video/mp4','data':video_data}}]}],
            'generationConfig':{'temperature':0,'maxOutputTokens':budget,'responseMimeType':'application/json'}}
        body = json.dumps(payload, ensure_ascii=False).encode()
        meta = dict(video=video,level=level,attempt=attempt,requested_model=MODEL,
            status='running',started_unix=time.time(),request_bytes=len(body),
            request_sha256=hashlib.sha256(body).hexdigest(),max_tokens=budget,
            transport='native_generateContent',expected_video_frames=n,
            upload_buffer_timeout_sec=UPLOAD_TIMEOUT_SEC,upload_deadline_sec=UPLOAD_DEADLINE_SEC,
            upload_mode='buffered JSON byte stream with fixed Content-Length',
            http_client='thread-local persistent requests.Session',
            response_timeout_sec=RESPONSE_TIMEOUT_SEC,
            active_queries=len(active),empty_parent_queries=len(final))
        save(str(stem)+'.meta.json', meta)
        event(out,'api_start',**meta)
        started = time.monotonic()
        try:
            with UploadStream(body) as upload:
                response = http_session().post(endpoint,data=upload,headers={'Authorization':'Bearer '+key,
                    'Content-Type':'application/json'},timeout=(UPLOAD_TIMEOUT_SEC,RESPONSE_TIMEOUT_SEC))
            raw = response.content
            # Save only server responses, never credentials or video base64.
            Path(str(stem)+'.response.txt').write_bytes(raw)
            meta['http_status'] = response.status_code
            response.raise_for_status()
            data = response.json()
            choices = data.get('candidates',[])
            if not choices:
                raise ValueError('Response contains no choices')
            choice = choices[0]
            content = '\n'.join(x.get('text','') for x in choice.get('content',{}).get('parts',[])
                if isinstance(x,dict) and not x.get('thought'))
            Path(str(stem)+'.output.txt').write_text(content)
            native_usage = data.get('usageMetadata',{})
            video_tokens = sum(x.get('tokenCount',0) for x in native_usage.get('promptTokensDetails',[])
                if x.get('modality') == 'VIDEO')
            usage = {'prompt_tokens':native_usage.get('promptTokenCount',0),
                'completion_tokens':native_usage.get('candidatesTokenCount',0),
                'total_tokens':native_usage.get('totalTokenCount',0),
                'video_tokens':video_tokens,'native_usage':native_usage}
            meta.update(response_model=data.get('modelVersion'),finish_reason=choice.get('finishReason'),
                usage=usage,output_chars=len(content))
            if video_tokens <= 0:
                raise RuntimeError('No VIDEO tokens in native usage; refusing unverified-media predictions')
            if choice.get('finishReason') == 'MAX_TOKENS':
                raise ValueError('Response was truncated; output complete JSON only')
            doc, repair = parse_response(content)
            predictions, changed = validate(doc,video,active,n,level)
            final.update(predictions)
            meta.update(status='complete',format_repair=repair,normalized_query_ids=changed,
                elapsed_sec=round(time.monotonic()-started,3))
            save(str(stem)+'.meta.json',meta)
            save(dest,{'video_id':video,'predictions':[{'id':q['id'],'segments':final[q['id']]} for q in queries]})
            event(out,'level_complete',video=video,level=level,attempt=attempt,queries=len(queries),
                segments=sum(map(len,final.values())),elapsed_sec=meta['elapsed_sec'],usage=meta.get('usage'))
            return final
        except Exception as exc:
            error = str(exc).replace(key,'[REDACTED]')[:1500]
            meta.update(status='failed',error=error,elapsed_sec=round(time.monotonic()-started,3))
            save(str(stem)+'.meta.json',meta)
            event(out,'api_failed',video=video,level=level,attempt=attempt,error=error,
                elapsed_sec=meta['elapsed_sec'])
            if isinstance(exc,ValueError):
                correction = '\nFORMAT CORRECTION FROM PREVIOUS ATTEMPT: '+error+'\nReturn the complete requested JSON; do not omit IDs.'
            if offset < 2:
                time.sleep(10*(offset+1))
        finally:
            del body,payload
    raise RuntimeError(f'{video}/{level} failed after three attempts')


def process_video(out, video, rows, prompt, endpoint, key):
    try:
        n = rows[0]['duration_sec']
        path, meta = encode(out,video,n)
        video_data = base64.b64encode(path.read_bytes()).decode('ascii')
        predictions = {}
        for level in ['phase','instrument','triplet']:
            predictions.update(annotate_level(out,video,n,level,rows,predictions,video_data,prompt,endpoint,key))
        save(out/'predictions'/video/'all.json',{'video_id':video,
            'predictions':[{'id':r['id'],'segments':predictions[r['id']]} for r in rows]})
        (out/'predictions'/video/'failure.json').unlink(missing_ok=True)
        event(out,'video_complete',video=video,queries=len(rows))
        return video, 'complete'
    except Exception as exc:
        error = str(exc).replace(key,'[REDACTED]')[:1500]
        save(out/'predictions'/video/'failure.json',{'video':video,'error':error})
        event(out,'video_failed',video=video,error=error)
        return video, 'failed'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out',type=Path,default=Path(__file__).resolve().parent)
    ap.add_argument('--workers',type=int,default=3)
    ap.add_argument('--videos',nargs='*')
    args = ap.parse_args()
    out=args.out
    rows=json.loads((out/'queries.json').read_text())
    allowed={'id','video','level','query','parent_id','duration_sec','split'}
    assert all(set(r)==allowed for r in rows), 'Unexpected fields; GT input prohibited'
    prompt=(out/'system_prompt.txt').read_text()
    endpoint,key=configuration()
    def remaining_work(video):
        n=next(r['duration_sec'] for r in rows if r['video']==video)
        unfinished=sum(not (out/'predictions'/video/(level+'.json')).exists()
            for level in ['phase','instrument','triplet'])
        return (n*unfinished,n,video)
    videos=sorted({r['video'] for r in rows},key=remaining_work,reverse=True)
    if args.videos:
        videos=[v for v in videos if v in args.videos]
    previous=json.loads((out/'run_status.json').read_text()) if (out/'run_status.json').exists() else {}
    manifest={'status':'running','started_unix':previous.get('started_unix',time.time()),
        'session_started_unix':time.time(),'videos':videos,'workers':args.workers,
        'model':MODEL,'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),
        'input':'complete video at original 1 FPS, no temporal segmentation',
        'scheduling':'longest estimated remaining workload first; completed levels are reused',
        'prediction_selection':'first schema-valid complete response, before any GT scoring',
        'normalization':'merge adjacent/overlapping, clip to predicted parent and timeline, drop <4 frames; no GT',
        'evaluation_started':False}
    save(out/'run_status.json',manifest)
    outcomes={}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures=[pool.submit(process_video,out,v,[r for r in rows if r['video']==v],prompt,endpoint,key) for v in videos]
        for future in as_completed(futures):
            v,state=future.result()
            outcomes[v]=state
            manifest['outcomes']=outcomes
            save(out/'run_status.json',manifest)
    manifest.update(status='annotation_complete' if all(s=='complete' for s in outcomes.values()) else 'annotation_incomplete',
        finished_unix=time.time(),elapsed_sec=round(time.time()-manifest['started_unix'],3))
    save(out/'run_status.json',manifest)
    event(out,'run_finished',status=manifest['status'],outcomes=outcomes)
    if manifest['status']=='annotation_complete' and not args.videos:
        manifest['evaluation_started']=True
        save(out/'run_status.json',manifest)
        subprocess.run([sys.executable,str(out/'evaluate.py'),'--out',str(out)],check=True)
        manifest['evaluation_completed_unix']=time.time()
        save(out/'run_status.json',manifest)


if __name__ == '__main__':
    main()
