import unittest
import numpy as np
from hydraulics.tracer_response import interval_response


def fixture():
    return {'records':[
        {'time_s':0,'injected_mass_kg':0,'gauge_cumulative':[[0,0,0,0],[0,0,0,0]],'boundary_cumulative':[[0,0,0,0]]},
        {'time_s':2,'injected_mass_kg':1,'gauge_cumulative':[[2,1,.4,.3],[0,0,0,0]],'boundary_cumulative':[[0,1,0,.2]]}]}


class TracerResponseTests(unittest.TestCase):
    def test_concentration_uses_gross_directional_flux_not_net_flow(self):
        r=interval_response(fixture())
        self.assertAlmostEqual(r['gauge_forward_concentration_kg_m3'][0,0],.2)
        self.assertAlmostEqual(r['gauge_reverse_concentration_kg_m3'][0,0],.3)
        self.assertAlmostEqual(r['gauge_forward_mass_kg_s'][0,0],.2)

    def test_zero_flow_concentration_is_undefined_not_zero(self):
        r=interval_response(fixture());self.assertTrue(np.isnan(r['gauge_forward_concentration_kg_m3'][0,1]))

    def test_incomplete_recovery_is_not_rescaled_to_full_recovery(self):
        r=interval_response(fixture())
        self.assertAlmostEqual(float((r['normalized_exit_rate_per_s']*r['dt_s']).sum()),.2)
        self.assertAlmostEqual(r['exit_recovery_fraction'][-1],.2)
        self.assertAlmostEqual(float((r['input_mass_rate_kg_s']*r['dt_s']).sum()),1.)

    def test_duplicate_observation_times_are_rejected(self):
        d=fixture();d['records'][1]['time_s']=0
        with self.assertRaises(ValueError):interval_response(d)


if __name__=='__main__':unittest.main()
