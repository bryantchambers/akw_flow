"""Regression checks for forcing discontinuities, catchment routing and restart."""
import json
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np

from hydraulics.monsoon_catchment import catchment_balance, contributing_cells, drainage
from hydraulics.monsoon_forcing import Forcing, Interval, controlled_forcing, legacy_forcing, rain_events


START = '2000-01-01T00:00:00Z'


class ForcingTests(unittest.TestCase):
    def test_matched_matrix_and_exact_storm_end(self):
        with tempfile.TemporaryDirectory() as work:
            path = Path(work) / 'forcing.csv'
            for hours in (1, 24):
                original = controlled_forcing(hours)
                original.write(path)
                replay = Forcing.read(path)
                self.assertEqual(replay.intervals, original.intervals)
                self.assertEqual(replay.rain_total_mm, 60)
                self.assertEqual(replay.at(hours * 3600 - 1).rain_mm_h, 60 / hours)
                self.assertEqual(replay.at(hours * 3600).rain_mm_h, 0)
                self.assertEqual(replay.duration - hours * 3600, 72 * 3600)

    def test_gaps_and_invalid_input(self):
        for intervals in ([Interval(0, 60), Interval(61, 90)],
                          [Interval(0, 60, rain_mm_h=-1)],
                          [Interval(0, 60, tailwater_sw_m=float('nan'))]):
            with self.assertRaises(ValueError):
                Forcing(START, intervals)

    def test_legacy_triangle(self):
        forcing = legacy_forcing(dict(storm_duration_h=1, recession_duration_h=23, evaporation_mm_day=4),
                                 dict(rain_mm_hr=30, inlet_peak_m3_s=.3))
        total = sum(b.inflow((b.start + b.end) / 2) * (b.end - b.start) for b in forcing.intervals)
        self.assertAlmostEqual(total, 540)
        self.assertEqual(forcing.rain_total_mm, 30)

    def test_event_dry_gap(self):
        rain = [4, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0, 1]
        self.assertEqual([x['depth_mm'] for x in rain_events(rain, 60, 3)], [4, 2, 1])
        self.assertEqual([x['depth_mm'] for x in rain_events(rain, 60, 6)], [6, 1])
        self.assertEqual([x['depth_mm'] for x in rain_events(rain, 60, 12)], [7])
        self.assertEqual(rain_events([2, 3], 30, 6)[0]['peak_1h_mm'], 5)


class CatchmentTests(unittest.TestCase):
    def test_dem_directions_are_acyclic_and_draining_area_matches_mask(self):
        dem = np.array([[8, 8, 8, 8, 8], [8, 7, 7, 7, 8], [8, 6, 1, 6, 8],
                        [8, 5, 5, 5, 8], [8, 8, 2, 8, 8]], dtype=float)
        _, receiver, order, area = drainage(dem, 10)
        rank = {node: i for i, node in enumerate(order)}
        self.assertTrue(all(j < 0 or rank[j] < rank[i] for i, j in enumerate(receiver)))
        outlet = np.ravel_multi_index((4, 2), dem.shape)
        mask = contributing_cells(receiver, order, outlet, dem.shape)
        self.assertGreater(mask.sum(), 4)
        self.assertEqual(mask.sum() * 100, area[4, 2])

    def test_catchment_carries_water_through_the_gap(self):
        rain = [0, 30, 0, 0, 0]
        dry, budget = catchment_balance(rain, 100000, initial_fraction=0)
        wet, _ = catchment_balance(rain, 100000, initial_fraction=1)
        self.assertGreater(dry[-1]['inflow_m3_s'], 0)
        self.assertGreater(wet[1]['inflow_m3_s'], dry[1]['inflow_m3_s'])
        self.assertAlmostEqual(budget['residual_mm'], 0)


@unittest.skipUnless(os.environ.get('NUMBA_ENABLE_CUDASIM') == '1', 'Run with CUDA simulator enabled')
class SolverRestartTests(unittest.TestCase):
    def test_surface_and_both_tag_budgets_survive_restart(self):
        from hydraulics.monsoon_gpu import simulate

        terrain = np.array([[2., 2.], [1.9, 1.9]])
        moat = np.array([[True, False], [False, False]])
        domain = dict(terrain=terrain, initial_depth=np.array([[.15, 0.], [0., 0.]]),
                      moat=moat, mapped_water=moat, inlet=moat, crest=moat,
                      outlet_width=np.array([[0., 0.], [-1., 1.]]))
        config = dict(spacing_m=2., soil_capacity_mm=100, soil_drainage_hours=72,
                      checkpoint_hours=1/3600, max_step_s=1., cfl=.5, manning_n=.035,
                      land_infiltration_mm_hr=1, mapped_water_seepage_mm_hr=.1, outfall_coefficient=1.5,
                      wet_depth_m=.01, shallow_depth_m=.3, slow_velocity_m_s=.02)
        forcing = Forcing(START, [Interval(0, 1, 60, .01, tailwater_sw_m=2.5),
                                  Interval(1, 2, tailwater_sw_m=2.5)])
        case = dict(id='test', initial_soil_fraction=.3, event_end_s=1,
                    inlet_tag_start_s=0, inlet_tag_end_s=1)
        saves = {}
        snapshot = lambda *args: None
        checkpoint = lambda state, fields: saves.setdefault(state['time_s'], (fields, state))
        expected, budget = simulate(domain, config, case, forcing, snapshot, checkpoint)
        wire_state = json.loads(json.dumps(saves[1][1]))
        resumed, recovered = simulate(domain, config, case, forcing, snapshot, lambda *args: None,
                                      (saves[1][0], wire_state))
        for band in expected:
            np.testing.assert_array_equal(expected[band], resumed[band])
        for account in ('water_m3', 'soil_m3', 'tagged_m3'):
            self.assertEqual(budget[account], recovered[account])
        self.assertAlmostEqual(budget['tagged_m3']['inlet_tag']['release'], .01)
        self.assertGreater(budget['tagged_m3']['moat_tag']['release'], 0)
        self.assertEqual(budget['water_m3']['southwest_outfall'], 0)
