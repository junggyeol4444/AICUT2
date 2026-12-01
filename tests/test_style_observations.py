import unittest
from backend.style_worker import normalize_observations


class StyleObservationsTest(unittest.TestCase):
    def test_out_of_frame_boxes_do_not_survive_as_learned_positions(self):
        for box in ([.8,.8,.4,.4],[0,0,0,.1],[True,0,.2,.2],[0,0,float('nan'),.2]):
            raw={'kind':'subtitle','parameters':{'bbox':box,'color':'#ffffff'}}
            result=normalize_observations([raw])[0]['parameters']
            self.assertNotIn('bbox',result)
            self.assertEqual(result['color'],'#ffffff')
            self.assertEqual(raw['parameters']['bbox'],box)

    def test_glyph_height_and_line_count_are_separate_and_validated(self):
        valid={'kind':'subtitle','parameters':{'bbox':[.2,.6,.6,.3],'glyph_height_ratio':.05,'line_count':3}}
        result=normalize_observations([valid])[0]['parameters']
        self.assertEqual(result['glyph_height_ratio'],.05)
        self.assertEqual(result['line_count'],3)
        self.assertEqual(result['exact_font_identity'],'unknown')
        for glyph in (True,-.1,float('inf')):
            result=normalize_observations([{'kind':'subtitle','parameters':{'glyph_height_ratio':glyph,'line_count':1.5}}])[0]['parameters']
            self.assertNotIn('glyph_height_ratio',result)
            self.assertNotIn('line_count',result)
