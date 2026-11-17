import unittest
import numpy as np
from hydraulics.native_grid import gpu_available
from hydraulics.pulse_routing import RoutingPlan,simulate


def experiment(backend='cpu',duration=20.,dt=.03,rest=False):
    z=np.zeros((1,25),np.float32)
    h=np.full_like(z,.2,dtype=float) if rest else np.linspace(.25,.2,25)[None,:]
    c={'spacing_m':.5,'duration_s':duration,'dt_max_s':dt,'threads':1,'manning_n':.05,
       'routing_interval_s':.5,'snapshot_interval_s':2.,'max_steps':100000}
    boundaries=[{'id':'upstream','indices':[0],'stage_m':[[0,.2 if rest else .25],[duration,.2 if rest else .25]]},
                {'id':'outlet','indices':[24],'stage_m':[[0,.2],[duration,.2]]}]
    zones=[{'id':'channel','indices':np.arange(13)},{'id':'storage','indices':np.arange(13,25)}]
    source={'indices':[3,4],'start_s':1.1,'end_s':1.9,'mass_kg':1.}
    gauges=[{'id':'section','orientation':0,'indices':[12]}]
    p=RoutingPlan(z,c,boundaries,source,zones,gauges)
    return simulate(z,h,c,p,backend),p


class PulseRoutingTests(unittest.TestCase):
    def test_near_recording_boundary_does_not_duplicate_samples(self):
        r,_=experiment(rest=True,duration=3,dt=.099999995)
        times=np.array([x['time_s'] for x in r['records']])
        self.assertEqual(len(times),7)
        np.testing.assert_allclose(times,np.arange(0,3.1,.5),atol=1e-8)
        self.assertGreater(np.diff(times).min(),.49)

    def test_controlled_boundary_driver_matches_analytic_uniform_slope(self):
        import math
        slope=.0001;depth=.1;n=.05;z=(20-slope*np.arange(2000)[None,:]*.5).astype('float32')
        c={'spacing_m':.5,'duration_s':100,'dt_max_s':.01,'manning_n':n,'routing_interval_s':10,'snapshot_interval_s':100,'threads':1}
        boundaries=[{'indices':[i],'stage_m':[[0,float(z[0,i])+depth],[100,float(z[0,i])+depth]]} for i in [0,1999]]
        p=RoutingPlan(z,c,boundaries,{'indices':[1000],'start_s':1,'end_s':2,'mass_kg':.01},[{'indices':np.arange(2000)}],[{'indices':[1000],'orientation':0}])
        r=simulate(z,np.full(z.shape,depth),c,p)
        equilibrium=depth**(5/3)*math.sqrt(slope)/n;tau=equilibrium/(9.80665*depth*slope)
        expected=equilibrium*math.tanh(100/tau)
        self.assertAlmostEqual(float(r['qx'][0,950:1050].mean())/expected,1.,places=4)

    def test_partial_dry_source_receives_exact_mass_in_wet_water_only(self):
        z=np.array([[0.,0.,.3,0.,0.]],np.float32);h=np.array([[.1,.1,0,.1,.1]])
        c={'spacing_m':.5,'duration_s':1,'routing_interval_s':.25,'snapshot_interval_s':.5,'threads':1}
        p=RoutingPlan(z,c,[{'indices':[0,4],'stage_m':[[0,.1],[1,.1]]}],{'indices':[1,2],'start_s':.2,'end_s':.4,'mass_kg':1},[{'indices':np.arange(5)}],[{'indices':[1],'orientation':0}])
        r=simulate(z,h,c,p)
        self.assertAlmostEqual(r['tracer_budget']['final_kg'],1.,places=12)
        self.assertEqual(r['mass_per_area'][0,2],0.)

    def test_known_mass_pulse_at_rest_and_exact_recording_times(self):
        r,p=experiment(rest=True,duration=3)
        self.assertAlmostEqual(r['tracer_budget']['injected_kg'],1.,places=12)
        self.assertAlmostEqual(r['tracer_budget']['final_kg'],1.,places=12)
        self.assertAlmostEqual(r['tracer_budget']['boundary_out_kg'],0.,places=12)
        np.testing.assert_allclose(r['depth'],.2,atol=1e-12)
        np.testing.assert_allclose([x['time_s'] for x in r['records']],np.arange(0,3.1,.5))

    def test_open_outlet_conserves_pulse_and_storage_control_volume(self):
        r,p=experiment(duration=60)
        self.assertLess(abs(r['water_budget']['residual_m3']),1e-10)
        self.assertLess(abs(r['tracer_budget']['residual_kg']),1e-10)
        self.assertGreater(r['tracer_budget']['boundary_out_kg'],.1)
        self.assertLessEqual(r['tracer_budget']['boundary_out_kg'],1.+1e-10)
        last=r['records'][-1];first=r['records'][0]
        incoming=np.array(last['gauge_cumulative'])[0]
        outlet=np.array(last['boundary_cumulative'])[1]
        change=np.array(last['zone_water_and_tracer'])[1]-np.array(first['zone_water_and_tracer'])[1]
        np.testing.assert_allclose(change,[incoming[0]-incoming[1]+outlet[0]-outlet[1],incoming[2]-incoming[3]-outlet[3]],atol=1e-10)

    def test_smaller_timestep_preserves_recovered_mass_and_hydrograph(self):
        a,_=experiment(duration=30,dt=.02);b,_=experiment(duration=30,dt=.01)
        self.assertLess(abs(a['tracer_budget']['boundary_out_kg']-b['tracer_budget']['boundary_out_kg']),.02)
        np.testing.assert_allclose(a['depth'],b['depth'],rtol=.003,atol=1e-5)

    def test_dry_source_is_rejected(self):
        z=np.zeros((1,5),np.float32);c={'spacing_m':.5,'duration_s':2,'routing_interval_s':.5,'snapshot_interval_s':1,'threads':1}
        p=RoutingPlan(z,c,[{'indices':[0,4],'stage_m':[[0,0],[2,0]]}],{'indices':[2],'start_s':0,'end_s':1,'mass_kg':1},[{'indices':np.arange(5)}],[{'indices':[1],'orientation':0}])
        with self.assertRaisesRegex(ValueError,'dry'):simulate(z,np.zeros_like(z),c,p)


@unittest.skipUnless(gpu_available(),'Requires allocated A100')
class PulseGpuTests(unittest.TestCase):
    def test_pulse_boundary_and_cumulative_flux_cpu_gpu_parity(self):
        a,_=experiment(duration=5);b,_=experiment(backend='gpu',duration=5)
        for key in ('depth','mass_per_area','qx','qy'):
            np.testing.assert_allclose(a[key],b[key],rtol=1e-8,atol=1e-10)
        for key in ('boundary_cumulative','gauge_cumulative','zone_water_and_tracer','point_stage_m'):
            np.testing.assert_allclose([r[key] for r in a['records']],[r[key] for r in b['records']],rtol=1e-8,atol=1e-10)
        self.assertLess(abs(b['tracer_budget']['residual_kg']),1e-10)


if __name__=='__main__':unittest.main()
