"""Offline native compiler acceptance; never touches a game process."""
import hashlib
import json
import ast as python_ast
from collections import Counter
from pathlib import Path
import tempfile
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CompilerTests(unittest.TestCase):
    def compiled(self, text, dependencies=None):
        from macroflow.services.zeustool_native_compile import compile_source
        result = compile_source(text, source='fixture.lua', dependencies=dependencies or {})
        namespace = {}
        exec(result.code, namespace)
        return result, namespace['program']

    def test_truthiness_short_circuit_for_and_multiple_values(self):
        source = '''
local total = 0
for i = 1, 3 do total = total + i end
if 0 then total = total + 10 end
local a,b,c = mi_getPos()
local q = false and mi_getPos()
local r = true or mi_getPos()
mi_addPoint(total,a,b,c)
'''
        class Runtime:
            def __init__(self): self.calls = []
            def checkpoint(self): pass
            def position(self): self.calls.append('position'); return 7, 8, 9
            def path_add(self, *args): self.calls.append(args)
        _, program = self.compiled(source)
        runtime = Runtime(); program(runtime)
        self.assertEqual(runtime.calls, ['position', (16, 7, 8, 9)])

    def test_block_scope_shadowing_closure_assignment_and_included_helpers(self):
        source = '''
local a=1
mi_run('jiacheng.txt')
if true then local a=9; helper(a) end
helper(a)
mi_addPoint(counter,0,0,0)
'''
        dependency = 'counter=0; function helper(a) counter=counter+a end'
        class Runtime:
            def checkpoint(self): pass
            def path_add(self,*args): self.point=args
        _, program = self.compiled(source, {'jiacheng.txt': ('helper.lua', dependency)})
        runtime=Runtime();program(runtime)
        self.assertEqual(runtime.point,(10,0,0,0))

    def test_included_chunk_locals_do_not_capture_or_replace_caller_locals(self):
        source="local x=1; mi_run('jiacheng.txt'); helper(); mi_addPoint(x,counter,0,0)"
        dependency='local x=9; function helper() counter=x end'
        class Runtime:
            def path_add(self,*args):self.point=args
        _,program=self.compiled(source,{'jiacheng.txt':('helper.lua',dependency)})
        runtime=Runtime();program(runtime)
        self.assertEqual(runtime.point,(1,9,0,0))

    def test_unsupported_api_has_source_context(self):
        with self.assertRaisesRegex(ValueError, r'fixture.lua:2.*mi_notReal'):
            self.compiled('\nmi_notReal(5)')

    def test_host_function_values_and_optional_config_fields(self):
        source = '''
local kd = mi_keyDown
if mi_setStuckEnabled ~= nil then mi_setStuckEnabled(true) end
local n=5
if GameConfig ~= nil then n=GameConfig.Max_GoldBox or n end
kd(n)
'''
        class Runtime:
            def __init__(self): self.calls=[]
            def set_stuck_enabled(self,*args): self.calls.append(('stuck',args))
            def key_down(self,*args): self.calls.append(('key',args))
        _,program=self.compiled(source)
        runtime=Runtime();program(runtime)
        self.assertEqual(runtime.calls,[('stuck',(True,)),('key',(5,))])

    def test_multiple_value_padding_parentheses_and_scalar_comparisons(self):
        source = '''
function values() return 4,5,6 end
local a,b=values()
local c,d=(values())
local e,f,g=9,values()
if false == 0 then mi_keyDown(99) end
mi_addPoint(a,b,c,d)
mi_addPoint(e,f,g,0)
'''
        class Runtime:
            def __init__(self):self.points=[]
            def path_add(self,*args):self.points.append(args)
            def key_down(self,*args):raise AssertionError('Lua false differs from zero')
        _,program=self.compiled(source);runtime=Runtime();program(runtime)
        self.assertEqual(runtime.points,[(4,5,4,None),(9,4,5,0)])

    def test_async_route_index_poll_and_dynamic_goal_call_order(self):
        source='''
mi_clearPath()
mi_addPoint(1,2,3,0)
mi_startPath()
while mi_isRunning() do
    local idx=mi_getPathIdx()
    if idx>1 then mi_setGraphGoalNode(mi_getExitNode()); break end
    sleep(100)
end
mi_stopPath()
'''
        class Runtime:
            def __init__(self):self.index=0;self.events=[]
            def checkpoint(self):self.events.append('checkpoint')
            def path_clear(self):self.events.append('clear')
            def path_add(self,*args):self.events.append(args)
            def path_start(self):self.events.append('start')
            def is_running(self):return True
            def path_index(self):return self.index
            def sleep(self,ms):self.index+=1;self.events.append(('sleep',ms))
            def get_exit_node(self):self.events.append('exit');return 17
            def graph_goal(self,n):self.events.append(('goal',n))
            def path_stop(self):self.events.append('stop')
        _,program=self.compiled(source);runtime=Runtime();program(runtime)
        self.assertEqual(runtime.events[-3:],['exit',('goal',17),'stop'])
        self.assertEqual(runtime.events.count(('sleep',100)),2)

    def test_control_exception_keeps_type_and_source_note(self):
        class Stop(RuntimeError):pass
        class Runtime:
            def sleep(self,ms):raise Stop('stopped')
        _,program=self.compiled('sleep(100)')
        with self.assertRaises(Stop) as raised:
            program(Runtime())
        self.assertIn('fixture.lua:1: sleep',raised.exception.__notes__)

    def test_external_source_game_config_has_explicit_input_and_lua_field_defaults(self):
        source='''
local maximum=5
local weapon=string.byte('5')
if GameConfig ~= nil then
    maximum=GameConfig.Max_GoldBox or maximum
    weapon=GameConfig.OpenBox_Weapon or weapon
end
mi_addPoint(maximum,weapon,0,0)
'''
        class Runtime:
            def path_add(self,*args):self.point=args
        _,program=self.compiled(source)
        for globals_,expected in [(None,(5,53)),({},(5,53)),({'GameConfig':{}},(5,53)),
                                 ({'GameConfig':{'Max_GoldBox':17,'OpenBox_Weapon':49}},(17,49)),
                                 ({'GameConfig':{'Max_GoldBox':0,'OpenBox_Weapon':0}},(0,0))]:
            with self.subTest(source_globals=globals_):
                runtime=Runtime();program(runtime,source_globals=globals_)
                self.assertEqual(runtime.point[:2],expected)

    def test_escaping_loop_closure_is_rejected_with_source_context(self):
        source='''
for i=1,2 do
    local x=i
    function current() return x end
    if i==1 then first=current else second=current end
end
mi_addPoint(first(),second(),0,0)
'''
        with self.assertRaisesRegex(ValueError,r'fixture.lua:4: unsupported function declaration inside loop'):
            self.compiled(source)

    def test_host_api_binding_changes_are_rejected_with_source_context(self):
        for source in ['\nlocal mi_getPos=9; mi_addPoint(mi_getPos,0,0,0)',
                       '\nmi_getPos=9', '\nfunction f(mi_getPos) return mi_getPos end',
                       '\nfunction mi_getPos() return 4 end']:
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError,r'fixture.lua:2: unsupported host API binding mi_getPos'):
                    self.compiled(source)

    def test_missing_optional_host_method_is_nil(self):
        source='if mi_setStuckEnabled~=nil then mi_setStuckEnabled(true) end; mi_addPoint(1,0,0,0)'
        class Runtime:
            def path_add(self,*args):self.point=args
        _,program=self.compiled(source);runtime=Runtime();program(runtime)
        self.assertEqual(runtime.point,(1,0,0,0))

    def test_dependency_chunk_return_is_rejected_without_exiting_caller(self):
        with self.assertRaisesRegex(ValueError,r'dependency.lua:2: unsupported dependency chunk return'):
            self.compiled("mi_run('jiacheng.txt'); mi_addPoint(9,0,0,0)",
                          {'jiacheng.txt':('dependency.lua','\nreturn')})

    def test_real_stellar_entry_uses_provided_source_game_config(self):
        import inspect
        class Captured(Exception):pass
        class Runtime:
            def __getattr__(self,name):
                if name=='position':return lambda:(1,2,3)
                return lambda *args:None
            def set_graph_mode(self,*args):
                values=inspect.currentframe().f_back.f_back.f_locals
                self.values={key.split('_',2)[2]:value for key,value in values.items()
                             if key.endswith(('_Max_GoldBox','_OpenBox_Weapon','_GameConfig'))}
                raise Captured()
        path=ROOT/'scripts/自动跑图/原生/裂隙/星际漫游-中控室/星际4中控室_改良2.py'
        namespace={};exec(path.read_text('utf8'),namespace)
        runtime=Runtime()
        with self.assertRaises(Captured):
            namespace['program'](runtime,source_globals={'GameConfig':{'Max_GoldBox':17,'OpenBox_Weapon':49}})
        self.assertEqual(runtime.values['Max_GoldBox'],17)
        self.assertEqual(runtime.values['OpenBox_Weapon'],49)

    def test_generated_bytes_survive_autocrlf_checkout(self):
        relative=Path('scripts/自动跑图/原生/工业/工业1/工业1.py')
        with tempfile.TemporaryDirectory(dir=ROOT/'.tmp') as folder:
            repository=Path(folder)/'repository';checkout=Path(folder)/'checkout'
            subprocess.run(['git','init','--quiet',str(repository)],check=True,capture_output=True)
            shutil.copyfile(ROOT/'.gitattributes',repository/'.gitattributes')
            target=repository/relative;target.parent.mkdir(parents=True);shutil.copyfile(ROOT/relative,target)
            command=['git','-C',str(repository),'-c','core.autocrlf=true']
            subprocess.run([*command,'add','-f','.gitattributes',relative.as_posix()],check=True,capture_output=True)
            subprocess.run([*command,'checkout-index','--all','--prefix='+checkout.as_posix()+'/'],
                           check=True,capture_output=True)
            expected=(ROOT/relative).read_bytes();observed=(checkout/relative).read_bytes()
            self.assertEqual(observed,expected)
            self.assertNotIn(b'\r\n',observed)

    def test_every_indexed_variant_has_strict_native_library_entry(self):
        from macroflow.core import storage
        from macroflow.services.library import discover_library
        from macroflow.services.autoroute_catalog import autoroute_catalog
        rows=[json.loads(line) for line in (ROOT/'scripts/自动跑图/关卡索引.jsonl').read_text('utf8').splitlines()][1:]
        expected={ROOT/'scripts/自动跑图/原生'/row['chapter']/row['stage']/(Path(row['archive']).stem+'.py')
                  for row in rows}
        self.assertEqual(len(expected),184)
        self.assertEqual({path for path in expected if path.is_file()},expected)
        for path in expected:
            with self.subTest(path=path):
                self.assertTrue(storage.load_script(path,strict=True).actions)
                compile(path.read_text('utf8'),str(path),'exec')
        library=discover_library({},studio_scripts=True)
        self.assertTrue(expected.issubset({item.path for item in library}))
        stages=autoroute_catalog(library)
        choices={item.path for stage in stages for item in stage.native_choices}
        self.assertTrue(expected.issubset(choices))

    def test_all_source_host_sites_survive_in_native_python_and_dependency_includes(self):
        from luaparser import ast as lua_ast
        from macroflow.execution.zeustool_routes import _source_text
        from macroflow.services.zeustool_native_compile import API_METHODS
        rows=[json.loads(line) for line in (ROOT/'scripts/自动跑图/关卡索引.jsonl').read_text('utf8').splitlines()][1:]
        common=ROOT/'scripts/自动跑图/原件/通用/通用加成/jiacheng.lua'
        common_tree=lua_ast.parse(_source_text(common))
        def sites(tree,source):
            calls=[node for node in lua_ast.walk(tree) if type(node).__name__=='Call'
                   and type(node.func).__name__=='Name' and node.func.id in API_METHODS]
            result=Counter((source,node._first_token.line,API_METHODS[node.func.id]) for node in calls)
            called_names={id(node.func) for node in calls}
            result.update((source,node._first_token.line,API_METHODS[node.id])
                          for node in lua_ast.walk(tree) if type(node).__name__=='Name'
                          and node.id in API_METHODS and id(node) not in called_names)
            return result
        common_sites=sites(common_tree,common.relative_to(ROOT).as_posix())
        for row in rows:
            with self.subTest(source=row['archive']):
                source=ROOT/'scripts/自动跑图'/row['archive'];tree=lua_ast.parse(_source_text(source))
                expected=sites(tree,source.relative_to(ROOT).as_posix())
                includes=sum(type(node).__name__=='Call' and type(node.func).__name__=='Name'
                             and node.func.id=='mi_run' for node in lua_ast.walk(tree))
                expected.update({site:count*includes for site,count in common_sites.items()})
                path=ROOT/'scripts/自动跑图/原生'/row['chapter']/row['stage']/(source.stem+'.py')
                native=python_ast.parse(path.read_text('utf8'))
                actual=Counter((python_ast.literal_eval(node.args[2]),python_ast.literal_eval(node.args[3]),
                                python_ast.literal_eval(node.args[1])) for node in python_ast.walk(native)
                               if isinstance(node,python_ast.Call) and isinstance(node.func,python_ast.Name)
                               and node.func.id=='_host')
                self.assertEqual(actual,expected)

    def test_full_generation_is_deterministic_and_manifest_hashes_match(self):
        from macroflow.services.zeustool_native_compile import compile_archive
        with tempfile.TemporaryDirectory(dir=ROOT/'.tmp') as folder:
            report=compile_archive(ROOT,Path(folder))
            self.assertEqual(len(report['scripts']),184)
            for row in report['scripts']:
                with self.subTest(source=row['source']):
                    generated=(Path(folder)/row['output']).read_bytes()
                    installed=(ROOT/'scripts/自动跑图/原生'/row['output']).read_bytes()
                    self.assertEqual(generated,installed)
                    self.assertEqual(hashlib.sha256(generated).hexdigest(),row['output_sha256'])

    def test_industrial_one_emits_all_points_and_common_queue(self):
        from macroflow.services.zeustool_native_compile import compile_archive
        with tempfile.TemporaryDirectory(dir=ROOT/'.tmp') as folder:
            report=compile_archive(ROOT, Path(folder), only_sources={'原件/工业/工业1/工业1.lua'})
            self.assertEqual(len(report['scripts']),1)
            path=Path(folder)/'工业/工业1/工业1.py'
            namespace={};exec(path.read_text('utf8'),namespace)
            metadata=namespace['AUTOROUTE']
            self.assertEqual(metadata['map_ids'],[100001])
            original=ROOT/metadata['source']
            self.assertEqual(metadata['source_sha256'],hashlib.sha256(original.read_bytes()).hexdigest())
            class Runtime:
                def __init__(self):self.events=[]
                def __getattr__(self,name):
                    def call(*args):
                        self.events.append((name,args))
                        if name=='position':return (10,20,30)
                        if name=='is_running':return False
                    return call
            runtime=Runtime();namespace['program'](runtime)
            points=[args for name,args in runtime.events if name=='path_add']
            self.assertEqual(len(points),11)
            self.assertEqual([i+1 for i,p in enumerate(points) if p[3]==6],[3,9])
            self.assertEqual(points[-1],(2990.29,8973.72,519.79,5))
            self.assertIn(('key_seq_mouse',(0,200)),runtime.events)
            self.assertEqual(sum(name=='boss_key_seq_add' for name,_ in runtime.events),0)


if __name__=='__main__':unittest.main()
