"""Operator approval of a single settled output overrun within the run budget."""
import argparse
import json
import sqlite3
from .chat_ledger import totals, METRICS
from ..workflow import transaction

class LocalStore:
    def connect(self):
        return sqlite3.connect('file:.local/plans.sqlite3?mode=rw', uri=True)

def approve(store, rid, seq, call, ceiling, note):
    if not note.strip():
        raise ValueError('Approval reason required')
    with transaction(store) as db:
        state = json.loads(db.execute('SELECT body FROM studio_runs WHERE id=?',(rid,)).fetchone()[0])
        if (state['sequence'],state['status'],state['error']) != (seq,'paused','blocked_budget'):
            raise ValueError('Stale run')
        cap, actual = db.execute("SELECT reservation,actual FROM chat_model_calls WHERE run_id=? AND id=? AND status='settled' AND frozen=1",(rid,call)).fetchone()
        limits, usage = json.loads(cap), json.loads(actual)
        if [k for k in METRICS[:-1] if usage[k]>limits[k]] != ['output_tokens'] or usage['output_tokens']>ceiling:
            raise ValueError('Outside approval')
        budget = json.loads(db.execute('SELECT config FROM chat_model_config WHERE run_id=?',(rid,)).fetchone()[0])['budget']
        current = totals(db,rid)
        # Failed CLI calls keep their full reservations, as in ledger.reserve.
        pending = db.execute("SELECT id,status,reservation,actual FROM chat_model_calls WHERE run_id=? AND status!='settled'",(rid,)).fetchall()
        if any(status!='unknown' or actual is not None for _,status,_,actual in pending):
            raise ValueError('Unsettled live call')
        if pending and ('cost' in budget or budget.get('strict_cost')):
            raise ValueError('Unknown cost requires reconciliation')
        if any(current['settled'][k]+current['reserved'][k]>v for k,v in budget.items() if k!='strict_cost'):
            raise ValueError('Outstanding calls or run limit exceeded')
        db.execute('CREATE TABLE IF NOT EXISTS studio_overrun_approvals(call_id TEXT PRIMARY KEY, run_id TEXT, sequence INTEGER, reservation TEXT, actual TEXT, ceiling INTEGER, reason TEXT, approved_at TEXT DEFAULT CURRENT_TIMESTAMP)')
        db.execute('INSERT INTO studio_overrun_approvals VALUES(?,?,?,?,?,?,?,CURRENT_TIMESTAMP)',(call,rid,seq,cap,actual,ceiling,note))
        db.execute('CREATE TABLE IF NOT EXISTS studio_approval_holds(approval_id TEXT, unknown_id TEXT, reservation TEXT, PRIMARY KEY(approval_id,unknown_id))')
        db.executemany('INSERT INTO studio_approval_holds VALUES(?,?,?)',[(call,key,res) for key,_,res,_ in pending])
        db.execute('UPDATE chat_model_calls SET frozen=0 WHERE id=? AND run_id=?',(call,rid))
        print(current['settled'])

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for name,kind in [('run',str),('seq',int),('call',str),('ceiling',int),('reason',str)]:
        p.add_argument(name,type=kind)
    a=p.parse_args()
    approve(LocalStore(),a.run,a.seq,a.call,a.ceiling,a.reason)
