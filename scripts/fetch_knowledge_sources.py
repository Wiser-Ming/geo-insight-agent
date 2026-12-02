"""Opt-in fetch of one public guide from the shipped source catalog; no paid calls."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit
from geo_insight.security.egress import PublicReader


def fetch(root, source_id):
    root=Path(root).resolve()
    catalog_path=root/'knowledge_base/catalog/sources.json'
    rows=json.loads(catalog_path.read_text(encoding='utf-8'))
    source=next((row for row in rows if row['source_id']==source_id),None)
    if not source or source.get('doc_type')!='official_guide' or source.get('visibility')!='public':
        raise ValueError('Only an explicitly selected public official guide may be downloaded by this helper.')
    url=source['url']; host=urlsplit(url).hostname
    if urlsplit(url).scheme!='https' or host not in {'developers.google.com','blogs.bing.com'}:
        raise ValueError('Source is outside the download allowlist; consult its terms and import manually.')
    snapshot=PublicReader().fetch(url,{host},55)
    output=root/'knowledge_base/data/downloads'/f'{source_id}.html'
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_bytes(snapshot.body)
    source['path']=output.relative_to(root).as_posix()
    source['sha256']=hashlib.sha256(snapshot.body).hexdigest()
    source['llm_extraction']=False
    catalog_path.write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    return {'source_id':source_id,'path':source['path'],'sha256':source['sha256'],'paid_calls':0}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',required=True)
    parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parents[1])
    args=parser.parse_args()
    print(json.dumps(fetch(args.root,args.source),ensure_ascii=False))
