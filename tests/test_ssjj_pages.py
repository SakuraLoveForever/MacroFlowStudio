"""Headless contracts for native lobby page state and bounded navigation."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from unittest.mock import patch
import struct

from macroflow.execution.ssjj_pages import (
    SceneChanged, SceneState, identify_page, slot_layout, route_step,
)
from macroflow.execution.air_lobby_memory import AirMemoryError, AirObjects, discover
from macroflow.execution.ssjj_pages import LobbyPages, load_profile
from macroflow.execution.ssjj_page_navigation import PageNavigator, MenuTarget, fgui_center


class FakeMemory:
    def __init__(self):
        self.blocks = {}
        self.check = Mock()
    def put(self, address, data):
        for index, byte in enumerate(data):
            self.blocks[address+index] = byte
    def read(self, address, count):
        try:
            return bytes(self.blocks[address+index] for index in range(count))
        except KeyError:
            raise AirMemoryError('invalid test address') from None
    def u32(self, address):
        return struct.unpack('<I',self.read(address,4))[0]
    def u16(self, address):
        return struct.unpack('<H',self.read(address,2))[0]
    def native_pointer(self, address):
        return 0x50000000 <= address < 0x50100000


def bare_objects(memory):
    objects = AirObjects.__new__(AirObjects)
    objects.m = memory
    return objects


class NativePageTests(unittest.TestCase):
    def state(self, **values):
        fields = dict(mode='rpg_mode', view='RpgView', mediator='RpgMediator',
                      scene='RpgMapLobby', submap=None, overlays=(), switch_limited=False)
        fields.update(values)
        return SceneState(**fields)

    def test_popup_takes_priority_over_underlying_hall(self):
        state = self.state(mode='hall_mode', view='HallModePanel', mediator='HallModeMediator',
                           scene=None, overlays=('ActivityPanel',))
        self.assertEqual(identify_page(state), 'popup:ActivityPanel')
        self.assertEqual(route_step(state, 'mainline'), 'close_activity')

    def test_unknown_popup_is_not_automatically_closed(self):
        with self.assertRaisesRegex(SceneChanged, '弹窗'):
            route_step(self.state(overlays=('PurchaseConfirmPanel',)), 'mainline')

    def test_multiple_activity_popups_are_not_silently_skipped(self):
        with self.assertRaises(SceneChanged):
            route_step(self.state(overlays=('ActivityPanel','PurchaseConfirmPanel')), 'mainline')

    def test_mainline_is_not_selector_or_a_sent_mode_flag(self):
        self.assertEqual(identify_page(self.state(scene='RpgMainLineSelect')), 'mainline_select')
        self.assertEqual(identify_page(self.state(scene='RpgMainLineScene')), 'mainline')
        transitioning = self.state(view='HallModePanel', mediator='HallModeMediator',scene=None)
        self.assertEqual(identify_page(transitioning), 'transition')
        with self.assertRaises(SceneChanged):
            route_step(transitioning,'mainline')

    def test_map_container_with_open_chapter_is_not_battle_menu(self):
        state = self.state(submap='RpgMainMap')
        self.assertNotEqual(identify_page(state), 'battle')
        with self.assertRaises(SceneChanged):
            route_step(state,'mainline')

    def test_verified_route_has_distinct_steps_and_is_idempotent(self):
        hall = self.state(mode='hall_mode',view='HallModePanel',mediator='HallModeMediator',scene=None)
        for state, expected in ((hall,'enter_adventure'),
                                (self.state(scene='NewPlayerFastScene'),'guide_back'),
                                (self.state(),'open_mainline'),
                                (self.state(scene='RpgMainLineSelect'),'select_mainline'),
                                (self.state(scene='RpgMainLineScene'),None)):
            with self.subTest(expected=expected):
                self.assertEqual(route_step(state,'mainline'),expected)

    def test_no_start_join_buy_claim_or_unknown_destination(self):
        for target in ('startGame','领取','buy','UI_UNKNOWN'):
            with self.subTest(target=target), self.assertRaises(ValueError):
                route_step(self.state(),target)

    def test_mainline_return_uses_explicit_back_route(self):
        self.assertEqual(route_step(self.state(scene='RpgMainLineScene'),'battle'),'mainline_back')

    def test_camp_and_team_camp_routes_use_safe_battle_hub(self):
        self.assertEqual(route_step(self.state(),'camp'),'tab_camp')
        self.assertEqual(route_step(self.state(scene='RpgCamp'),'battle'),'tab_battle')
        self.assertEqual(route_step(self.state(scene='RpgCamp'),'team_camp'),'tab_team_camp')
        self.assertEqual(route_step(self.state(scene='RpgMainLineScene'),'camp'),'mainline_back')
        self.assertIsNone(route_step(self.state(scene='RpgCamp'),'camp'))

    def test_mainline_return_refuses_unloaded_or_joined_team_proxy(self):
        nav,pages,_io=self.navigator()
        pages.rpg_objects.return_value=(1,2)
        for proxy,team in ((0,0),(3,4)):
            with self.subTest(proxy=proxy,team=team):
                pages.objects.object_field.side_effect=lambda obj,name: proxy if name=='_rpgRoomProxy' else team
                pages.objects.type_name.return_value='RpgChannelProxy'
                with self.assertRaises(SceneChanged):
                    PageNavigator._target(nav,'mainline_back')

    def test_switch_limited_is_a_stop_not_an_input_fallback(self):
        with self.assertRaises(SceneChanged):
            route_step(self.state(switch_limited=True),'mainline')

    def test_rpg_registered_scene_keeps_its_native_identity(self):
        self.assertEqual(identify_page(self.state(scene='UnverifiedRpgScene')), 'rpg:UnverifiedRpgScene')
        with self.assertRaises(SceneChanged):
            route_step(self.state(scene='UnverifiedRpgScene'),'mainline')

    def test_forever_land_root_and_nested_map_do_not_masquerade_as_battle_hub(self):
        state=self.state(scene='ForeverLandScene')
        self.assertEqual(identify_page(state),'forever_land')
        self.assertEqual(route_step(state,'battle'),'forever_back')
        self.assertEqual(identify_page(self.state(submap='ForeverLandScene')),'map:ForeverLandScene')

    def test_two_registered_ids_sharing_a_class_are_not_reported_as_one_confirmed_id(self):
        pages=LobbyPages.__new__(LobbyPages)
        pages.memory=SimpleNamespace(identity=(123,456))
        pages.profile=load_profile()
        pages.observe=Mock(return_value=self.state(scene='RpgDragoonSystemView'))
        result=pages.snapshot()
        self.assertIsNone(result['ui_id'])
        self.assertEqual(set(result['ui_id_candidates']),{'UI_XPSKILL','UI_DRAGOON_SYSTEM'})

    def test_slot_layout_groups_primitives_pointers_then_aligned_doubles(self):
        rows = [('text','String'),('enabled','Boolean'),('object','Object'),('number','Number'),('index','int')]
        result = slot_layout(rows,start=16,total=48)
        self.assertEqual({key:value[1] for key,value in result.items()},
                         {'text':24,'enabled':16,'object':28,'number':32,'index':20})

    def test_layout_rejects_bad_size_duplicate_names_and_unknown_primitives(self):
        for rows,start,total in (([('x','Number')],16,20),([('x','int'),('x','int')],16,24),
                                  ([('x','float')],16,24),([('x','int')],-4,24)):
            with self.subTest(rows=rows,start=start,total=total), self.assertRaises(ValueError):
                slot_layout(rows,start=start,total=total)

    def test_native_reader_has_no_frida_gui_or_network_sender(self):
        root=Path(__file__).resolve().parents[1]
        for relative in ('src/macroflow/execution/air_lobby_memory.py','src/macroflow/execution/ssjj_pages.py'):
            text=(root/relative).read_text(encoding='utf-8')
            ast.parse(text)
            for forbidden in ('import frida','QApplication(', 'WriteProcessMemory','SendInput(', 'encode_rpc(', 'socket.socket('):
                self.assertNotIn(forbidden,text)

    def test_runtime_profile_has_exact_fingerprints_and_registered_not_invented_ids(self):
        profile=load_profile()
        self.assertEqual(profile['abc_sha256'],'949b254940c4e25d2ea01c72351a4254d3017d23d03e5e37dc303f4d7a85c3ec')
        self.assertEqual(len(profile['scenes']),43)
        ids={row['id']:row for row in profile['scenes']}
        self.assertTrue(ids['UI_RPG_MAIN_LINE']['class'].endswith(':RpgMainLineScene'))
        self.assertTrue(ids['UI_MAP']['class'].endswith(':RpgMapLobby'))
        self.assertEqual(len(ids),len(profile['scenes']))
        self.assertNotIn('code_hex',json.dumps(profile))

    def test_catalog_includes_non_rpg_root_types_without_claiming_navigation(self):
        roots=load_profile()['roots']
        self.assertEqual(len(roots),17)
        self.assertIn('lobby.view.NewShop:NewShopPanel',{row['class'] for row in roots})
        self.assertIn('lobby.view.storage.newui:NewStorageSubView',{row['class'] for row in roots})
        self.assertTrue(all(row['method']==9217 and row['offset']>=0 for row in roots))

    def test_root_registry_extracts_only_complete_type_checks_and_deduplicates(self):
        import importlib.util
        path=Path(__file__).resolve().parents[1]/'tools/ssjj_pages_profile.py'
        import sys
        with patch.object(sys,'path',[str(path.parent),*sys.path]):
            spec=importlib.util.spec_from_file_location('profile_builder_test',path)
            builder=importlib.util.module_from_spec(spec)
            spec.loader.exec_module(builder)
        block={'names':['','ns:Hall','ns:Rpg'], 'methods':[
            {'owners':['lobby.view.main:MainMediator.addChildSceneView'],
             'code_hex':'d16001b3d16002b3d16001b3d1600200'}]}
        self.assertEqual([row['class'] for row in builder.root_registry(block)],['ns:Hall','ns:Rpg'])

    def test_native_unicode_string_and_overlong_or_non_native_string(self):
        m=FakeMemory()
        m.put(0x20000,struct.pack('<6I',0x50000010,2,0x30000,0,2,0x11))
        m.put(0x30000,'战场'.encode('utf-16-le'))
        o=bare_objects(m)
        self.assertEqual(o.string(0x20000),'战场')
        m.put(0x20010,struct.pack('<I',301))
        with self.assertRaises(AirMemoryError):
            o.string(0x20000)
        m.put(0x20000,struct.pack('<I',0x60000000))
        with self.assertRaises(AirMemoryError):
            o.string(0x20000)

    def test_dependent_string_reads_master_and_rejects_recursive_master(self):
        m=FakeMemory()
        m.put(0x20000,struct.pack('<6I',0x50000010,2,0x30000,0,4,0x10))
        m.put(0x30000,b'hall')
        m.put(0x40000,struct.pack('<6I',0x50000010,2,1,0x20000,3,0x14))
        o=bare_objects(m)
        self.assertEqual(o.string(0x40000),'all')
        m.put(0x20014,struct.pack('<I',0x14))
        with self.assertRaises(AirMemoryError):
            o.string(0x40000)

    def test_arrays_reject_sparse_mixed_and_growing_stacks(self):
        m=FakeMemory()
        m.put(0x20010,struct.pack('<4I',0x30000,0,2,2))
        m.put(0x30004,struct.pack('<3I',2,0x40001,0x50001))
        o=bare_objects(m)
        o.type_name=Mock(return_value='Array')
        self.assertEqual(o.object_array(0x20000),[0x40000,0x50000])
        m.put(0x3000c,struct.pack('<I',6))
        with self.assertRaises(AirMemoryError):
            o.object_array(0x20000)
        m.put(0x20014,struct.pack('<I',1))
        with self.assertRaises(AirMemoryError):
            o.object_array(0x20000)

    def test_collection_budget_blocks_before_large_read(self):
        o=bare_objects(Mock())
        with self.assertRaises(AirMemoryError):
            o._elements(0x20000,1001,limit=1000)
        o.m.read.assert_not_called()

    def test_changed_root_identity_cannot_be_hidden_by_equal_page_names(self):
        pages=LobbyPages.__new__(LobbyPages)
        pages.memory=Mock()
        state=self.state()
        pages._sample=Mock(side_effect=[(state,(1,2,())),(state,(1,3,()))])
        with self.assertRaises(SceneChanged):
            pages.observe()

    def test_observe_does_not_run_discovery_scans(self):
        pages=LobbyPages.__new__(LobbyPages)
        pages.memory=Mock()
        pages._sample=Mock(return_value=(self.state(),(1,2,())))
        self.assertEqual(pages.observe(),self.state())
        pages.memory.find.assert_not_called()

    def test_fgui_bound_parent_rotation_and_visibility_are_required(self):
        o=Mock()
        o.object_field.return_value=10
        fields={'_scaleX':1,'_scaleY':1,'_pivotX':0,'_pivotY':0,'_rotation':0,
                '_visible':1,'_internalVisible':1,'_x':10,'_y':20,'_width':100,'_height':40}
        o.field.side_effect=lambda _obj,key:fields[key]
        self.assertEqual(fgui_center(o,10,20,anchor=(288,65)).point,(358,125))
        fields['_rotation']=10
        with self.assertRaises(SceneChanged):
            fgui_center(o,10,20,anchor=(288,65))
        fields['_rotation']=0
        fields['_width']=float('nan')
        with self.assertRaises(SceneChanged):
            fgui_center(o,10,20,anchor=(288,65))

    def navigator(self):
        pages,stop,io=Mock(),Mock(),Mock()
        stop.is_set.return_value=False
        pages.memory.identity=(123,456)
        nav=PageNavigator(pages,stop,io=io)
        nav._target=Mock(return_value=MenuTarget((378,560),(1,2),'test'))
        return nav,pages,io

    def test_changed_scope_after_ocr_never_clicks(self):
        nav,pages,io=self.navigator()
        state=self.state()
        pages.observe_bound.side_effect=[(state,(1,2)),(state,(1,3))]
        with self.assertRaises(SceneChanged):
            nav.navigate('mainline')
        io.click.assert_not_called()

    def test_changed_control_after_ocr_never_clicks(self):
        nav,pages,io=self.navigator()
        pages.observe_bound.return_value=(self.state(),(1,2))
        nav._target.side_effect=[MenuTarget((378,560),(1,2),'a'),MenuTarget((378,560),(1,3),'a')]
        with self.assertRaises(SceneChanged):
            nav.navigate('mainline')
        io.click.assert_not_called()

    def test_uncertain_dispatch_is_not_retried(self):
        nav,pages,io=self.navigator()
        pages.observe_bound.return_value=(self.state(),(1,2))
        io.click.side_effect=TimeoutError('uncertain')
        with self.assertRaises(TimeoutError):
            nav.navigate('mainline')
        self.assertEqual(io.click.call_count,1)

    def test_timeout_is_not_reported_as_arrival_and_not_retried(self):
        nav,pages,io=self.navigator()
        pages.observe_bound.return_value=(self.state(),(1,2))
        nav._wait_change=Mock(side_effect=SceneChanged('not arrived'))
        with self.assertRaises(SceneChanged):
            nav.navigate('mainline')
        self.assertEqual(io.click.call_count,1)
        pages.snapshot.assert_not_called()

    def test_request_flag_change_does_not_complete_a_page_transition(self):
        nav,pages,_io=self.navigator()
        before=self.state(scene='NewPlayerFastScene',requested_ui='UI_NEW_PLAYER_FAST')
        pending=self.state(scene='NewPlayerFastScene',requested_ui='UI_MAP')
        after=self.state(requested_ui='UI_MAP')
        pages.observe.side_effect=[pending,pending,after,after]
        result=nav._wait_change(before,timeout=1,step='guide_back')
        self.assertEqual(result,after)
        self.assertEqual(pages.observe.call_count,4)

    def test_already_arrived_has_no_capture_input_or_surface_lookup(self):
        nav,pages,io=self.navigator()
        pages.observe_bound.return_value=(self.state(scene='RpgMainLineScene'),(1,2))
        nav.navigate('mainline')
        nav._target.assert_not_called()
        io.surface.assert_not_called()
        io.click.assert_not_called()

    def test_battle_gate_also_runs_for_already_arrived_underlying_lobby(self):
        nav,pages,io=self.navigator()
        pages.observe_bound.return_value=(self.state(scene='RpgMainLineScene'),(1,2))
        io.check.side_effect=SceneChanged('战斗客户端仍在运行')
        with self.assertRaises(SceneChanged):
            nav.navigate('mainline')
        pages.snapshot.assert_not_called()
        io.click.assert_not_called()

    def test_arrival_rechecks_binding_before_reporting_success(self):
        nav,pages,io=self.navigator()
        state=self.state(scene='RpgMainLineScene')
        pages.observe_bound.side_effect=[(state,(1,2)),(state,(1,3))]
        with self.assertRaises(SceneChanged):
            nav.navigate('mainline')
        io.click.assert_not_called()

    def test_pause_checkpoint_runs_again_after_capture_and_can_cancel_input(self):
        nav,pages,io=self.navigator()
        pages.observe_bound.return_value=(self.state(),(1,2))
        nav.checkpoint=Mock(side_effect=[0,InterruptedError('paused then stopped')])
        with self.assertRaises(InterruptedError):
            nav.navigate('mainline')
        self.assertEqual(nav.checkpoint.call_count,2)
        io.click.assert_not_called()

    def test_native_route_dispatch_reuses_existing_lobby_action(self):
        from macroflow.execution.ssjj_lobby_modules import run_lobby_module_action
        player=Mock()
        with patch('macroflow.execution.ssjj_page_navigation.run_page_action',return_value={'ok':True}) as run:
            self.assertEqual(run_lobby_module_action(player,{'lobby_module':'adventure_mainline'}),{'ok':True})
        run.assert_called_once_with(player,'mainline')

    def test_private_action_without_bound_desktop_never_connects(self):
        from macroflow.execution.ssjj_page_navigation import run_page_action
        with (patch('macroflow.execution.private_execution.current_workspace',return_value=None),
              patch('macroflow.execution.private_execution.is_private_execution',return_value=True),
              patch('macroflow.execution.ssjj_pages.LobbyPages.connect') as connect):
            with self.assertRaisesRegex(SceneChanged,'绑定桌面'):
                run_page_action(Mock(),'mainline')
        connect.assert_not_called()

    def test_action_log_error_closes_audit_before_discovery(self):
        from macroflow.execution.ssjj_page_navigation import run_page_action
        player=Mock()
        player._log_event.side_effect=RuntimeError('log sink failed')
        with (patch('macroflow.execution.private_execution.current_workspace',return_value=None),
              patch('macroflow.execution.private_execution.is_private_execution',return_value=False),
              patch('macroflow.cli_game_pages.PageAudit') as audit,
              patch('macroflow.execution.ssjj_pages.LobbyPages.connect') as connect):
            with self.assertRaisesRegex(RuntimeError,'log sink failed'):
                run_page_action(player,'mainline')
        audit.return_value.close.assert_called_once()
        connect.assert_not_called()

    def test_cli_aliases_do_not_allow_start_or_claim(self):
        from macroflow.cli_game_pages import target_name
        self.assertEqual(target_name('冒险/战场/主线'),'mainline')
        for value in ('开始战斗','claim','购买','joinRoom'):
            with self.assertRaises(ValueError):
                target_name(value)

    def test_game_page_help_is_headless_and_execution_imports_stay_lazy(self):
        import subprocess
        import sys
        root=Path(__file__).resolve().parents[1]
        code='''import sys
sys.path[:0] = [".tmp/dev-deps", ".deps", "src", "."]
from macroflow.cli import main
try:
    main(["game-page", "--help"])
except SystemExit as exc:
    assert exc.code == 0
for name in ("frida", "macroflow.execution.ssjj_pages", "macroflow.execution.player", "macroflow.core.ocr"):
    assert name not in sys.modules, name
'''
        result=subprocess.run([sys.executable,'-c',code],cwd=root,capture_output=True,
                              encoding='utf-8',timeout=30)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn('navigate',result.stdout)


if __name__=='__main__':
    unittest.main()
