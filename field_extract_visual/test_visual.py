import unittest
from .run import assemble


class SourceBindingTests(unittest.TestCase):
    def sample(self):
        p=dict(id="P",sha="main-sha",title="Sample",doi="",pdf="article.pdf",families="")
        evidence={"main:p2":dict(page=2,doc="main",path="article.pdf",sha="main-sha",locator="physical page 2")}
        inv=dict(experiments=[dict(id="E")],arms=[],sources=[dict(key="main:p2",label="Table 1",kind="table",decision="target")])
        group=dict(exp="E",domain="Yield",metric="grain yield",crop="wheat",period="2004",scope="target",unit="Mg/ha",
            cells=[["nt","NT",4.5,None,"not_reported",None,"Tillage","grain","4.5a"],
                   ["ct","CT",4.2,None,"not_reported",None,"Tillage","grain","4.2b"]],
            pairs=[["nt","ct","conditional","unreported residue management"]])
        return p,evidence,inv,group

    def test_directed_pair_foreign_keys(self):
        p,e,inv,g=self.sample()
        rows=assemble(p,e,inv,{0:dict(outcome_status="read",groups=[g])},[])
        q=rows["meta_review_queue"][0]
        self.assertEqual((q["treatment_mean"],q["control_mean"],q["page"]),(4.5,4.2,2))
        self.assertEqual(q["control_uncertainty_value"],None)
        self.assertEqual(rows["arm_observations"][0]["source_document_sha"],"main-sha")

    def test_duplicate_slot_cannot_generate_pair(self):
        p,e,inv,g=self.sample()
        g["cells"].append(g["cells"][0].copy())
        rows=assemble(p,e,inv,{0:dict(outcome_status="read",groups=[g])},[])
        self.assertEqual(rows["pair_candidates"],[])

    def test_contextual_values_stay_out_of_priority_queue(self):
        p,e,inv,g=self.sample();g["scope"]="support"
        rows=assemble(p,e,inv,{0:dict(outcome_status="read",groups=[g])},[])
        self.assertEqual(len(rows["pair_candidates"]),1)
        self.assertFalse(rows["meta_review_queue"])


if __name__=="__main__":unittest.main()
