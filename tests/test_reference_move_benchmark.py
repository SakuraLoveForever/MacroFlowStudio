import os
import unittest

@unittest.skipUnless(os.environ.get('MACRO_REFERENCE_SAMPLE'),'explicit isolated benchmark worker only')
class ReferenceMoveSample(unittest.TestCase):
 def test_measure(self):
  from tools.benchmark_reference_move import sample
  sample()


class ReferenceEvidenceContracts(unittest.TestCase):
 def fixture(self,root):
  import json
  from tools.benchmark_reference_move import base
  sandbox=root/'sandbox';sandbox.mkdir()
  doc=sandbox/'document.json';doc.write_bytes(b'{"payload":1}')
  output={'disk':{'document.json':doc.read_bytes().hex()},'library':[]}
  file=root/'output.json';file.write_text(json.dumps(output),encoding='utf-8')
  return {'sandbox':str(sandbox),'output':str(file),'output_sha256':base.digest(output),'written':base.hash_files([doc])}
 def test_full_bytes_change_is_rejected(self):
  import tempfile,json
  from pathlib import Path
  from tools.benchmark_reference_move import validate_output
  with tempfile.TemporaryDirectory(dir='.tmp') as folder:
   root=Path(folder);row=self.fixture(root)
   validate_output(row)
   (root/'sandbox/document.json').write_bytes(b'{"payload":2}')
   with self.assertRaises(AssertionError):validate_output(row)
 def test_output_change_and_missing_raw_are_rejected(self):
  import tempfile,json
  from pathlib import Path
  from tools.benchmark_reference_move import validate_output
  with tempfile.TemporaryDirectory(dir='.tmp') as folder:
   root=Path(folder);row=self.fixture(root);file=Path(row['output'])
   file.write_text('{}',encoding='utf-8')
   with self.assertRaises(AssertionError):validate_output(row)
   file.unlink()
   with self.assertRaises(FileNotFoundError):validate_output(row)

 def test_omitting_a_real_sandbox_file_is_rejected(self):
  import tempfile
  from pathlib import Path
  from tools.benchmark_reference_move import validate_output
  with tempfile.TemporaryDirectory(dir='.tmp') as folder:
   row=self.fixture(Path(folder));row['written']={}
   with self.assertRaises(AssertionError):validate_output(row)
