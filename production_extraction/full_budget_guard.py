"""Dormant full-pool USD guard. Construction fails while full batch is frozen."""
from common import Budget,BudgetStop,OPENAI_PRICES,FX_BUDGET
import threading

class FullBatchBudget(Budget):
    def __init__(self,path,policy):
        if not policy.get('full_batch_authorized',False):raise BudgetStop('Full batch remains frozen')
        if policy.get('hard_cap_usd')!=100 or policy.get('soft_stop_usd')!=90:raise ValueError('Expected approved USD 90 soft / USD 100 hard limits')
        self.soft_usd=90
        self._route_lock=threading.Lock()
        super().__init__(path,cap=100*FX_BUDGET,usd_cap=100)

    def reserve(self,key,amount,provider,phase,paper,is_recovery=False):
        if provider!='openai':raise ValueError('This ledger is exclusively for full-pool OpenAI spend')
        # The local lock protects the selected cap for shared instances; SQLite's
        # transaction serializes reservations across instances and processes.
        with self._route_lock:
            self.usd_cap=100 if is_recovery else self.soft_usd
            try:return super().reserve(key,amount,provider,phase,paper)
            finally:self.usd_cap=100

    @staticmethod
    def maximum_usd(model,input_tokens,max_output_tokens,batch=True):
        if input_tokens>=272000:raise ValueError('Long-context price tier not allowed in compact figure route')
        return ((input_tokens+512)*OPENAI_PRICES[model][2]+max_output_tokens*OPENAI_PRICES[model][3])/1e6*(.5 if batch else 1)
