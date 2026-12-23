"""Audit the 50-task Notes rule store and count reference-tokenizer tokens.

Source export is read-only. Counts are text tokenizations, not API billing or RAM.
"""
import hashlib
import importlib.metadata
import json
import sqlite3
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import tiktoken

HERE=Path(__file__).resolve().parent
SRC=HERE/'persistent_app_memory_notes_50_tasks_2026-11-05'
OUT=HERE/'analysis/memory_scalability'
FIG=HERE/'paper_latex/figures/revision'
HEADER=('Learned app knowledge from previous tasks (apply only when its conditions '
        'match; current user instructions and observed UI take precedence):\n')


def canonical(rules):
    return sorted((r['id'],r['condition'],r['rule'],int(r['revision'])) for r in rules)


def main():
    OUT.mkdir(parents=True,exist_ok=True);FIG.mkdir(exist_ok=True)
    tasks=pd.read_csv(SRC/'tables/tasks_50.csv')
    growth=pd.read_csv(SRC/'tables/rule_growth_0_50.csv')
    enc=tiktoken.get_encoding('o200k_base')
    assert tasks.task_number.tolist()==list(range(1,51))
    assert tasks.task_id.nunique()==50
    fingerprints={}
    def record(path):
        fingerprints[str(path.relative_to(SRC))]=hashlib.sha256(path.read_bytes()).hexdigest()
    for rel in ['README.md','provenance.json','tables/tasks_50.csv','tables/rule_growth_0_50.csv',
                'memory/final_rules.json','memory/final_after_task_50.sqlite3',
                'raw/round2_tasks_26_50/memory_initial.json',
                'source_snapshot/droidagent/droidagent/memories/app_rules.py']:
        record(SRC/rel)
    rows=[dict(task_number=0,round=0,rule_count=0,rule_characters=0,
               rule_text_tokens=0,formatted_block_tokens=0,formatted_block_characters=0,added=0,refined=0)]
    previous=[];checkpoints={};configs=0
    for _,r in tasks.iterrows():
        path=SRC/r.snapshot_path;record(path)
        snap=json.loads(path.read_text(encoding='utf-8'))
        assert canonical(snap['before'])==canonical(previous),int(r.task_number)
        rules=sorted(snap['after'],key=lambda rule:rule['id'])
        count=len(rules);chars=sum(len(x['condition'])+len(x['rule']) for x in rules)
        assert count==int(r.rules_after)
        assert len(snap['before'])==int(r.rules_before)
        assert chars==int(r.rule_characters_after)
        assert len(snap['added_ids'])==int(r.added)
        assert len(snap['refined_ids'])==int(r.refined)
        # Canonical text serializations make the token measurement reproducible.
        content='\n'.join(x['condition']+'\n'+x['rule'] for x in rules)
        block=HEADER+'\n'.join(f"[{x['id']}] When {x['condition']}: {x['rule']}" for x in rules) if rules else ''
        rows.append(dict(task_number=int(r.task_number),round=int(r['round']),rule_count=count,
                         rule_characters=chars,rule_text_tokens=len(enc.encode(content)),
                         formatted_block_tokens=len(enc.encode(block)),
                         formatted_block_characters=len(block),added=int(r.added),refined=int(r.refined)))
        if int(r.task_number) in [10,25,50]:
            checkpoints[str(int(r.task_number))]=dict(rows[-1])
        cfg_path=SRC/r.agent_artifacts_path/'agent_config.json'
        record(cfg_path);cfg=json.loads(cfg_path.read_text(encoding='utf-8'))
        assert cfg['reasoning_effort']=='medium'
        assert all(cfg[k]=='gpt-6.1-sol' for k in ['actor_model','observer_model','planner_model','reflector_model','verifier_model'])
        configs+=1;previous=rules
    frame=pd.DataFrame(rows)
    assert frame[['task_number','rule_count','rule_characters','added','refined']].equals(growth[['task_number','rule_count','rule_characters','added','refined']])
    initial=json.loads((SRC/'raw/round2_tasks_26_50/memory_initial.json').read_text(encoding='utf-8'))
    assert len(initial['rules'])==15
    snapshot25=json.loads((SRC/tasks.iloc[24].snapshot_path).read_text(encoding='utf-8'))
    assert canonical(initial['rules'])==canonical(snapshot25['after'])
    assert canonical(previous)==canonical(json.loads((SRC/'memory/final_rules.json').read_text(encoding='utf-8')))
    db=sqlite3.connect((SRC/'memory/final_after_task_50.sqlite3').resolve().as_uri()+'?mode=ro',uri=True)
    db.row_factory=sqlite3.Row
    assert canonical([dict(r) for r in db.execute('SELECT * FROM app_rules')])==canonical(previous)
    operations=dict(db.execute('SELECT operation,count(*) FROM app_rule_changes GROUP BY operation').fetchall())
    db.close()
    assert operations=={'add':23,'refine':11}
    fits={};x=frame.task_number.to_numpy()
    for col in ['rule_count','rule_text_tokens','formatted_block_tokens']:
        y=frame[col].to_numpy();slope,intercept=np.polyfit(x,y,1);pred=slope*x+intercept
        fits[col]=dict(slope=float(slope),intercept=float(intercept),r_squared=float(1-((y-pred)**2).sum()/((y-y.mean())**2).sum()))
    frame.to_csv(OUT/'rule_growth_tokens_0_50.csv',index=False)
    report=dict(scope='One Notes app, 50 sequential task executions; two batches, one shared store, preserved app state.',
                sources=dict(tasks=50,droidtask_goals=int((tasks.task_source=='droidtask').sum()),additional_goals=int((tasks.task_source=='additional').sum())),
                selected_configs_verified=configs,tokenizer=dict(package='tiktoken',version=importlib.metadata.version('tiktoken'),encoding='o200k_base',
                    interpretation='Fixed reference tokenizer. Counts are not asserted to equal the gpt-6.1-sol tokenizer or API billing.',
                    model_mapping_reference='https://raw.githubusercontent.com/openai/tiktoken/main/tiktoken/model.py'),
                token_serialization=dict(rule_text='Sort by stable rule ID; join each condition and rule with newline, then join records with newline. Excludes IDs, revision/audit metadata and framing.',
                    formatted_block='Canonical ID-sorted memory context: prompt header plus [ID] When condition: rule lines. Includes IDs and framing; excludes all other prompt content and chat-envelope overhead.'),
                checkpoints=checkpoints,updates=operations,linear_fits=fits,
                prompt_selection=dict(source_line_budget_characters=12000,max_canonical_block_characters=int(frame.formatted_block_characters.max()),
                                      full_store_fits_text_budget_in_this_trace=True),
                interpretation='Modest approximately linear growth over the observed range. Descriptive OLS on cumulative observations is not a complexity bound or a test excluding all exponential growth beyond 50 tasks.',
                limitations=['Single app and task order','No no-memory control or independent repeated run','No independently validated task-success or rule-quality conclusion','Not RAM, API billing, or total task token consumption','Prompt-context budget does not cap stored rule count; reflector still reads all rules'],
                source_sha256=fingerprints)
    (OUT/'memory_scalability_audit.json').write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    plt.rcParams.update({'font.family':'DejaVu Sans','font.size':10.5,'axes.spines.top':False,'axes.spines.right':False,'pdf.fonttype':42})
    fig,ax=plt.subplots(figsize=(5.4,2.8),layout='constrained')
    right=ax.twinx()
    tokens=ax.plot(x,frame.rule_text_tokens,color='#2459a6',linewidth=1.8,label='Rule-text tokens')[0]
    rules=right.step(x,frame.rule_count,where='post',color='#b15c16',linestyle='--',linewidth=1.8,label='Stored rules')[0]
    ax.set(xlabel='Sequential tasks',ylabel='Rule-text tokens',xlim=(0,50),ylim=(0,1600))
    right.set(ylabel='Stored rules',ylim=(0,26))
    right.spines['right'].set_visible(True)
    ax.set_xticks([0,10,20,30,40,50])
    right.set_yticks([0,5,10,15,20,25])
    ax.legend(handles=[tokens,rules],fontsize=9.5,loc='upper left',frameon=False)
    ax.grid(axis='y',color='#dddddd',linewidth=.6)
    ax.set_axisbelow(True)
    fig.savefig(FIG/'memory_growth_notes_50.pdf',bbox_inches='tight')
    fig.savefig(FIG/'memory_growth_notes_50.png',dpi=200,bbox_inches='tight')
    plt.close(fig)
    # Confirm that the audited export was not changed by the analysis.
    assert all(hashlib.sha256((SRC/rel).read_bytes()).hexdigest()==value for rel,value in fingerprints.items())
    print(json.dumps({'checkpoints':checkpoints,'fits':fits,'verified_configs':configs},indent=2))


if __name__=='__main__':main()
