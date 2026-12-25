import json
from backend.studio import batch_review


def test_batch_order_and_checkpoint():
    class Reviewer:
        def complete(self, messages):
            data = json.loads(messages[1]['content'])
            return json.dumps(dict(rows=[[item['criterion']['ac_id'], True, 'T', 'actual evidence']
                                         for item in reversed(data['checks'])]))
    saved = {}
    def checkpoint(key, compute):
        if key not in saved:
            saved[key] = compute()
        return saved[key]
    cases = [dict(ac_id=str(i),verify_method='test') for i in range(13)]
    doc = dict(rules=[dict(id='R', workstream='WP', category='api', requirement='check',
                           acceptance_criteria=cases)])
    plan = dict(tasks=[dict(id='T',description='actual evidence')])
    result = batch_review.run(doc,'planning',plan,checkpoint,Reviewer())
    assert result['batches'] == len(saved) == 3
    assert [row['ac_id'] for row in result['rows']] == [str(i) for i in range(13)]
    assert batch_review.run(doc,'planning',plan,checkpoint,object()) == result
