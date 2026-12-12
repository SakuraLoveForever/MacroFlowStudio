import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from macroflow.core import storage
from macroflow.services.library import LibraryItem
from macroflow.services.script_reference_prepare import prepare_reference_remap, apply_reference_remap

class ReferencePreparationTests(unittest.TestCase):
 def test_preparation_reads_only_then_applies_exact_json(self):
  with tempfile.TemporaryDirectory(dir=".tmp") as folder:
   root=Path(folder).resolve(); source=root/"old.json"; saved=root/"new.json"; path=root/"workflow.json"
   original='{"steps": [{"kind": "script", "script": "'+source.as_posix()+'"}], "other": 7}'
   path.write_text(original,encoding="utf-8")
   plan=prepare_reference_remap(source,saved,[LibraryItem("workflow",path,"A")],None)
   self.assertEqual(path.read_text(encoding="utf-8"),original)
   with patch.object(storage,"remap_module_script_references"):
    apply_reference_remap(plan,source,saved)
   self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["steps"][0]["script"],storage.display_path(saved))
 def test_cancelled_preparation_has_no_writes(self):
  with self.assertRaises(InterruptedError):
   prepare_reference_remap(Path("old.json"),Path("new.json"),[],None,cancelled=lambda:True)

 def test_error_is_deferred_in_original_path_order(self):
  from macroflow.services.script_reference_prepare import ReferenceEdit
  with tempfile.TemporaryDirectory(dir='.tmp') as folder:
   root=Path(folder).resolve(); first=root/'a.json'; later=root/'z.json'
   original=b'{"steps": []}'; first.write_bytes(original); later.write_bytes(original)
   plan=(ReferenceEdit(first, original, {'updated':True}),ReferenceEdit(later,error=OSError('read failed')))
   with patch.object(storage,'remap_module_script_references') as modules:
    with self.assertRaisesRegex(OSError,'read failed'):
     apply_reference_remap(plan,root/'old.json',root/'new.json')
   self.assertEqual(json.loads(first.read_bytes()),{'updated':True})
   self.assertEqual(later.read_bytes(),original)
   modules.assert_not_called()

 def test_changed_reference_file_is_not_overwritten(self):
  from macroflow.services.script_reference_prepare import ReferenceEdit
  with tempfile.TemporaryDirectory(dir='.tmp') as folder:
   path=Path(folder)/'a.json'; path.write_bytes(b'{"new":1}')
   with self.assertRaisesRegex(ValueError,'引用文档已变化'):
    apply_reference_remap((ReferenceEdit(path,b'old',{}),),Path('old'),Path('new'))
   self.assertEqual(path.read_bytes(),b'{"new":1}')

 def test_python_preparation_preserves_bytes_until_commit(self):
  from macroflow.script_files import prepare_action_plan_reference_remap
  with tempfile.TemporaryDirectory(dir='.tmp') as folder:
   root=Path(folder).resolve(); source=root/'old.py'; path=root/'caller.py'; saved=root/'new.py'
   content=b'# custom comment\nfrom macroflow import plan, run_script\ndef main(ctx):\n    return plan(run_script("./old.py"), name="Caller").run(ctx)\n'
   # Use the project's renderer fixture rather than executing this source.
   from macroflow.services.session import ScriptSession
   ScriptSession.new('Old').save(source)
   session=ScriptSession.new('Caller');session.add_action({'type':'script_ref','script':str(source),'repeats':1})
   session.save(path);content=path.read_bytes()
   original,rewritten,count=prepare_action_plan_reference_remap(path,{source:storage.display_path(saved)})
   self.assertEqual(original,content);self.assertEqual(path.read_bytes(),content)
   self.assertGreater(count,0);self.assertNotEqual(rewritten,content)
