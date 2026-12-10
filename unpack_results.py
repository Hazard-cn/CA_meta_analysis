"""Verify cloud archive and every declared file before local read-only review."""
from pathlib import Path
import argparse,base64,hashlib,json,zipfile
ROOT=Path(__file__).resolve().parents[3];OUT=ROOT/'reports/ocr_v160_new10_20261112'
def main():
    p=argparse.ArgumentParser();p.add_argument('--stem',default='results');p.add_argument('--sha256',required=True);p.add_argument('--bytes',type=int,required=True);a=p.parse_args()
    assert a.stem.replace('_','').isalnum()
    transfer=OUT/'transfer';parts=sorted(transfer.glob(a.stem+'_*.b64'))
    data=b''.join(base64.b64decode(s.read_text().strip()) for s in parts)
    assert len(data)==a.bytes and hashlib.sha256(data).hexdigest()==a.sha256,'download integrity failure'
    archive=OUT/(a.stem+'.zip');assert not archive.exists();archive.write_bytes(data)
    dest=OUT/a.stem;dest.mkdir(exist_ok=False)
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        for n in z.namelist():assert (dest/n).resolve().is_relative_to(dest.resolve())
        if 'OUTPUT_SHA256SUMS.json' in z.namelist():
            sums=json.loads(z.read('OUTPUT_SHA256SUMS.json'))
            assert all(hashlib.sha256(z.read(n)).hexdigest()==h for n,h in sums.items())
        z.extractall(dest)
    (OUT/(a.stem+'_download_verified.json')).write_text(json.dumps({'sha256':a.sha256,'bytes':a.bytes,'archive_verified':True,'files':len(z.namelist())},indent=2))
    print(json.dumps({'verified':True,'destination':str(dest),'files':len(z.namelist())}))
if __name__=='__main__':main()
