import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from hydraulics import physical_review as review
from hydraulics import site_review_exchange as exchange
from hydraulics import water_network_view as network


class SiteReviewExchangeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.root = Path(self.temp.name)
        self.packet_id = 'site_review_20261214T120000'; self.case = self.root/'network'; self.case.mkdir()
        (self.case/'ports.geojson').write_text('{}'); self.seed=self.root/'seeds.json';self.seed.write_text('{}')
        self.context={'case':'hydraulics_gpu','snapshot':'final','time_s':60,'terrain_identity':{'size':10},'manifest_identity':{'sha256':'fixture'}}
        c={'id':'seed:test','review_id':'R00001','title':'Synthetic crossing','origin':'seed',
           'candidate_type':'bank_crest_sill','geometry':{'type':'Point','coordinates':[103.86035270596325,13.419033014168363]},
           'source_refs':[{'logical_source':'synthetic','source_id':'one'}],'ranking':{'order':0},'pdf_file':'test.pdf','pdf_page':2}
        self.manifest={'packet_id':self.packet_id,'context':self.context,'items':[c],
            'source_digest':'synthetic-packet','seed_sha256':review.file_identity(self.seed,True)['sha256'],
            'port_sha256':review.file_identity(self.case/'ports.geojson',True)['sha256']}
        packets=self.root/'packets';(packets/self.packet_id).mkdir(parents=True)
        (packets/self.packet_id/'manifest.json').write_text(json.dumps(self.manifest))
        self.patches=[patch.object(exchange,'PACKETS',packets),patch.object(review,'STORE',self.root/'ledger/reviews.json'),
                      patch.object(review,'SEEDS',self.seed),patch.object(review,'case_context',side_effect=lambda *a, **k: copy.deepcopy(self.context)),
                      patch.object(network,'scope',return_value=(self.case,self.case))]
        for p in self.patches:p.start()
        self.path=self.root/'response.xlsx';exchange.build_workbook(self.manifest,[c],self.path)
    def tearDown(self):
        for p in reversed(self.patches):p.stop()
        self.temp.cleanup()
    def ready(self, changes=None):
        book=load_workbook(self.path);sheet=book['Responses'];col={c.value:c.column for c in sheet[1]}
        values={'Submit response':'Ready','Reviewer':'Test reviewer','Review date':'2026-12-14',
                'Evidence basis':'Imagery','Confidence':'Low','Answer 1':'Unknown; photograph is ambiguous.'}
        values.update(changes or {})
        for key,value in values.items():
            target=sheet if key in col else book['Sites']
            columns=col if key in col else {c.value:c.column for c in target[1]}
            target.cell(2,columns[key]).value=value
        book.save(self.path)
    def test_blank_workbook_is_valid_preview_without_mutation(self):
        result=exchange.import_workbook(self.path);self.assertEqual(result['ready_rows'],0);self.assertFalse(review.STORE.exists())
    def test_roundtrip_preview_apply_idempotence_and_history(self):
        self.ready();preview=exchange.import_workbook(self.path);self.assertEqual(preview['new_responses'],1)
        self.assertFalse(review.STORE.exists())
        result=exchange.import_workbook(self.path,True,0);self.assertEqual(result['revision'],1)
        state=review._read();record=state['records']['seed:test'];self.assertEqual(record['status'],'unresolved')
        self.assertEqual(len(record['expert_responses']),1);self.assertEqual(len(state['history']),1)
        self.assertEqual(exchange.import_workbook(self.path,True,1)['new_responses'],0)
        self.assertEqual(review._read()['revision'],1)
    def test_multiple_experts_append_without_overwriting_assessment(self):
        self.ready();exchange.import_workbook(self.path,True,0)
        data=review._read();data['records']['seed:test']['interpretation']='Model team assessment retained';review._atomic_write(data)
        self.ready({'Reviewer':'Second reviewer','Answer 1':'Bridge seen during site visit.'})
        exchange.import_workbook(self.path,True,1)
        record=review._read()['records']['seed:test'];self.assertEqual(len(record['expert_responses']),2)
        self.assertEqual(record['interpretation'],'Model team assessment retained')
    def test_conflict_and_stale_source_never_write(self):
        self.ready()
        with self.assertRaises(review.Conflict):exchange.import_workbook(self.path,True,5)
        self.assertFalse(review.STORE.exists());self.seed.write_text('{"changed":true}')
        with self.assertRaises(review.Conflict):exchange.import_workbook(self.path,True,0)
        self.assertFalse(review.STORE.exists())
    def test_identity_coordinates_and_formulas_rejected(self):
        for key,value in [('Item ID','changed'),('Latitude',10),('Answer 1','=HYPERLINK("bad")')]:
            exchange.build_workbook(self.manifest,self.manifest['items'],self.path);self.ready({key:value})
            with self.assertRaises(ValueError):exchange.import_workbook(self.path)
    def test_measurement_datum_and_choice_validation(self):
        for values in [{'Water depth (m)':-1},{'Opening width (m)':'unknown'},
                       {'Bank or crest elevation (m)':21.4},{'Water passage':'not valid'}, {'Review date':'yesterday'}]:
            exchange.build_workbook(self.manifest,self.manifest['items'],self.path);self.ready(values)
            with self.assertRaises(ValueError):exchange.import_workbook(self.path)
        exchange.build_workbook(self.manifest,self.manifest['items'],self.path)
        self.ready({'Bank or crest elevation (m)':21.4,'Elevation datum':'Local survey benchmark','Measurement method':'Levelling'})
        self.assertEqual(exchange.import_workbook(self.path)['new_responses'],1)
    def test_duplicate_ready_rows_rejected(self):
        self.ready();book=load_workbook(self.path);sheet=book['Responses'];sheet.append([c.value for c in sheet[2]]);book.save(self.path)
        with self.assertRaises(ValueError):exchange.import_workbook(self.path)
    def test_evidence_kept_as_separate_entries(self):
        self.ready();book=load_workbook(self.path);sheet=book['Evidence']
        sheet.cell(2,2).value='photo:1';sheet.cell(2,3).value='Opening photograph'
        sheet.append(['R00001','survey:2','Crest survey',None,'Test surveyor']);book.save(self.path)
        exchange.import_workbook(self.path,True,0)
        self.assertEqual([x['reference'] for x in review._read()['records']['seed:test']['evidence']],['photo:1','survey:2'])
    def test_dashboard_assessment_save_preserves_imported_responses(self):
        self.ready();exchange.import_workbook(self.path,True,0)
        record=copy.deepcopy(review._read()['records']['seed:test'])
        before=copy.deepcopy(record['expert_responses'])
        with patch.object(review,'_canonical',return_value=self.manifest['items'][0]):
            review.save({'expected_revision':1,'record':record})
        self.assertEqual(review._read()['records']['seed:test']['expert_responses'],before)
    def test_registered_packet_downloads_are_allowlisted(self):
        from server import DashboardServer, Handler
        import http.client
        import threading
        output=self.root/'knowledge/Fixed-terrain model/Site expert review'/self.packet_id;output.mkdir(parents=True)
        (output/'Angkor_PRIORITY_first_test.pdf').write_bytes(b'%PDF-fixture')
        manifest=copy.deepcopy(self.manifest);manifest.update(output_directory=str(output),created_utc='2026-12-14',
            volumes=[{'file':'Angkor_PRIORITY_first_test.pdf','items':1,'bytes':12,'pages':3}])
        (exchange.PACKETS/self.packet_id/'manifest.json').write_text(json.dumps(manifest))
        (exchange.PACKETS/'latest.json').write_text(json.dumps({'packet_id':self.packet_id}))
        server=DashboardServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            with patch.object(review,'ROOT',self.root):
                self.assertTrue(exchange.packet_status()['ready'])
                with self.assertRaises(ValueError):exchange.packet_file(self.packet_id,'../seeds.json')
                connection=http.client.HTTPConnection(*server.server_address,timeout=10)
                connection.request('GET',f'/api/site-review/files/{self.packet_id}/Angkor_PRIORITY_first_test.pdf')
                response=connection.getresponse();self.assertEqual(response.status,200)
                self.assertIn('attachment',response.getheader('Content-Disposition'));self.assertEqual(response.read(),b'%PDF-fixture')
                # The download route must not shadow imports used by ordinary pages.
                connection.request('GET','/regional-terrain')
                response=connection.getresponse();self.assertEqual(response.status,200)
                self.assertIn('text/html',response.getheader('Content-Type'))
                self.assertIn(b'physical-review.js',response.read())
                connection.close()
        finally:server.shutdown();server.server_close();thread.join()
