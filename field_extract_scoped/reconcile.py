"""Cross-check sources, repeated reports, assignment units and directed pairs once per paper."""
from field_extract.library import revise
from field_extract.plan import SCOPE,policy
from field_extract_visual.originals import source_inputs,text_item
from .read import encoded,visual_request

PROMPT="""Audit the supplied draft against the original article. Return corrections only.
The cell address is [source,group,cell], the group address [source,group]. Read actual table
rows, original figure axes and narrative separately. Detect a marginal mean inconsistent with
its components or the prose, repeated estimates and claims attributed to the wrong source.
Keep authors' printed numbers and source conflicts traceable. Only replace an erroneous
printed interpretation when another explicit original statement or source unequivocally supports
it. Otherwise withhold unresolved pairs and preserve the original observation.
Distinguish real target outcomes, baseline support/aggregation and non-target ancillary rows.
Re-examine independent assignment for n, error basis for the arm, and the two actual management
regimes. Unknown residue placement cannot prove a package; the same amount deliberately retained
on the surface vs incorporated can prove one. Different sites, crops, years or sources cannot
create an arm pair. A change to rotation or other management may be outcome-specific. Preserve
correct fields. When comparing unreported residue management do not assume either equality or
inequality; apply the supplied rules. Never promote invented means or variances.
For each correction cite its physical original page, table/figure/paragraph, and what is printed.
Group addresses and cell indices are immutable. Use numeric source-page keys like main:p3 as
supplied. Return {"cell_edits":[{"at":[s,g,i],"action":"correct|omit|withhold_pairs",
"fields":{"mean":number,"n":integer_or_null,"error":number_or_null,"error_type":"..."},"evidence":"..."}],
"group_edits":[{"at":[s,g],"scope":"target|support|proxy|omit","evidence":"..."}],
"pair_edits":[{"at":[s,g],"t":"actual cell arm id","c":"actual cell arm id",
"kind":"strict|conditional|package|ineligible","evidence":"..."}],
"unresolved_sources":["source/page and remaining limitation"]}. Empty lists when verified.
Use omission only for outside-scope or duplicate positions with cited primary source, keeping unique
published marginals distinct. Do not suppress valid cells purely because the pair or n is uncertain.
Preserve jointly published, directed arm means with a note when weights cannot be reconstructed
from a table of different quantities. Differences between an average ratio and a ratio of averages
are not themselves contradictions. If one approximate prose number describes multiple sites or
crops jointly, retain a single joint descriptor. Never project it onto separately named arms.
If an issue affects many groups, use one edit per group. Do not reverse the project's managed-
relative-to-comparator direction. Do not change n to a non-null value without original evidence
of independently allocated field assignments relevant to THIS estimate, never from readouts."""


def apply_edits(answers,response,issues):
    omit_groups=set();omit_cells=set()
    def locate(edit,size):
        address=edit.get("at")
        if not isinstance(address,list) or len(address)!=size or any(type(v) is not int or v<0 for v in address):
            raise ValueError("Invalid original audit address")
        source,group=address[:2];evidence=edit.get("evidence")
        if not isinstance(evidence,str) or not evidence.strip():raise ValueError("Missing original edit evidence")
        return tuple(address),answers[source]["groups"][group],evidence
    for e in response["group_edits"]:
        key,g,note=locate(e,2)
        if e["scope"]=="omit":omit_groups.add(key)
        elif e["scope"] in ("target","support","proxy"):g["scope"]=e["scope"]
        else:raise ValueError("Invalid revised scope")
    for e in response["cell_edits"]:
        key,g,note=locate(e,3);v=g["cells"][key[2]];action=e["action"]
        if action=="omit":omit_cells.add(key)
        elif action=="withhold_pairs":v[8]=f"{v[8]} | Paired use held: {note}"
        elif action=="correct":
            for field,number in (("mean",2),("error",3),("error_type",4),("n",5)):
                if field not in (e.get("fields") or {}):continue
                value=e["fields"][field]
                if field=="mean" and type(value) not in (int,float):raise ValueError("Expected a numeric corrected mean")
                if field=="n" and value is not None and value!=v[5]:
                    issues.append(dict(issue="additional independent n proposed in reconciliation",details=note))
                    continue
                v[number]=value
            v[8]=f"{v[8]} | Original source reconciliation: {note}"
        else:raise ValueError("Invalid original cell edit")
    for e in response["pair_edits"]:
        _,g,note=locate(e,2);t,c,kind=e["t"],e["c"],e["kind"]
        g["pairs"]=[v for v in g.get("pairs",[]) if len(v)==4 and v[:2]!=[t,c]]
        if kind=="ineligible":continue
        if kind not in ("strict","conditional","package"):raise ValueError("Invalid scientific pair class")
        ids={v[0] for v in g["cells"] if isinstance(v,list) and len(v)==9}
        if t==c or not {t,c}<=ids:raise ValueError("Pair correction refers to absent arms")
        g["pairs"].append([t,c,kind,note])
    for s,a in answers.items():
        for j,g in enumerate(a["groups"]):
            held={v[0] for i,v in enumerate(g.get("cells",[])) if (s,j,i) in omit_cells}
            g["cells"]=[v for i,v in enumerate(g.get("cells",[])) if (s,j,i) not in omit_cells]
            g["pairs"]=[p for p in g.get("pairs",[]) if len(p)==4 and not held.intersection(p[:2])]
        a["groups"]=[g for j,g in enumerate(a["groups"]) if (s,j) not in omit_groups]
    issues.extend(dict(issue="source still unresolved after reconciliation",details=v) for v in response["unresolved_sources"])


def reconcile(p,evidence,inv,answers,issues,cap,folder):
    for i,a in answers.items():
        if inv["sources"][i].get("decision")=="support":
            for g in a["groups"]:
                if g.get("scope")=="target":g["scope"]="support"
    if not any(a["groups"] for a in answers.values()):return
    groups=[]
    for s,a in answers.items():
        for j,g in enumerate(a["groups"]):
            groups.append(dict(at=[s,j],source=inv["sources"][s].get("label"),
                definition={k:g.get(k) for k in ("page_key","metric","scope","unit","period","crop","depth","aggregation","background")},
                cells=[[i,*v] for i,v in enumerate(g.get("cells",[]))],pairs=g.get("pairs",[])))
    items=[text_item(encoded(dict(design=inv.get("decision_rules",[]),draft=groups))),*source_inputs(evidence,evidence)]
    result=visual_request(p["id"],"scoped_cross_source_check",SCOPE+"\n"+PROMPT+"\n"+policy(),items,cap)
    if not all(isinstance(result.get(k),list) for k in ("cell_edits","group_edits","pair_edits","unresolved_sources")):
        raise ValueError("Incomplete whole-paper audit")
    revise(folder/"whole_paper_review.json",result)
    apply_edits(answers,result,issues)
