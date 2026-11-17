import json,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from hydraulics import pulse_review as view


class PulseReviewTests(unittest.TestCase):
    def test_private_report_is_allowlisted_and_bound_to_current_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);base=root/'private';report=root/'report';base.mkdir();report.mkdir()
            name='pulse_20261116T110230';run=base/'pulse_tests'/name;run.mkdir(parents=True)
            (base/'pulse_test.json').write_text(json.dumps({'id':name}));(run/'manifest.json').write_text(json.dumps({'status':'complete'}))
            (report/'review.json').write_text(json.dumps({'run_id':name,'frames':[{'file':'frame_00000.png'}]}))
            (report/'Pulse_routing_test_results.pdf').write_bytes(b'pdf');(report/'frame_00000.png').write_bytes(b'png');(report/'domain.npz').write_bytes(b'private')
            with patch.object(view,'BASE',base),patch.object(view,'REPORT',report):
                self.assertTrue(view.status()['ready']);self.assertEqual(view.derivative('frame_00000.png')[0],report/'frame_00000.png')
                for filename in ['domain.npz','../domain.npz','../../secret','frame_99999.png']:
                    with self.assertRaises(FileNotFoundError):view.derivative(filename)
                (report/'review.json').write_text(json.dumps({'run_id':'older','frames':[]}));self.assertFalse(view.status()['ready'])


if __name__=='__main__':unittest.main()
