import json
import unittest
from unittest.mock import patch
from backend.studio.runtime import call_model, validate_decisions


class SynthesisReferenceTest(unittest.TestCase):
    def test_diagnostics_identify_missing_unknown_and_duplicate(self):
        with self.assertRaises(ValueError) as error:
            validate_decisions({'decisions':[{'proposal_id':'wrong'},{'proposal_id':'wrong'}]}, [{'id':'P1'},{'id':'P2'}])
        text=str(error.exception)
        for expected in ('P1','P2','wrong','missing','unknown','duplicate'):
            self.assertIn(expected,text)

    def test_model_repair_receives_complete_ids_and_preserves_outcomes(self):
        proposals=[{'id':'architecture:1:v0:d0:architect'},{'id':'architecture:1:v0:d1:tester'}]
        good={'summary':'汇总','spec':{},'assumptions':[],'questions':[],'disagreements':[],
              'decisions':[{'proposal_id':p['id'],'disposition':'accepted','reason':'采纳'} for p in proposals]}
        bad={**good,'decisions':[{'proposal_id':'invented','disposition':'accepted','reason':'采纳'}]}
        seen=[]
        def complete(messages):
            import copy
            seen.append(copy.deepcopy(messages))
            return json.dumps(bad if len(seen)==1 else good)
        with patch('backend.studio.runtime.HttpProvider.from_env') as factory:
            factory.return_value.complete.side_effect=complete
            result=call_model('synthesis',{'stage':'architecture','proposals':proposals})
        self.assertEqual(result['decisions'],good['decisions'])
        for proposal in proposals:
            self.assertIn(proposal['id'],seen[0][0]['content'])
            self.assertIn(proposal['id'],seen[1][-1]['content'])
        self.assertIn('invented',seen[1][-1]['content'])

if __name__=='__main__':unittest.main()
