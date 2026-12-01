import copy, unittest, tempfile
from pathlib import Path
from io import BytesIO
from fastapi.testclient import TestClient
from docx import Document
from app.main import app

class RoutingAPITests(unittest.TestCase):
    def setUp(self):
        self.client=TestClient(app)
        self.demo=self.client.get('/api/routing/demo').json()
        self.name=self.demo.pop('name'); self.demo.pop('attribution'); self.demo.pop('graph_version')
    def test_ui(self):
        self.assertEqual(self.client.get('/routing').status_code,404)
    def test_no_reserve(self):
        r=self.client.post('/api/routing/plan',json=self.demo); self.assertEqual(r.status_code,200); d=r.json(); self.assertEqual(d['status'],'proposed'); self.assertGreaterEqual(len(d['options']),2)
        for o in d['options']:
            self.assertNotIn(self.demo['blocked_edge_ids'][0],o['edge_ids']); self.assertEqual(len(o['served_stops']),5)
        self.assertEqual(d['available_vehicles'],6)
    def test_no_vehicles(self):
        self.demo['active_vehicles']=0; r=self.client.post('/api/routing/plan',json=self.demo); self.assertEqual(r.json()['status'],'no_vehicles')
    def test_no_path(self):
        start=self.demo['stops'][0]['node']; self.demo['blocked_edge_ids']=[e['id'] for e in self.demo['edges'] if e['u']==start]; r=self.client.post('/api/routing/plan',json=self.demo); self.assertEqual(r.json()['status'],'no_path')
    def test_skip(self):
        stop=self.demo['stops'][2]; self.demo['blocked_edge_ids']=[e['id'] for e in self.demo['edges'] if e['v']==stop['node']]; self.demo['skippable_stop_ids']=[stop['id']]; r=self.client.post('/api/routing/plan',json=self.demo); self.assertEqual(r.json()['options'][0]['skipped_stops'],[stop['id']])
    def test_invalid(self):
        self.demo['blocked_edge_ids']=['does-not-exist']; self.assertEqual(self.client.post('/api/routing/plan',json=self.demo).status_code,422)
    def test_document(self):
        payload={'plan':self.demo,'option_index':0,'route_name':self.name,'acknowledged':True,'graph_source':'Учебный граф OSM'}
        r=self.client.post('/api/routing/document',json=payload); self.assertEqual(r.status_code,200); doc=Document(BytesIO(r.content)); t=' '.join(p.text for p in doc.paragraphs); self.assertIn('ЧЕРНОВИК',t); self.assertIn(self.demo['stops'][0]['name'],t)
        payload['acknowledged']=False; self.assertEqual(self.client.post('/api/routing/document',json=payload).status_code,422)
    def test_invalid_option(self):
        self.demo['active_vehicles']=0; r=self.client.post('/api/routing/document',json={'plan':self.demo,'option_index':0,'route_name':'Учебный','acknowledged':True}); self.assertEqual(r.status_code,409)
