"""Download and independently verify the complete frozen cloud output inventory."""
from pathlib import Path,PurePosixPath
import argparse,hashlib,json,sys,time,zipfile
sys.path.insert(0,str(Path(__file__).resolve().parent/'baseline'))
from prefetch_bridge import RefreshSafeTransport
from guard_core import read,sha,atomic_json,release_certificate


def verify_bundle(path):
    with zipfile.ZipFile(path) as z:
        names=z.namelist()
        if len(names)!=len(set(names)) or z.testzip():raise ValueError('snapshot ZIP integrity failure')
        for name in names:
            p=PurePosixPath(name)
            if p.is_absolute() or '..' in p.parts or ':' in name or '\\' in name:raise ValueError('unsafe snapshot path')
        sums=json.loads(z.read('SNAPSHOT_SOURCE_SHA256SUMS.json'))
        if set(names)!=set(sums)|{'SNAPSHOT_SOURCE_SHA256SUMS.json'}:raise ValueError('snapshot member inventory differs')
        for name,h in sums.items():
            digest=hashlib.sha256()
            with z.open(name) as f:
                for b in iter(lambda:f.read(4*1024**2),b''):digest.update(b)
            if digest.hexdigest()!=h:raise ValueError('snapshot member hash differs')
    return sums


def verify_snapshot(snapshot,local_inventory):
    coverage={}
    for a in snapshot['artifacts']:
        local=local_inventory.get(a['id'])
        if not local or sha(local['path'])!=a['sha256']:raise ValueError('snapshot artifact missing or changed')
        if a['kind']=='snapshot_bundle':
            sums=verify_bundle(local['path'])
            if set(sums)&set(coverage):raise ValueError('duplicate snapshot source path')
            coverage.update(sums)
        elif a['kind']!='completed_local_archive':raise ValueError('unknown snapshot artifact')
    if coverage!=snapshot['source_inventory']:raise ValueError('snapshot omits or alters source files')
    return len(coverage)


def mirror(t,remote_snapshot,dest,results,runtime):
    snapshot=t.get_json(remote_snapshot)
    if snapshot is None:raise RuntimeError('frozen snapshot unavailable; refresh connection')
    if snapshot['runtime']!=runtime:raise ValueError('snapshot runtime differs')
    nonce=snapshot['nonce']
    if len(nonce)!=32 or any(c not in '0123456789abcdef' for c in nonce):raise ValueError('invalid snapshot nonce')
    folder=Path(dest)/nonce;folder.mkdir(parents=True,exist_ok=True);inventory={}
    for a in snapshot['artifacts']:
        if a['kind']=='snapshot_bundle':
            path=folder/(hashlib.sha256(a['id'].encode()).hexdigest()+'.zip')
            if not path.exists():
                temp=path.with_suffix('.download');t.download(a['remote_path'].lstrip('/'),temp)
                if sha(temp)!=a['sha256']:raise ValueError('downloaded snapshot hash differs')
                verify_bundle(temp);temp.replace(path)
        elif a['kind']=='completed_local_archive':
            if len(a['batch'])!=20 or any(c not in '0123456789abcdef' for c in a['batch']):raise ValueError('invalid batch identity')
            path=Path(results)/'batches'/a['batch']/'results.zip'
        else:raise ValueError('unknown snapshot artifact')
        inventory[a['id']]={'path':str(path.resolve())}
    count=verify_snapshot(snapshot,inventory)
    atomic_json(folder/'snapshot.json',snapshot);atomic_json(folder/'local_inventory.json',inventory)
    return {'nonce':nonce,'runtime':runtime,'source_files_verified':count,'artifacts':len(inventory),'folder':str(folder)}


def certify(t,remote_snapshot,folder,runtime):
    # The controller refreshes this SAME frozen nonce after transfers, never creates a new inventory.
    snapshot=t.get_json(remote_snapshot)
    if snapshot is None:raise RuntimeError('frozen snapshot unavailable')
    prior=read(Path(folder)/'snapshot.json')
    for k in set(snapshot)|set(prior):
        if k!='captured_unix' and snapshot.get(k)!=prior.get(k):raise ValueError('frozen inventory changed')
    inventory=read(Path(folder)/'local_inventory.json')
    verify_snapshot(snapshot,inventory)
    cert=release_certificate(snapshot,inventory,runtime,time.time())
    cert['issued_unix']=time.time()  # issued after the final actual-byte read
    atomic_json(Path(folder)/'snapshot.json',snapshot);atomic_json(Path(folder)/'release_certificate.json',cert)
    return cert


def main():
    ap=argparse.ArgumentParser();ap.add_argument('action',choices=['mirror','certify'])
    for n in ['connection','remote-snapshot','runtime','output','results']:ap.add_argument('--'+n,required=True)
    a=ap.parse_args();t=RefreshSafeTransport(a.connection)
    result=mirror(t,a.remote_snapshot,a.output,a.results,a.runtime) if a.action=='mirror' else certify(t,a.remote_snapshot,a.output,a.runtime)
    print(json.dumps(result))

if __name__=='__main__':main()
