import unittest
import numpy as np
from hydraulics.connectivity import (spill_levels, shortest_face_path,
                                    face_depths, face_reachable, shortest_edge_path)


class ConnectivityTests(unittest.TestCase):
    def test_spill_avoids_high_direct_barrier(self):
        z = np.array([[0., 8., 0.], [2., 2., 2.]])
        levels = spill_levels(z, [0])
        self.assertEqual(levels[0, 2], 2.)
        target = np.zeros_like(z, bool); target[0, 2] = True
        path = shortest_face_path(z <= 2, [0], target)
        self.assertEqual(len(path), 5)
        self.assertTrue(np.all(z.ravel()[path] <= 2))

    def test_diagonal_contact_is_not_a_face_connection(self):
        allowed = np.eye(2, dtype=bool)
        self.assertTrue(np.isinf(spill_levels(np.zeros((2, 2)), [0], allowed)[1, 1]))
        self.assertEqual(len(shortest_face_path(allowed, [0], allowed & ~np.array([[True, False], [False, False]]))), 0)

    def test_negative_deficits_and_multiple_sources(self):
        levels = spill_levels(np.array([[-2., -.3, -1.]]), [0, 2])
        self.assertAlmostEqual(levels[0, 1], -.3)

    def test_nodata_and_row_wrap_are_barriers(self):
        z = np.array([[0., np.nan, 0.], [np.nan, np.nan, 0.]])
        levels = spill_levels(z, [0])
        self.assertTrue(np.isinf(levels[1, 2]))
        with self.assertRaises(ValueError):
            spill_levels(z, [6])

    def test_wet_cells_can_have_dry_shared_face(self):
        z = np.array([[0., 2.]])
        h = np.array([[1., 0.]])
        east, south = face_depths(z, h)
        self.assertEqual(east[0, 0], 0.)
        self.assertFalse(face_reachable(east > 1e-6, south > 1e-6, [0])[0, 1])
        east, south = face_depths(z, np.array([[2.1, 0.]]))
        self.assertTrue(face_reachable(east > 1e-6, south > 1e-6, [0])[0, 1])

    def test_direction_and_reverse_direction(self):
        east = np.ones((2, 2), bool)
        south = np.zeros((1, 3), bool)
        west = np.zeros_like(east)
        target = np.zeros((2, 3), bool); target[0, 2] = True
        np.testing.assert_array_equal(shortest_edge_path(east, south, [0], target, west=west, north=south), [0, 1, 2])
        reached = face_reachable(east, south, [2], west=west, north=south)
        self.assertEqual(reached.sum(), 1)
        target[:] = False; target[0, 0] = True
        np.testing.assert_array_equal(shortest_edge_path(west, south, [2], target, west=east, north=south), [2, 1, 0])

    def test_one_cell_and_invalid_shapes_or_indices(self):
        self.assertTrue(face_reachable(np.zeros((1, 0)), np.zeros((0, 1)), [0])[0, 0])
        for seeds in [[], [0.5], [[0]], [-1], [2]]:
            with self.assertRaises(ValueError): spill_levels(np.zeros((1, 2)), seeds)
        with self.assertRaises(ValueError): face_reachable(np.ones((2, 2)), np.ones((2, 2)), [0])
        with self.assertRaises(ValueError): face_depths(np.zeros((1, 2)), np.array([[0., -1.]]))

    def test_nodata_and_duplicates_in_face_graph(self):
        z = np.array([[0., np.nan, 0.], [0., 0., 0.]])
        east, south = face_depths(z, np.ones_like(z))
        reached = face_reachable(east > 1e-6, south > 1e-6, [0, 0])
        self.assertEqual(reached.sum(), 5)
        self.assertFalse(reached[0, 1])
        target = np.zeros_like(z, bool); target[0, 2] = True
        path = shortest_edge_path(east > 1e-6, south > 1e-6, [0], target)
        self.assertEqual(len(path), 5)
