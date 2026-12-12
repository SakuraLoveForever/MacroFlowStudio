import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.core.storage import _normalize_object, MODULE_CATEGORIES
from macroflow.ui.dialogs import module_objects as ui
from macroflow.execution.player import MacroPlayer
from macroflow.ui.app import plugins_page

class RecognitionCategoryTests(unittest.TestCase):
 def test_recognition_normalization_removes_actions_and_clicks(self):
  obj=_normalize_object({'category':'recognition','after_action':'click_match',
    'on_success_actions':[{'type':'key_press','vk':1}],'on_timeout_actions':[{'type':'delay','ms':1}],
    'blocking':True})
  self.assertEqual(obj['after_action'],'continue')
  for field in ('blocking','run_code_after_action','run_code_on_timeout'):
   self.assertFalse(obj[field])
  for field in ('on_success_actions','on_timeout_actions'):self.assertEqual(obj[field],[])
 def test_recognition_definition_cannot_be_executed_as_an_action(self):
  player = MacroPlayer()
  player._probe_bound_recognition = Mock()
  player._run_bound_action_list = Mock()
  modules = {'module:x': new_recognition_module(name='仅识别')}
  with patch('macroflow.execution.player.image.load_module_objects', return_value=modules):
   with self.assertRaisesRegex(ValueError, '动作模块不存在或类型无效'):
    player._execute_image({'module_ref': True, 'module_key': 'module:x'}, None)
  player._probe_bound_recognition.assert_not_called()
  player._run_bound_action_list.assert_not_called()
 def test_recognition_probe_clears_the_capture_failure_timer(self):
  modules = {'module:x': new_action_module(recognition_key='recognition', start_delay_ms=0),
             'recognition': new_recognition_module(template='target.png', region=[0, 0, 50, 50])}
  for result in (None, {'center_x': 1, 'center_y': 1}):
   player = MacroPlayer()
   player._capture_failure_since = 100.0
   player._capture_failure_reported = True
   with patch('macroflow.execution.player.image.load_module_objects', return_value=modules), \
        patch('macroflow.execution.player.image.find_template', return_value=result):
    player._execute_image({'module_ref': True, 'module_key': 'module:x'}, None)
   self.assertIsNone(player._capture_failure_since)
   self.assertFalse(player._capture_failure_reported)
 def test_every_category_has_switch_menu_with_current_disabled(self):
  for category in MODULE_CATEGORIES:
   dialog=object.__new__(ui.TemplateRegionManagerDialog)
   dialog.objects={'x':{'category':category,'name':'X'}}
   view=Mock();view.key_for_iid.return_value='x'
   dialog._current_view=lambda:view
   tree=Mock();tree.identify_row.return_value='one'
   menu,sub=Mock(),Mock()
   with patch.object(ui.tk,'Menu',side_effect=[menu,sub]):
    dialog._show_module_context_menu(SimpleNamespace(widget=tree,y=1,x_root=1,y_root=1))
   menu.add_cascade.assert_called_once_with(label='切换分类',menu=sub)
   entries=sub.add_command.call_args_list
   self.assertEqual(len(entries),len(MODULE_CATEGORIES))
   self.assertEqual([e.kwargs['label'] for e in entries if e.kwargs['state']=='disabled'],[ui.CATEGORY_LABELS[category]])
 def test_switching_to_recognition_preserves_identity_and_clears_input_actions(self):
  dialog=object.__new__(ui.TemplateRegionManagerDialog)
  dialog.objects={'x':{'category':'switch','template':'test.png','after_action':'click_match'}}
  dialog._reload_trees=Mock()
  with patch.object(ui,'save_module_objects'):
   dialog._change_module_category('x','recognition')
  self.assertEqual(list(dialog.objects),['x'])
  self.assertEqual(dialog.objects['x']['after_action'],'continue')

class PluginDeletionTests(unittest.TestCase):
 def test_delete_requires_confirmation(self):
  for answer in (False,True):
   dialog=object.__new__(plugins_page.PluginSettingsDialog);dialog.destroy=Mock()
   app=Mock()
   with patch.object(plugins_page.messagebox,'askyesno',return_value=answer),patch('macroflow.ui.app.plugins_runtime.delete_interval_plugin') as delete:
    dialog.delete_plugin(app,'x')
   self.assertEqual(delete.call_count,int(answer));self.assertEqual(dialog.destroy.call_count,int(answer))


class CompactLayoutTests(unittest.TestCase):
 def test_card_measures_checkbox_and_content_and_colors_enabled_state(self):
  card=object.__new__(plugins_page.PluginCard)
  card.title='定时插件';card.detail='每 1 h';card.status='待配置';card.hover=False
  for name in ('delete','configure','tag_lower'):setattr(card,name,Mock())
  card.checkbox=Mock();card.checkbox.winfo_reqwidth.return_value=24;card.checkbox.winfo_reqheight.return_value=18
  card.winfo_width=Mock(return_value=228);card.focus_get=Mock(return_value=None)
  card.cget=Mock(return_value=65)
  card.bbox=Mock(side_effect=lambda item:{1:(44,12,200,30),2:(12,36,200,48),3:(12,51,200,63)}[item])
  card.create_polygon=Mock(return_value=4)
  colors=[]
  with patch.object(plugins_page,'px',side_effect=lambda value:value), \
       patch.object(plugins_page.tkfont,'Font') as font:
   font.return_value.metrics.return_value=18
   for enabled in (False,True):
    card.enabled=enabled;card.create_text=Mock(side_effect=[1,2,3]);card._draw()
    self.assertGreaterEqual(card.create_text.call_args_list[0].args[0],44)
    text_calls=card.create_text.call_args_list
    status_y=text_calls[2].args[1]
    self.assertGreaterEqual(status_y,card.bbox(2)[3])
    background_bottom=max(card.create_polygon.call_args.args[0][1::2])
    self.assertLessEqual(status_y+18,background_bottom+1)
    colors.append(card.create_polygon.call_args.kwargs['fill'])
  self.assertNotEqual(*colors)
