"""Two real packets, mocked model responses and a socket deny guard."""
import socket
from contextlib import contextmanager
from unittest.mock import patch
from .util import RUN, BENCHMARK, PROVISIONAL, read, write, packed
from .packet import build_packet
from .pipeline import paper_pipeline
from .transport import MockTerra
from .fixtures import responder
from .score_dev30 import run_score

@contextmanager
def network_denied():
    attempts=[]
    def deny(*args,**kwargs):
        attempts.append('network attempt blocked')
        raise AssertionError('Network disabled during offline pipeline test')
    with patch.object(socket.socket,'connect',deny),patch.object(socket.socket,'connect_ex',deny),patch.object(socket,'create_connection',deny),patch.object(socket,'getaddrinfo',deny):
        yield attempts

def main():
    out=RUN/'offline_dry_run'; results=[]
    selected=read(BENCHMARK/'selection.json')['papers'][:2]
    with network_denied() as attempts:
        for paper in selected:
            packet,_=build_packet(paper,out/'packets'/paper['paper_id'])
            transport=MockTerra(responder(packet))
            result=paper_pipeline(packet,transport,out/'papers'/paper['paper_id'])
            result.pop('ledger')
            result['mock_calls']=len(transport.calls)
            results.append(result)
        score=run_score(out)
    evidence={'papers':results,'network_attempts':len(attempts),'provider_calls':0,'spend_usd':0,
              'scorer_report':str(out/'PILOT_REPORT.md'),'note':'Mock values and design are synthetic. No source accuracy measurement.',**PROVISIONAL}
    write(out/'OFFLINE_EVIDENCE.json',evidence)
    print(packed(evidence))

if __name__=='__main__':main()
