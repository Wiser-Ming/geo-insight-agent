"""Verify shipped bytes and local Markdown links; this does not replace secret scanning."""
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote,urlsplit


def verify(root):
    root=Path(root).resolve()
    manifest=json.loads((root/'RELEASE_MANIFEST.json').read_text(encoding='utf-8'))
    errors=[]
    for row in manifest['files']:
        path=(root/row['path']).resolve()
        if root not in path.parents or not path.is_file() or path.is_symlink():
            errors.append({'path':row['path'],'error':'missing_or_unsafe'});continue
        if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:
            errors.append({'path':row['path'],'error':'hash_mismatch'})
        if path.suffix=='.md':
            text=path.read_text(encoding='utf-8')
            for match in re.finditer(r'!?\[[^\]]*\]\(([^)\s]+)\)',text):
                target=match[1].strip('<>')
                if urlsplit(target).scheme or target.startswith('#'):continue
                local=(path.parent/unquote(target.split('#',1)[0])).resolve()
                if root not in local.parents and local!=root or not local.exists():
                    errors.append({'path':row['path'],'error':'broken_local_link','target':target})
    return {'manifest_files':manifest['file_count'],'errors':errors}


if __name__=='__main__':
    result=verify(Path(__file__).resolve().parents[1])
    print(json.dumps(result,ensure_ascii=False,indent=2))
    raise SystemExit(bool(result['errors']))
