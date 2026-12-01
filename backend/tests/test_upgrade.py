import unittest
from app.routing import RoadGraph, Edge, Stop

class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.graph=RoadGraph({'a':[37.0,55.0],'b':[37.01,55.0],'c':[37.02,55.0],'d':[37.01,55.01],'e':[37.02,55.01]},[
            Edge('ab','a','b',500,60),Edge('bc','b','c',500,60),Edge('ad','a','d',700,90),Edge('db','d','b',500,60),Edge('dc','d','c',700,90),Edge('de','d','e',400,45),Edge('ec','e','c',500,50),Edge('forbidden','a','c',100,10,False)])
        self.stops=[Stop('A','a','A'),Stop('B','b','B'),Stop('C','c','C')]
    def test_detour_keeps_stops(self):
        result=self.graph.plan(self.stops,['ab'],3,0,original_edge_ids=['ab','bc'],return_seconds=120)
        self.assertEqual(result['status'],'proposed'); first=result['options'][0]
        self.assertEqual(first['edge_ids'],['ad','db','bc']); self.assertEqual(first['served_stops'],['A','B','C']); self.assertTrue(first['requires_confirmation']); self.assertAlmostEqual(first['estimated_headway_minutes'],1.8)
    def test_skip_requires_explicit_permission(self):
        self.assertEqual(self.graph.plan(self.stops,['ab','db'],2)['status'],'no_path')
        result=self.graph.plan(self.stops,['ab','db'],2,skippable_stop_ids=['B'])
        self.assertEqual(result['options'][0]['skipped_stops'],['B'])
    def test_no_vehicles(self):
        self.assertEqual(self.graph.plan(self.stops,['ab'],0)['status'],'no_vehicles')
    def test_no_path(self):
        self.assertEqual(self.graph.plan(self.stops,['ab','ad'],1)['status'],'no_path')
    def test_unknown_closure(self):
        with self.assertRaises(ValueError): self.graph.plan(self.stops,['unknown'],1)
    def test_terminal_not_skippable(self):
        with self.assertRaises(ValueError): self.graph.plan(self.stops,['ab'],1,skippable_stop_ids=['A'])
    def test_headway_unknown(self):
        self.assertIsNone(self.graph.plan(self.stops,['ab'],1)['options'][0]['estimated_headway_minutes'])

if __name__=='__main__': unittest.main()
