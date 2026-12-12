from unittest import TestCase
from unittest.mock import patch

from macroflow.execution import ssjj_navigation_maps as maps


class NavigationMapTests(TestCase):
    def test_map_47_uses_native_margins_and_projects_world_coordinates(self):
        chart = maps.load_navigation_map(47)
        self.assertEqual(chart.size, (700, 550))
        self.assertEqual(chart.unproject((0, 12)), (chart.world_min[0], chart.world_max[1]))
        self.assertIsNone(chart.unproject((696, 12)))
        self.assertAlmostEqual(chart.unproject(chart.project((4700, 4000, 968)))[0], 4700)
        self.assertAlmostEqual(chart.unproject(chart.project((4700, 4000, 968)))[1], 4000)

    def test_minimap_loads_projection_and_image_with_one_validated_resource_read(self):
        with patch.object(maps, 'navigation_resources', wraps=maps.navigation_resources) as resources:
            chart, image = maps.load_navigation_minimap(62)
        resources.assert_called_once_with(62, require_mesh=False)
        self.assertEqual(chart, maps.load_navigation_map(62))
        self.assertEqual(image, maps.read_navigation_map_image(62))

    def test_map_47_passes_exact_xy_to_the_offline_worker_and_releases_it(self):
        candidates = [[4700, 4000, 439.42], [4700, 4000, 967.74]]
        with (patch.object(maps, 'which', return_value='node'),
              patch.object(maps.Path, 'is_file', return_value=True),
              patch.object(maps.Path, 'is_dir', return_value=True),
              patch('macroflow.execution.ssjj_rift_navigation._NavmeshWorker') as worker):
            worker.return_value.request.return_value = {'candidates': candidates}
            self.assertEqual(maps.resolve_navigation_surface(47, (4700, 4000)), tuple(map(tuple, candidates)))
            request = worker.return_value.request.call_args.args[0]
            self.assertEqual(request['routePoint'], (4700, 4000))
            self.assertEqual(request['heightRange'], (0, 1819.2750244140625))
            self.assertTrue(request['geometryFolder'].endswith(str(maps.ZOMBIE_GEOMETRY_PATH)))
            worker.return_value.close.assert_called_once_with()

    def test_map_109000_reuses_its_existing_surface_lookup(self):
        candidates = ((9139, 7019, 746.55),)
        with patch.object(maps, 'resolve_mojin_surface', return_value=candidates) as resolve:
            self.assertEqual(maps.resolve_navigation_surface(109000, (9139, 7019)), candidates)
        resolve.assert_called_once_with((9139, 7019))
