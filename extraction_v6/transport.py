"""Only explicit PaidTerra construction can access the provider. No retry/fallback."""
import base64
import copy
import json
import time
from pathlib import Path
from .budget import HardStop, classify_error, maximum_cost, standard_cost
from .util import MODEL, digest, write
from .schema import validate, api_schema

def message(text, images=()):
    content = [{'type':'input_text','text':text}]
    for path in images:
        data = base64.b64encode(Path(path).read_bytes()).decode('ascii')
        content.append({'type':'input_image','image_url':'data:image/png;base64,'+data,'detail':'high'})
    return {'role':'user','content':content}

def continuation(history, response, prompt):
    return [*history, {'role':'assistant','content':[{'type':'output_text','text':json.dumps(response,ensure_ascii=False)}]},
            message(prompt)]

class PaidTerra:
    def __init__(self, key, budget, controller, paper_id, folder):
        from openai import OpenAI
        import httpx
        http = httpx.Client(event_hooks={'request':[controller.request_hook]},timeout=900,
                            transport=httpx.HTTPTransport(retries=0))
        self.client = OpenAI(api_key=key, base_url='https://api.openai.com/v1', max_retries=0, timeout=900,http_client=http)
        self.budget, self.controller, self.pid, self.folder = budget,controller,paper_id,folder
        self.calls = []
        self.token_count_requests = 0
        self.generation_requests = 0

    def call(self, phase, instructions, messages, schema, max_tokens=16384, effort='medium'):
        args = {'model':MODEL,'instructions':instructions,'input':messages,'reasoning':{'effort':effort},
                'max_output_tokens':max_tokens,'service_tier':'default','store':False,
                'text':{'format':{'type':'json_schema','name':'v6_response','strict':True,'schema':api_schema(schema)}}}
        key = f'{self.pid}/{phase}/{digest(args)[:24]}'
        started = time.monotonic()
        reservation = False
        output_saturated = False
        incomplete_reason = None
        try:
            self.controller.check()
            # Non-generating count is needed for a true maximum-cost reservation.
            with self.controller.dispatch():
                self.token_count_requests=getattr(self,'token_count_requests',0)+1
                counted = self.client.responses.input_tokens.count(**{k:v for k,v in args.items() if k in ('model','instructions','input','reasoning','text')})
            count = counted.input_tokens
            if count+max_tokens>272000: raise HardStop('Higher-price long context forbidden')
            maximum = maximum_cost(count,max_tokens)
            with self.controller.dispatch():
                self.controller.check()
                self.budget.reserve_many([{'key':key,'paper':self.pid,'phase':phase,'provider':'openai','reserved':maximum}])
                reservation = True
                write(self.folder/'requests'/(digest(key)+'.request.json'),{'phase':phase,'key':key,'model':MODEL,'effort':effort,
                    'transport':'Standard','input_tokens':count,'max_output_tokens':max_tokens,'maximum_usd':maximum,
                    'request_sha256':digest(args),'source_accuracy_verified':False,'scope_status':'provisional'})
                self.budget.authorize_dispatch(key)
                self.generation_requests=getattr(self,'generation_requests',0)+1
                response = self.client.responses.create(**args)
            raw = response.model_dump()
            usage = raw.get('usage')
            if not usage: raise HardStop('Provider receipt has no usage; reservation retained')
            cost = standard_cost(usage)
            self.budget.settle(key,cost,{'usage':usage,'response_id':raw.get('id'),'transport':'Standard'})
            write(self.folder/'requests'/(digest(key)+'.response.json'),raw)
            incomplete_reason=(raw.get('incomplete_details') or {}).get('reason')
            output_saturated=incomplete_reason=='max_output_tokens' or (raw.get('status')!='completed' and usage.get('output_tokens',0)>=max_tokens)
            if raw.get('status')!='completed': raise RuntimeError('Incomplete provider response; no automatic retry')
            data = json.loads(response.output_text)
            validate(data,schema)
            self.calls.append({'phase':phase,'seconds':time.monotonic()-started,'cost_usd':cost,'input_tokens':count,
                               'output_tokens':usage['output_tokens'],'rework':'rework' in phase or 'reconcile' in phase})
            return data
        except Exception as exc:
            kind = classify_error(exc)
            if reservation:
                self.budget.settle(key,None,{'error_type':type(exc).__name__,'status_code':getattr(exc,'status_code',None)})
            if kind=='hard_stop': self.controller.stop(type(exc).__name__+': hard-stop boundary')
            # Never persist exception text: providers can echo authorization material.
            write(self.folder/'requests'/(digest(key)+'.failure.json'),{'phase':phase,'error_type':type(exc).__name__,
                'status_code':getattr(exc,'status_code',None),'classification':kind,'seconds':time.monotonic()-started,
                'output_saturated':output_saturated,'incomplete_reason':incomplete_reason})
            self.calls.append({'phase':phase,'seconds':time.monotonic()-started,'cost_usd':0,
                'error_type':type(exc).__name__,'rework':'rework' in phase or 'reconcile' in phase,
                'cost_authority':'ledger; unknown reservation retained','output_saturated':output_saturated})
            raise
    def close(self):
        self.client.close()

class MockTerra:
    def __init__(self, responder):
        self.responder = responder
        self.calls = []
        self.messages = []
    def call(self,phase,instructions,messages,schema,max_tokens=16384,effort='medium'):
        start = time.monotonic()
        self.messages.append({'phase':phase,'messages':copy.deepcopy(messages)})
        data = self.responder(phase,messages)
        # Existing synthetic fixtures use expanded grids for assertion clarity.
        # Adapt only the mock response to the actual compact wire contract.
        from .schema import COMPACT_INV
        if schema is COMPACT_INV and any('grid' in s for s in data.get('source_registry',[])):
            from .compact import compact_inventory
            data=compact_inventory(data)
        validate(data,schema)
        self.calls.append({'phase':phase,'seconds':time.monotonic()-start,'cost_usd':0,'mock':True,
                           'rework':'rework' in phase or 'reconcile' in phase})
        return data
    def close(self): pass
