import json,hashlib,sys
from pathlib import Path
sys.dont_write_bytecode=True
sys.path.insert(0,r'E:/SSJJ-4399/analysis/adventure-rewards')
from inspect_ops import decode
O=Path('.tmp/normal-arena-rea-client')
a,b=[json.loads((O/f'sample{i}-metadata.json').read_text(encoding='utf-8'))[0] for i in (0,1)]
indices=[8531,8536,8537,8538,8539,8540,11599,11600,12039,12040,12061,12062,12063,12064,16328,16331,66147,66159,71078,71079,71082,72253,72256,72267,72280]
rows=[]
for i in indices:
 x,y=a['methods'][i],b['methods'][i]
 rows.append(dict(method=i,owner=y['owners'],same_owners=x['owners']==y['owners'],same_signature=(x['args'],x['result'])==(y['args'],y['result']),same_code_hex=x.get('code_hex')==y.get('code_hex'),same_resolved_ops=[(o['offset'],o['opcode'],o['resolved'] if o['resolved'] else o['operands'],o['operands'][1:] if o['resolved'] else []) for o in decode(x.get('code_hex',''),a)]==[(o['offset'],o['opcode'],o['resolved'] if o['resolved'] else o['operands'],o['operands'][1:] if o['resolved'] else []) for o in decode(y.get('code_hex',''),b)],sha256=hashlib.sha256(bytes.fromhex(y.get('code_hex',''))).hexdigest()))
strings={k:[(i,s) for i,s in b[k].items() if s=='raidRpgArena'] if isinstance(b[k],dict) else [(i,s) for i,s in enumerate(b[k]) if s=='raidRpgArena'] for k in b if 'string' in k.lower()}
out=dict(methods=rows,raidRpgArena_exact_string_hits=strings,abc_keys=list(b))
(O/'version-consistency.json').write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding='utf-8')
p=Path('.tmp/room-list-current/config-tables-current.json');d=json.loads(p.read_text(encoding='utf-8')); ids=set(range(34011,34112,10))
diffs=d['rpg_map_level_difficulty_client'];maps=d['rpg_map_client'];levels=d['rpg_map_level_client']
selected_levels={k:v for k,v in levels.items() if set(str(v.get('difficulties','')).split('|')) & {str(n) for n in ids}}
print('level sample keys',list(next(iter(levels.values()))))
print('map18901',maps.get('18901'))
summary={str(n):{k:v for k,v in diffs[str(n)].items() if k in ['id','comment','raidSystem','raidNum','raidType','raidItem','challengeNum','chapter','preDifficultyId','rebirthLv','limitLv']} for n in sorted(ids) if str(n) in diffs}
(O/'arena-config-summary.json').write_text(json.dumps(dict(source=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest(),difficulties=summary,levels=selected_levels,map18901=maps.get('18901')),ensure_ascii=False,indent=2),encoding='utf-8')
print('methods',len(rows),'all code equal',all(r['same_code_hex'] for r in rows),'raidRpgArena',strings)
