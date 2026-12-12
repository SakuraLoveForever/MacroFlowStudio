"""Tests for multi-state red-door recognition, shortest-path gate configs, and slot persistence."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.execution import ssjj_challenge_progress as progress
from macroflow.execution.ssjj_navigation_slots import (
    ROUTE_SLOT_1, ROUTE_SLOT_2, ROUTE_SLOTS, ROUTE_SLOT_LABELS, load_route_slot, save_route_slot,
)
from macroflow.execution.ssjj_node_route import NodeRoute
from macroflow.execution.ssjj_red_door import (
    RedDoorConfig, RedDoorRecognizer, SceneDoorSnapshot, normalize_red_doors, validate_red_door,
)
from macroflow.services.actions import validate_action


class RedDoorTests(TestCase):
    room = (10, 20, 30)

    def test_door_config_validation_and_action_schema(self):
        action = {
            'type': 'ssjj_mojin_navigate',
            'map_id': 47,
            'target': [300.0, 0.0, 0.0],
            'node_target': 2,
            'route_slot': 2,
            'network_nodes': [[0.0, 0.0, 0.0], [150.0, 0.0, 0.0], [300.0, 0.0, 0.0]],
            'network_edges': [[0, 1], [1, 2]],
            'red_doors': [{
                'id': 'door-1',
                'node_index': 1,
                'position': [150.0, 0.0, 0.0],
                'aim_target': [200.0, 0.0, 60.0],
                'mode': 'auto',
                'clear_mobs_when_inactive': True,
                'use_weapon_skill': True,
                'timeout_seconds': 90.0,
            }],
        }
        self.assertEqual(validate_action(action), [])
        bad = dict(action, red_doors=[{'id': 'door-1', 'position': [0, 0, 0], 'mode': 'bogus'}])
        self.assertTrue(validate_action(bad))

    def test_recognizer_handles_inactive_active_attacking_and_broken_states(self):
        collector = progress.ChallengeProgress(Mock(), 47, self.room)
        msgs = [None, progress.ChallengeMessage(1, 10, progress.DOOR_INACTIVE, 1)]
        doors_queue = [None]
        cfg = RedDoorConfig(id='d1', position=(100, 0, 0), aim_target=(150, 0, 40), mode='auto')
        recognizer = RedDoorRecognizer(collector, read_doors=lambda _anchor: (47, doors_queue[-1]) if doors_queue[-1] else (47, ()))

        with patch.object(progress, 'read_challenge_message', side_effect=[(47, m) for m in msgs]):
            recognizer.arm(accept_current_active=True)
            obs_inactive = recognizer.observe(self.room, mobs=5, config=cfg)
        self.assertEqual(obs_inactive.state, 'inactive')
        self.assertEqual(recognizer.decide_action(cfg, obs_inactive), 'clear_mobs')

        # Active signal arrives, followed by ATTACK_GATE, then scene entity loses HP
        with patch.object(progress, 'read_challenge_message', side_effect=[
            (47, progress.ChallengeMessage(1, 11, progress.DOOR_ACTIVE, 1)),
            (47, progress.ChallengeMessage(1, 12, progress.ENEMY_WAVE, 2)),
            (47, progress.ChallengeMessage(1, 13, progress.DOOR_BREAK, 2)),
        ]):
            doors_queue[-1] = (SceneDoorSnapshot(entity_id=9, name='red_door', position=(150, 0, 40), hp=1000, max_hp=1000),)
            obs_active = recognizer.observe(self.room, mobs=0, config=cfg)
            self.assertEqual(obs_active.state, 'active')
            self.assertEqual(recognizer.decide_action(cfg, obs_active), 'attack_door')

            doors_queue[-1] = (SceneDoorSnapshot(entity_id=9, name='red_door', position=(150, 0, 40), hp=450, max_hp=1000),)
            obs_attack = recognizer.observe(self.room, mobs=0, config=cfg, attacking_now=True)
            self.assertEqual(obs_attack.state, 'attacking')
            self.assertAlmostEqual(obs_attack.hp_ratio, 0.45)

            doors_queue[-1] = ()
            obs_broken = recognizer.observe(self.room, mobs=0, config=cfg)
            self.assertEqual(obs_broken.state, 'broken')
            self.assertEqual(recognizer.decide_action(cfg, obs_broken), 'pass')

    def test_skip_and_wait_only_modes(self):
        collector = progress.ChallengeProgress(Mock(), 47, self.room)
        recognizer = RedDoorRecognizer(collector)
        with patch.object(progress, 'read_challenge_message', return_value=(47, progress.ChallengeMessage(1, 10, progress.DOOR_ACTIVE, 1))):
            recognizer.arm(accept_current_active=True)
            wait_cfg = RedDoorConfig(id='w', position=(0, 0, 0), mode='wait_only', clear_mobs_when_inactive=False)
            obs_wait = recognizer.observe(self.room, mobs=3, config=wait_cfg)
            self.assertEqual(recognizer.decide_action(wait_cfg, obs_wait), 'wait')

            skip_cfg = RedDoorConfig(id='s', position=(0, 0, 0), mode='skip')
            obs_skip = recognizer.observe(self.room, mobs=3, config=skip_cfg)
            self.assertEqual(obs_skip.state, 'skipped')
            self.assertEqual(recognizer.decide_action(skip_cfg, obs_skip), 'pass')

    def test_node_route_shortest_path_attaches_red_door_segments_and_configs(self):
        points = [(0.0, 0.0, 0.0), (100.0, 0.0, 0.0), (100.0, 250.0, 0.0), (200.0, 0.0, 0.0)]
        edges = [(0, 1), (1, 3), (0, 2), (2, 3)]  # Shorter path is 0 -> 1 -> 3 (len 200 vs 0->2->3 ~520)
        doors = normalize_red_doors([{'id': 'gate-1', 'node_index': 1, 'position': points[1], 'mode': 'auto'}], nodes=points)
        route = NodeRoute.saved(points, edges, goal=3, algorithm='dijkstra', red_doors=doors)
        def _mock_query(opts):
            if 'walkingLink' in opts:
                start, end = opts['walkingLink']
                return {'points': [list(start), list(end)], 'target': list(end)}
            return {'points': [list(opts['start']), list(opts['exits'][0])], 'target': list(opts['exits'][0])}

        query = Mock(side_effect=_mock_query)
        planned = route.plan(47, points[0], points[3], query)
        self.assertEqual(list(planned), [points[0], points[1], points[3]])
        self.assertEqual(planned.gate_segments, ((1, 2),))
        self.assertIn(points[1], planned.door_configs)

    def test_route_slot_persists_red_doors_cleanly(self):
        temp_base = Path(__file__).resolve().parents[1] / '.tmp' / 'test-red-door-slots'
        temp_base.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=temp_base) as tmp, patch.object(storage, 'BASE_DIR', Path(tmp)):
            pts = [(0.0, 0.0, 0.0), (100.0, 0.0, 0.0)]
            doors = [{'id': 'door-a', 'node_index': 1, 'position': [100.0, 0.0, 0.0], 'mode': 'attack_immediately'}]
            save_route_slot(47, 2, pts, [(0, 1)], red_doors=doors)
            loaded_pts, loaded_edges, loaded_doors = load_route_slot(47, 2, with_edges=True, with_red_doors=True)
            self.assertEqual(loaded_pts, tuple(pts))
            self.assertEqual(loaded_edges, [[0, 1]])
            self.assertEqual(len(loaded_doors), 1)
            self.assertEqual(loaded_doors[0]['mode'], 'attack_immediately')
            # Backward-compatible signature without with_red_doors still works.
            self.assertEqual(load_route_slot(47, 2, with_edges=True), (tuple(pts), [[0, 1]]))

    def test_no_mob_delay_waits_after_mobs_clear_and_resets_when_mobs_reappear(self):
        collector = progress.ChallengeProgress(Mock(), 47, self.room)
        now = [10.0]
        recognizer = RedDoorRecognizer(collector, clock=lambda: now[0])
        cfg = RedDoorConfig(id='d-delay', position=(0, 0, 0), no_mob_attack_delay_seconds=2.0)
        with patch.object(progress, 'read_challenge_message', return_value=(47, progress.ChallengeMessage(1, 10, progress.DOOR_ACTIVE, 1))):
            recognizer.arm(accept_current_active=True)
            obs_mobs = recognizer.observe(self.room, mobs=2, config=cfg)
            self.assertEqual(recognizer.decide_action(cfg, obs_mobs), 'clear_mobs')
            now[0] = 10.5
            obs_wait = recognizer.observe(self.room, mobs=0, config=cfg)
            self.assertEqual(recognizer.decide_action(cfg, obs_wait), 'wait')
            now[0] = 12.0
            # Monster reappears at +1.5s -> resets quiet timer and clears mobs again.
            obs_again = recognizer.observe(self.room, mobs=1, config=cfg)
            self.assertEqual(recognizer.decide_action(cfg, obs_again), 'clear_mobs')
            now[0] = 13.0
            obs_wait2 = recognizer.observe(self.room, mobs=0, config=cfg)
            self.assertEqual(recognizer.decide_action(cfg, obs_wait2), 'wait')
            now[0] = 15.1
            obs_ready = recognizer.observe(self.room, mobs=0, config=cfg)
            self.assertGreaterEqual(obs_ready.no_mob_elapsed, 2.0)
            self.assertEqual(recognizer.decide_action(cfg, obs_ready), 'attack_door')

    def test_two_slot_contract_has_only_route1_and_route2_without_zeustool(self):
        self.assertEqual(ROUTE_SLOTS, (ROUTE_SLOT_1, ROUTE_SLOT_2))
        self.assertEqual(ROUTE_SLOT_LABELS, {1: '路线1', 2: '路线2'})
        self.assertNotIn('ZeusTool', ROUTE_SLOT_LABELS.values())
        with self.assertRaisesRegex(ValueError, '路线1或路线2'):
            load_route_slot(47, 3)
        errors = validate_action({'type': 'ssjj_mojin_navigate', 'map_id': 47, 'route_slot': 3, 'target': [1, 2, 3]})
        self.assertTrue(any('路线1或路线2' in err for err in errors))

    def test_free_placed_red_door_intercepts_planned_route_and_gate_aims_at_door(self):
        from macroflow.execution.zeustool_native_runner import NativeBattleDriver, NativePoint

        points = [(0.0, 0.0, 0.0), (200.0, 0.0, 0.0)]
        doors = normalize_red_doors([
            {'id': 'door-free', 'position': [110.0, 35.0, 10.0], 'aim_z_offset': 75.0, 'no_mob_attack_delay_seconds': 2.5}
        ])
        self.assertIsNone(doors[0].get('node_index'))
        route = NodeRoute.saved(points, [(0, 1)], goal=1, algorithm='dijkstra', red_doors=doors)
        query = Mock(side_effect=lambda opts: {'points': [list(opts['walkingLink'][0]), list(opts['walkingLink'][1])]})
        planned = route.plan(47, points[0], points[1], query)
        self.assertEqual(list(planned), [(0.0, 0.0, 0.0), (110.0, 0.0, 0.0), (200.0, 0.0, 0.0)])
        self.assertEqual(planned.gate_segments, ((1, 2),))
        self.assertIn((110.0, 0.0, 0.0), planned.door_configs)
        cfg = planned.door_configs[(110.0, 0.0, 0.0)]

        # Verify gate() aims at the marked door position rather than just the next node.
        actor = SimpleNamespace(position=(110.0, 0.0, 0.0), on_ground=True)
        session = SimpleNamespace(map_id=47, map_room=(1, 2, 3), player=lambda: actor)
        player = SimpleNamespace(_log_event=Mock())
        driver = NativeBattleDriver(player, {})
        driver.session = session
        driver.channel = Mock()
        driver._check = lambda: False
        driver._read_progress = lambda fn: fn()
        driver._read_gate_enemies = lambda *args: SimpleNamespace(mobs=0, bosses=0)
        tracker = SimpleNamespace(
            arm=lambda **_kw: 'armed',
            observe=lambda *_a, **_kw: SimpleNamespace(state='active', sequence=1, wave=0, hp_ratio=1.0),
            decide_action=Mock(side_effect=['attack_door', 'pass']),
        )
        driver._door_tracker = lambda: tracker
        aimed = []
        runtime = SimpleNamespace(enemy_distance=300, _drain=lambda: None, index=0)
        with patch('tools.ssjj_challenge_battle._aim', side_effect=lambda *a, **kw: aimed.append(kw.get('fixed_target'))):
            driver.gate(NativePoint((110.0, 0.0, 0.0)), NativePoint((200.0, 0.0, 0.0)), runtime, door_config=cfg)
        self.assertEqual(aimed, [(110.0, 35.0, 85.0)])

    def test_marking_red_doors_clicks_free_canvas_coordinates_and_saves_on_both_slots(self):
        import os
        import subprocess
        import sys
        import textwrap

        temp_base = Path(__file__).resolve().parents[1] / '.tmp' / 'test-red-door-slots'
        temp_base.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=temp_base) as tmp:
            script = textwrap.dedent(f'''
                from pathlib import Path
                from types import SimpleNamespace
                from unittest.mock import Mock, patch
                from PySide6.QtCore import QEvent, QPointF, Qt
                from PySide6.QtGui import QImage, QMouseEvent
                from PySide6.QtWidgets import QApplication
                from macroflow.execution import ssjj_navigation_slots as presets
                from macroflow.services.actions import action_defaults
                from macroflow.ui.qt import mojin_position_editor as editor_module
                from macroflow.ui.qt.navigation_action_map import NavigationActionMapView
                from tests.helpers.qt_events import wait_for_qt

                presets._SLOT_DIR = Path({repr(tmp)})
                app = QApplication([])

                editor = editor_module.MojinPositionEditor({{**action_defaults('ssjj_mojin_navigate'), 'map_id': 47}})
                wait_for_qt(lambda: not editor._map_loading and not editor._source_graph_loading)
                buttons = [editor.route_slots.button(s).text() for s in presets.ROUTE_SLOTS]
                assert buttons == ['路线1', '路线2'], buttons
                assert editor.route_slots.button(3) is None

                editor.resize(900, 600)
                editor.show()
                QApplication.processEvents()
                view = editor.map_view
                clicked = []
                view.redDoorPointClicked.connect(lambda x, y: clicked.append((x, y)))
                editor.red_door_button.click()
                assert view._marking_red_doors
                pos = QPointF(view.viewport().rect().center())
                view.mousePressEvent(QMouseEvent(QEvent.MouseButtonPress, pos, pos, Qt.LeftButton, Qt.LeftButton, Qt.NoModifier))
                with patch.object(editor_module, 'resolve_navigation_surface', return_value=()) as surface:
                    view.mouseReleaseEvent(QMouseEvent(QEvent.MouseButtonRelease, pos, pos, Qt.LeftButton, Qt.NoButton, Qt.NoModifier))
                    wait_for_qt(lambda: not editor._looking_up)
                assert len(clicked) == 1
                assert len(editor._red_doors) == 1
                assert 'node_index' not in editor._red_doors[0]
                editor.save_selected_route()
                _, _, loaded_1 = presets.load_route_slot(47, 1, with_edges=True, with_red_doors=True)
                assert len(loaded_1) == 1 and 'node_index' not in loaded_1[0]

                # Slot 2 custom nodes + free red door save cleanly
                editor.red_door_button.setChecked(False)
                editor.route_slots.button(2).click()
                editor.edit_button.click()
                a, b = (100.0, 100.0, 10.0), (200.0, 100.0, 10.0)
                from macroflow.execution.ssjj_handpicked_network import WalkingLink
                with patch.object(editor_module, 'build_handpicked_network', return_value=((a, b), (WalkingLink(0, 1, (a, b), 100.0),))):
                    editor._append_network_node(a)
                    editor._append_network_node(b)
                    wait_for_qt(lambda: editor._network_result is not None)
                editor._add_free_red_door((150.0, 120.0, 10.0))
                editor.save_selected_route()
                pts_2, _, loaded_2 = presets.load_route_slot(47, 2, with_edges=True, with_red_doors=True)
                assert pts_2 == (a, b) and len(loaded_2) == 1
                editor.finish()
            ''')
            proc = subprocess.run(
                [sys.executable, '-X', 'utf8', '-B', '-c', script],
                cwd=Path(__file__).resolve().parents[1],
                env={**os.environ, 'QT_QPA_PLATFORM': 'offscreen'},
                capture_output=True, text=True, encoding='utf-8', timeout=25,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
