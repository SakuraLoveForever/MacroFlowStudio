"""Pure headless contracts for live-validated menu routes; never control a game."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

from macroflow.execution.ssjj_pages import (
    CAMP_TARGETS, CAMP_PAGES, SceneState, SceneChanged, LobbyPages, load_profile,
    identify_page, route_step,
)
from macroflow.execution.ssjj_page_navigation import OwnedAirInput, PageNavigator, MenuTarget
from macroflow.execution.air_lobby_memory import AirMemoryError


def state(**values):
    fields=dict(mode='rpg_mode',view='RpgView',mediator='RpgMediator',scene='RpgMapLobby')
    fields.update(values)
    return SceneState(**fields)


class ExpansionTests(unittest.TestCase):
    def test_root_store_and_storage_are_actual_root_types_and_return_via_hall(self):
        for key,cls in (('store','NewShopPanel'),('warehouse','NewStorageSubView')):
            current=state(mode='competetive_mode',view='not-a-route-name',mediator='RootMediator',scene=None,root_view=cls)
            self.assertEqual(identify_page(current),key)
            self.assertEqual(route_step(state(scene='RpgMainLineScene'),key),'top_'+key)
            self.assertIsNone(route_step(current,key))
            self.assertEqual(route_step(current,'mainline'),'top_hall')

    def test_every_camp_system_has_explicit_entry_arrival_and_return(self):
        self.assertEqual(set(CAMP_PAGES),set(CAMP_TARGETS))
        for key,(item,_label,cls) in CAMP_TARGETS.items():
            with self.subTest(key=key):
                camp=state(scene='RpgCamp',camp_page=CAMP_PAGES[key],camp_entries=(item,))
                self.assertEqual(route_step(camp,key),'camp_entry_'+key)
                self.assertEqual(identify_page(state(scene=cls)),key)
                self.assertIsNone(route_step(state(scene=cls),key))
                self.assertEqual(route_step(state(scene=cls),'camp'),'camp_back')

    def test_camp_paging_chooses_direction_and_rejects_missing_current_page_id(self):
        self.assertEqual(route_step(state(scene='RpgCamp',camp_page=2),'weapon'),'camp_prev')
        self.assertEqual(route_step(state(scene='RpgCamp',camp_page=0),'college'),'camp_next')
        with self.assertRaisesRegex(SceneChanged,'配置'):
            route_step(state(scene='RpgCamp',camp_page=0),'weapon')

    def test_trial_tower_is_modal_not_underlying_battle(self):
        modal=state(overlays=('TrialTowerPanel',),requested_ui='UI_TRIALTOWER')
        self.assertEqual(identify_page(modal),'trial_tower')
        self.assertIsNone(route_step(modal,'trial_tower'))
        self.assertEqual(route_step(modal,'mainline'),'trial_close')
        with self.assertRaises(SceneChanged):
            route_step(state(overlays=('TrialTowerPanel','PurchaseConfirm')),'trial_tower')
        p=LobbyPages.__new__(LobbyPages)
        p.profile=load_profile()
        p.memory=SimpleNamespace(identity=(1,2))
        p.observe=lambda:modal
        self.assertEqual(p.snapshot()['ui_id'],'UI_TRIALTOWER')

    def io(self):
        io=OwnedAirInput.__new__(OwnedAirInput)
        io.entry=Mock()
        surface=SimpleNamespace(hwnd=123,window_rect=(300,400,1024,650))
        image=np.zeros((650,1024,3),dtype=np.uint8)
        io.entry.capture_surface.return_value=(image,(300,400),123,surface.window_rect)
        return io,surface,image

    def test_legacy_ocr_crops_region_and_maps_back_to_client_coordinates(self):
        io,surface,_image=self.io()
        box=dict(text='试炼之塔',score=.99,center_x=750,center_y=20)
        with (patch('macroflow.core.ocr.recognize_image_with_boxes',return_value=('',[box])) as ocr,
              patch('win32gui.ClientToScreen',return_value=(300,400))):
            target=io.menu_label(surface,'试炼之塔',(.28,.78,.90,.95))
        self.assertEqual(target.point,(604,515))
        self.assertEqual(ocr.call_args.args[0].shape[1],1500)
        self.assertLess(ocr.call_args.args[0].shape[0],400)

    def test_legacy_ocr_refuses_duplicates_or_low_confidence(self):
        io,surface,_image=self.io()
        for boxes in ([dict(text='返回',score=.84,center_x=10,center_y=10)],
                      [dict(text='返回',score=.99,center_x=10,center_y=10)]*2):
            with patch('macroflow.core.ocr.recognize_image_with_boxes',return_value=('',boxes)):
                with self.assertRaises(SceneChanged):
                    io.menu_label(surface,'返回',(.28,.1,.39,.155))

    def test_camp_arrow_uses_owned_frame_and_rejects_ambiguous_template(self):
        import cv2
        from pathlib import Path
        import macroflow.execution.ssjj_page_navigation as module
        image=cv2.imdecode(np.frombuffer(Path(module.__file__).with_name('ssjj_camp_next.png').read_bytes(),dtype=np.uint8),cv2.IMREAD_COLOR)
        io,surface,frame=self.io()
        frame[543:581,917:941]=image
        with patch('win32gui.ClientToScreen',return_value=(300,400)):
            self.assertEqual(io.camp_arrow(surface,'camp_next').point,(929,562))
            frame[520:558,917:941]=image
            frame[560:598,917:941]=image
            with self.assertRaises(SceneChanged):
                io.camp_arrow(surface,'camp_next')

    def navigator(self):
        p,stop,io=Mock(),Mock(),Mock()
        stop.is_set.return_value=False
        p.memory.identity=(1,2)
        n=PageNavigator(p,stop,io=io)
        n._target=Mock(return_value=MenuTarget((1,1),(1,),'test'))
        return n,p,io

    def test_dispatched_up_timeout_may_only_be_resolved_by_native_arrival(self):
        from macroflow.execution.adventure_entry import BackgroundClickTimeout
        nav,p,io=self.navigator()
        before,after=state(),state(scene='RpgCamp')
        p.observe_bound.side_effect=[(before,(1,)),(before,(1,)),(after,(2,)),(after,(2,))]
        io.click.side_effect=BackgroundClickTimeout('up')
        nav._wait_change=Mock(return_value=after)
        nav.navigate('camp')
        self.assertEqual(io.click.call_count,1)
        nav._wait_change.assert_called_once_with(before,timeout=15,step='tab_camp')

    def test_loading_read_error_does_not_retry_input_and_dead_process_stops(self):
        nav,p,_io=self.navigator()
        before,after=state(scene='NewPlayerFastScene'),state()
        p.observe.side_effect=[AirMemoryError('mutating object'),after,after]
        self.assertEqual(nav._wait_change(before,timeout=1,step='guide_back'),after)
        p.memory.check.assert_called_once()
        p.observe.side_effect=AirMemoryError('gone')
        p.memory.check.side_effect=AirMemoryError('process exited')
        with self.assertRaisesRegex(AirMemoryError,'process exited'):
            nav._wait_change(before,timeout=1,step='guide_back')

    def test_known_trial_modal_is_allowed_but_unknown_modal_aborts_wait(self):
        nav,p,_io=self.navigator()
        after=state(overlays=('TrialTowerPanel',))
        p.observe.return_value=after
        self.assertEqual(nav._wait_change(state(),timeout=1,step='battle_entry_trial_tower'),after)
        p.observe.return_value=state(overlays=('PurchaseConfirm',))
        with self.assertRaises(SceneChanged):
            nav._wait_change(state(),timeout=1,step='battle_entry_trial_tower')


if __name__=='__main__':
    unittest.main()
