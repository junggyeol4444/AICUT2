import unittest

from backend.local_ai import stored_event_spans


class StoredEventSpansTest(unittest.TestCase):
    def test_excluded_overlapping_row_is_not_reintroduced_by_first_last_envelope(self):
        rows=[{'start_sec':1,'end_sec':2},{'start_sec':2,'end_sec':20},
              {'start_sec':3,'end_sec':4}]
        spans=stored_event_spans({'mentions':[{'start_sec':1,'end_sec':4}]},rows)
        self.assertEqual([(s['first'],s['last']) for s in spans],[(0,0),(2,2)])

    def test_nonlinear_mention_order_and_pauses_are_preserved_without_duplicate_rows(self):
        rows=[{'start_sec':1,'end_sec':2},{'start_sec':3,'end_sec':4},
              {'start_sec':10,'end_sec':12}]
        spans=stored_event_spans({'mentions':[{'start_sec':10,'end_sec':12,'role':'결과'},
            {'start_sec':1,'end_sec':4,'role':'준비'}, {'start_sec':10,'end_sec':12}]},rows)
        self.assertEqual(spans,[{'first':2,'last':2,'reason':'결과'},
                                {'first':0,'last':1,'reason':'준비'}])

    def test_invalid_saved_ranges_fail_instead_of_selecting_arbitrary_speech(self):
        for start,end in [(None,4),(0,float('nan')),(True,4),(4,4),(-1,4)]:
            with self.subTest(start=start,end=end),self.assertRaises(ValueError):
                stored_event_spans({'mentions':[{'start_sec':start,'end_sec':end}]},[])
