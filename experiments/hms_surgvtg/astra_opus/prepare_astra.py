#!/usr/bin/env python3
from concurrent.futures import ThreadPoolExecutor,as_completed
import json
import workflow as w

durations={q['video']:q['duration_sec'] for q in w.rows()}
videos=[v for v in durations if len(json.loads((w.ROOT/'media'/v/'manifest.json').read_text())['sheets'])>50]
videos.sort(key=durations.get,reverse=True)
with ThreadPoolExecutor(max_workers=3) as pool:
    for f in as_completed([pool.submit(w.make_sheets,v,durations[v],80) for v in videos]):f.result()
w.save(w.ROOT/'astra_media_complete.json',{'videos':videos,'frames_unchanged':True,
    'tile_resolution_unchanged':[512,288],'frames_per_image':80,'columns':4,'rows':20,
    'max_image_count':max((durations[v]+79)//80 for v in videos),
    'inference_windows':False,'purpose':'Satisfy gateway 50-image limit by spatial packing only'})
