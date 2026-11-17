"""Bounded review evidence, durable annotations and HTTP guardrails."""
import copy
import csv
import io
import hashlib
import http.client
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
import numpy as np
import rasterio
from rasterio.transform import from_origin
from pyproj import Transformer
from hydraulics import physical_review as r


class PhysicalReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        self.case = self.root / 'hydraulics_gpu'; self.case.mkdir()
        self.terrain = self.case / 'terrain.tif'
        z = np.arange(100, dtype='float32').reshape(10,10); z[5,4] = -9999
        with rasterio.open(self.terrain, 'w', driver='GTiff', height=10, width=10, count=1,
                           dtype='float32', transform=from_origin(500000,1400010,1,1),
                           crs='EPSG:32648', nodata=-9999) as src: src.write(z,1)
        (self.case / 'manifest.json').write_text(json.dumps({'status':'complete','snapshots':[{'key':'initial','time_s':0},{'key':'final','time_s':60}]}))
        self.protected = [self.terrain, self.case/'manifest.json', self.root/'legacy.json', self.root/'solver.json']
        for p in self.protected[2:]: p.write_text('{"unchanged":true}')
        self.before = {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.protected}
        self.patches = [patch.object(r,'STORE',self.root/'private'/'reviews.json'),patch.object(r,'case_directory',return_value=self.case)]
        for p in self.patches:p.start()
        self.togeo = Transformer.from_crs(32648,4326,always_xy=True)
    def tearDown(self):
        for p,h in self.before.items(): self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),h)
        for p in self.patches:p.stop()
        self.temp.cleanup()
    def request(self,kind='stage_assumption'):
        c=r.draft({'candidate_type':kind,'geometry':None})
        c.update(status='unresolved',reviewer='Synthetic test',interpretation='',evidence=[],uncertainty='',next_action='Obtain measured stage',context=r.case_context('hydraulics_gpu','final'))
        return {'expected_revision':0,'record':c}
    def test_durable_history_independent_assumptions_export_permissions(self):
        req=self.request(); one=r.save(req);self.assertEqual(r.state()['revision'],1)
        second=self.request('bathymetry_assumption');second['expected_revision']=1;r.save(second)
        req['expected_revision']=2;req['record']['next_action']='Measure datum';r.save(req)
        data=r.export();self.assertEqual(len(data['records']),2);self.assertEqual(len(data['history']),3)
        self.assertEqual(data['history'][2]['before']['next_action'],'Obtain measured stage')
        self.assertEqual(json.loads(json.dumps(data))['revision'],3)
        self.assertEqual(os.stat(r.STORE).st_mode & 0o777,0o600)
        self.assertEqual(os.stat(r.STORE.parent).st_mode & 0o777,0o700)
    def test_concurrent_revision_allows_one_writer_and_retains_both_forms(self):
        reqs=[self.request(),self.request()]
        def submit(req):
            try:return r.save(req)['revision']
            except r.Conflict:return 'conflict'
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(submit,reqs))
        self.assertCountEqual(results,[1,'conflict']);self.assertEqual(len(r.state()['history']),1)
    def test_atomic_failure_leaves_previous_readable_and_removes_temp(self):
        req=self.request();r.save(req);before=r.STORE.read_bytes();req['expected_revision']=1
        with patch.object(r.os,'replace',side_effect=OSError('synthetic failure')):
            with self.assertRaises(OSError):r.save(req)
        self.assertEqual(r.STORE.read_bytes(),before);self.assertFalse(list(r.STORE.parent.glob('.review-*')))
    def test_status_requirements_and_geometry_source_conflict(self):
        for change in ({'status':'observation'},{'status':'reviewed_hypothesis'},{'next_action':''},{'reviewer':''}):
            req=self.request();req['record'].update(change)
            with self.assertRaises(ValueError):r.save(req)
        req=self.request();req['record'].update(status='reviewed_hypothesis',interpretation='Test claim',uncertainty='Unknown datum',evidence=[{'text':'Test observation','reference':'synthetic:fixture'}])
        r.save(req)
        req['expected_revision']=1;req['record']['source_refs'][0]['geometry_sha256']='changed'
        with self.assertRaises(r.Conflict):r.save(req)
        req=self.request();req['record']['context']['terrain_identity']['size']+=1
        with self.assertRaises(r.Conflict):r.save(req)
    def test_profile_native_values_nodata_outside_caps_and_case_identity(self):
        guide=[list(self.togeo.transform(x,1400004.5)) for x in (499999.5,500010.5)]
        result=r.profile({'case':'hydraulics_gpu','snapshot':'initial','coordinates':guide})
        self.assertAlmostEqual(result['length_m'],11,places=5)
        self.assertIsNone(result['elevation_m'][0]);self.assertIsNone(result['elevation_m'][-1])
        self.assertIn(None,result['elevation_m'][1:-1]);self.assertIn(50.,result['elevation_m'])
        self.assertEqual(result['context']['case'],'hydraulics_gpu');self.assertEqual(result['context']['time_s'],0)
        self.assertLessEqual(len(result['station_m']),4096);self.assertLess(result['valid_fraction'],1)
        long=[list(self.togeo.transform(x,1400004.5)) for x in (500000,502001)]
        with self.assertRaises(ValueError):r.profile({'coordinates':long})
        for guide in ([[0,float('nan')],[1,2]],[[True,0],[1,2]],[[181,0],[1,2]],[[0,0]]):
            with self.assertRaises(ValueError):r.profile({'coordinates':guide})
    def test_viewport_bounds_caps_sort_and_source_disappearance(self):
        ports=[]
        for i in range(510):
            c=r.draft({'candidate_type':'crossing_gap','geometry':{'type':'Point','coordinates':[103.86,13.419]}});c.update(id=f'port:{i:04}',origin='mapped_port');ports.append(c)
        with patch.object(r,'port_candidates',return_value=(ports,True)):
            result=r.candidates([103.85,13.41,103.87,13.43],'hydraulics_gpu')
        self.assertEqual(len(result['candidates']),500);self.assertTrue(result['truncated']);self.assertEqual(len(result['assumptions']),2)
        self.assertEqual(result['candidates'][0]['origin'],'seed')
        for b in ([0,0,1,float('inf')],[1,0,0,1],[],[0,0,1,90]):
            with self.assertRaises(ValueError):r.candidates(b)
        with patch.object(r,'port_candidates',side_effect=FileNotFoundError):
            self.assertTrue(r.candidates([103,13,104,14])['warnings'])

    def test_stale_seed_evidence_reported_without_rewriting_record(self):
        seed=next(c for c in r.seed_candidates() if c['geometry'] is not None)
        seed.update(status='unresolved',reviewer='Synthetic',interpretation='',evidence=[],uncertainty='',next_action='Obtain evidence',context=r.case_context())
        saved=r.save({'expected_revision':0,'record':seed});stored=copy.deepcopy(saved['records'][seed['id']])
        changed=copy.deepcopy(r.seed_candidates());changed[0]['source_refs'][0]['version']='different'
        with patch.object(r,'seed_candidates',return_value=changed):
            state=r.state();self.assertTrue(state['evidence_status'][seed['id']]['stale'])
            self.assertEqual(state['records'][seed['id']],stored)
            with self.assertRaises(r.Conflict):r.save({'expected_revision':1,'record':seed})
    def test_real_port_viewport_retrieval_stable_and_truncated(self):
        from hydraulics import water_network_view as network
        folder=self.root/'network';folder.mkdir();features=[]
        for i in reversed(range(505)):
            features.append({'type':'Feature','geometry':{'type':'Point','coordinates':[103.86,13.419]},'properties':{'id':f'p{i:04}'}})
        features.append({'type':'Feature','geometry':{'type':'Point','coordinates':[104.,14.]},'properties':{'id':'outside'}})
        (folder/'ports.geojson').write_text(json.dumps({'type':'FeatureCollection','features':features}))
        with patch.object(network,'scope',return_value=(self.case,folder)):
            ports,truncated=r.port_candidates((103.85,13.41,103.87,13.43),'hydraulics_gpu')
        self.assertEqual(len(ports),500);self.assertTrue(truncated)
        self.assertEqual(ports[0]['source_refs'][0]['source_id'],'p0000')
        self.assertEqual(ports[-1]['source_refs'][0]['source_id'],'p0499')
        with patch.object(network,'scope',return_value=(self.case,folder)):
            full,truncated=r.port_candidates((103.85,13.41,103.87,13.43),'hydraulics_gpu',limit=20000)
        self.assertEqual(len(full),505);self.assertFalse(truncated)

    def test_priority_suggestions_and_explicit_scoped_assignment(self):
        c=r.draft({'candidate_type':'inlet_face','geometry':{'type':'Point','coordinates':[103.86,13.419]}})
        self.assertEqual(r.ranking(c)['priority'],'U')
        self.assertEqual(r.ranking(c,{'triage':{'route_relation':'on_route'}})['priority'],'P1')
        self.assertEqual(r.ranking(c,{'triage':{'route_relation':'connected_storage'}})['priority'],'P2')
        self.assertEqual(r.ranking(c,{'triage':{'route_relation':'outside_scope'}})['priority'],'P3')
        req=self.request();req['record']['triage']={'priority':'P3','route_relation':'unknown','reason':'','scope':'First test'}
        with self.assertRaises(ValueError):r.save(req)
        req['record']['triage']['reason']='Separate distant basin, exclude from initial route'
        r.save(req);stored=r.state()['records'][req['record']['id']]
        self.assertEqual(r.ranking(stored,stored)['priority'],'P3')
        req['expected_revision']=1;del req['record']['triage'];r.save(req)
        self.assertEqual(r.state()['records'][stored['id']]['triage'],stored['triage'])

    def test_tsv_includes_unreviewed_and_saved_outside_viewport_flat_and_safe(self):
        req=self.request();req['record'].update(interpretation='=1+1\nsecond\tline',next_action='@SUM(A1:A2)')
        req['record']['triage']={'priority':'P3','route_relation':'outside_scope','reason':'Outside initial route','scope':'Synthetic test route'}
        r.save(req)
        with patch.object(r,'port_candidates',return_value=([],False)):
            result=r.review_list_tsv([100,10,101,11],'hydraulics_gpu','initial','viewport')
        rows=list(csv.DictReader(io.StringIO(result.lstrip('\ufeff')),delimiter='\t'))
        self.assertEqual(len(rows),4)  # 3 curated tasks, plus saved assumption outside viewport
        self.assertEqual(rows[0]['Work group'],'1');self.assertEqual(rows[-1]['Work group'],'4')
        self.assertEqual(rows[-1]['Interpretation'],"'=1+1 second line")
        self.assertEqual(rows[-1]['Next action'],"'@SUM(A1:A2)")
        self.assertEqual(rows[-1]['Reviewed snapshot'],'final');self.assertNotIn('Selected state',rows[-1])
        self.assertEqual(rows[-1]['Study scope'],'Synthetic test route')
        self.assertTrue(any(x['Review status']=='unreviewed' for x in rows))
        self.assertNotIn('Export coverage', rows[0])
        self.assertFalse(any(None in x for x in rows))

    def test_normalized_tables_and_typed_filtered_workbook(self):
        import zipfile
        from openpyxl import load_workbook
        req=self.request()
        req['record'].update(interpretation='=1+1', evidence=[
            {'text':'Measured level', 'reference':'field:one'},
            {'text':'Photograph', 'reference':'photo:two'}])
        r.save(req)
        port=r.draft({'candidate_type':'channel_storage_contact','geometry':{'type':'Point','coordinates':[103.86,13.419]}})
        port['mapped_attributes']={'source_conduit_id':'channel:1','storage_id':'pond:2','reach_id':'reach:3','contact_length_m':12.5,'terrain_sample_m':21.3}
        with patch.object(r,'port_candidates',return_value=([port],False)):
            tables=r.review_tables([103,13,104,14],snapshot='initial',extent='viewport')
        records=[dict(zip(tables['Review items']['columns'],row)) for row in tables['Review items']['rows']]
        contact=next(x for x in records if x['Item ID']==port['id'])
        self.assertEqual(contact['Work group'],2)
        self.assertEqual(contact['Needed before first test'],'Unknown')
        self.assertEqual(contact['Channel ID'],'channel:1');self.assertEqual(contact['Storage ID'],'pond:2')
        self.assertEqual(contact['Reach ID'],'reach:3');self.assertEqual(contact['Contact length (m)'],12.5)
        self.assertNotIn('Evidence',contact);self.assertNotIn('Source references',contact)
        self.assertEqual([x[3] for x in tables['Evidence']['rows']],['field:one','photo:two'])
        for table in tables.values():
            for row in table['rows']:
                self.assertEqual(len(row),len(table['columns']))
                self.assertTrue(all(value is None or type(value) in (str,int,float,bool) for value in row))
        workbook=load_workbook(io.BytesIO(r.review_workbook(tables)))
        sheet=workbook['Review items'];self.assertEqual(sheet.freeze_panes,'F2')
        self.assertEqual(len(sheet.merged_cells.ranges),0)
        self.assertTrue(sheet.auto_filter.ref);self.assertTrue(sheet.tables)
        self.assertTrue(all(type(sheet.cell(row,1).value) is int for row in range(2,sheet.max_row+1)))
        self.assertTrue(all(cell.data_type!='f' for ws in workbook for row in ws for cell in row))
        self.assertEqual(workbook['Evidence'].max_row,3)
        with zipfile.ZipFile(io.BytesIO(r.review_tsv_bundle(tables))) as archive:
            self.assertEqual(set(archive.namelist()),{'review_items.tsv','evidence.tsv','sources.tsv','notes.tsv','metadata.tsv'})
            rows=list(csv.DictReader(io.StringIO(archive.read('evidence.tsv').decode('utf-8-sig')),delimiter='\t'))
            self.assertEqual([x['Reference'] for x in rows],['field:one','photo:two'])


class HTTPReviewTests(PhysicalReviewTests):
    def test_http_same_origin_limits_conflicts_and_invalid_case(self):
        from server import DashboardServer,Handler
        server=DashboardServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def request(method,path,body=None,headers=None):
            c=http.client.HTTPConnection(*server.server_address,timeout=5);c.request(method,path,body,headers or {});resp=c.getresponse();data=resp.read();code=resp.status;c.close();return code,data
        try:
            req=self.request();body=json.dumps(req)
            self.assertEqual(request('POST','/api/physical-review/save',body,{'Origin':'http://other.invalid'})[0],403)
            self.assertFalse(r.STORE.exists())
            self.assertEqual(request('POST','/api/physical-review/save','[]')[0],400)
            self.assertEqual(request('POST','/api/physical-review/save','{}',{'Content-Length':'100001'})[0],400)
            self.assertEqual(request('POST','/api/physical-review/save',body)[0],200)
            self.assertEqual(request('POST','/api/physical-review/save',body)[0],409)
            code,data=request('GET','/api/physical-review/export');self.assertEqual(code,200);self.assertEqual(json.loads(data)['revision'],1)
            code,data=request('GET','/api/physical-review/export.tsv?bounds=103,13,104,14&snapshot=initial&extent=viewport')
            self.assertEqual(code,200);self.assertTrue(data.decode('utf-8-sig').startswith('Work group\tReview phase\t'))
            self.assertEqual(request('GET','/api/physical-review/export.tsv?bounds=nan,0,1,2')[0],400)
            self.assertEqual(request('GET','/api/physical-review/candidates?bounds=nan,0,1,2')[0],400)
            with patch.object(r,'case_directory',side_effect=ValueError('Unknown regional case')):
                self.assertEqual(request('GET','/api/physical-review/context?case=../../etc')[0],400)
        finally:server.shutdown();server.server_close();thread.join()
