import unittest
from evaluate import set_iou,gt_best
from run_annotation import normalize,validate


class ProtocolTests(unittest.TestCase):
    def test_disconnected_union_counts_all_false_positive_time(self):
        self.assertAlmostEqual(set_iou([[0,4],[10,14]],[[0,4],[20,24]]),1/3)

    def test_overlapping_predictions_not_double_counted(self):
        self.assertEqual(set_iou([[0,8],[4,10]],[[0,10]]),1)

    def test_endpoint_sensitivity_is_explicit(self):
        self.assertEqual(set_iou([[0,3]],[[3,6]]),0)
        self.assertAlmostEqual(set_iou([[0,3]],[[3,6]],True),1/7)

    def test_missing_predicted_event_scores_zero(self):
        self.assertEqual(set_iou([],[[0,4]]),0)
        self.assertEqual(gt_best([],[[0,4],[10,15]])['iou'],0)

    def test_parent_gaps_and_filter_order(self):
        self.assertEqual(normalize([[0,20]],30,[[0,5],[10,12],[17,22]]),[[0,5],[17,20]])

    def test_merge_continuous_event_before_filter(self):
        self.assertEqual(normalize([[1,2],[3,4]],10,None),[[1,4]])

    def test_closed_phase_intervals_cannot_share_endpoint(self):
        qs=[{'id':'a','parent_predicted_segments':None},{'id':'b','parent_predicted_segments':None}]
        doc={'video_id':'v','predictions':[{'id':'a','segments':[[0,5]]},{'id':'b','segments':[[5,10]]}]}
        with self.assertRaisesRegex(ValueError,'overlap'):
            validate(doc,'v',qs,11,'phase')


if __name__=='__main__': unittest.main()
