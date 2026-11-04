"""Read-only filesystem deployment preflight. No database imports or apply action."""
from __future__ import annotations
import argparse,hashlib,json,os,shutil,stat
from pathlib import Path

class PlanError(ValueError):pass

def safe_path(value):
    path=Path(value)
    if not path.is_absolute():raise PlanError('absolute_path_required')
    if os.name=='nt' and str(path).startswith('\\\\'):raise PlanError('network_filesystem_refused')
    for item in [path,*path.parents]:
        if item.exists() or item.is_symlink():
            attributes=item.lstat()
            if item.is_symlink() or getattr(attributes,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024):
                raise PlanError('link_or_reparse_point_refused')
    return path.resolve()

def inventory(path):
    path=safe_path(path)
    if not path.exists():raise PlanError('source_missing')
    if not path.is_dir():raise PlanError('source_directory_required')
    rows=[]
    for base,dirs,files in os.walk(path,followlinks=False):
        for name in [*dirs,*files]:
            item=Path(base)/name;attributes=item.lstat()
            if item.is_symlink() or getattr(attributes,'st_file_attributes',0)&getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',1024):
                raise PlanError('link_or_reparse_point_refused')
        for name in files:
            file=Path(base)/name;value=file.stat()
            rows.append((file.relative_to(path).as_posix(),value.st_size,value.st_mtime_ns))
    rows.sort()
    return {'files':len(rows),'logical_bytes':sum(r[1] for r in rows),
            'metadata_sha256':hashlib.sha256(json.dumps(rows,separators=(',',':')).encode()).hexdigest()}

def check(spec,previous=None):
    if spec.get('schema')!=1 or not isinstance(spec.get('plan_id'),str) or not spec['plan_id']:raise PlanError('plan_identity_required')
    if previous and previous.get('plan_id')!=spec['plan_id']:raise PlanError('plan_identity_changed')
    identities=[]
    for identity in spec.get('identities',[]):
        file=safe_path(identity['path'])
        if identity.get('field') not in {'space_id','restore_id','database','target_id'}:raise PlanError('identity_field_refused')
        if not file.is_file():raise PlanError('target_identity_missing')
        value=json.loads(file.read_text('utf-8-sig'))
        if not identity.get('expected') or value.get(identity['field'])!=identity['expected']:raise PlanError('target_identity_changed')
        identities.append({'path':str(file),'field':identity['field'],'expected':identity['expected'],'matched':True})
    if previous and previous.get('identities')!=identities:raise PlanError('identity_binding_changed')
    # Validate the complete graph before inventory: no copy may change any
    # protected source, including sources marked keep_external, in either order.
    normalized=[(safe_path(item['source']),safe_path(item['destination']),item.get('mode','copy_frozen'))
                for item in spec.get('components',[])]
    for _,destination,mode in normalized:
        if mode=='keep_external':continue
        for source,_,_ in normalized:
            if destination==source or destination in source.parents or source in destination.parents:
                raise PlanError('destination_protected_source_overlap')
    parts=[];seen=set();destinations=[];volumes={}
    for item in spec.get('components',[]):
        name=item['id']
        if name in seen:raise PlanError('duplicate_component')
        seen.add(name);source=safe_path(item['source']);destination=safe_path(item['destination']);mode=item.get('mode','copy_frozen')
        if mode not in {'copy_frozen','rebuild','keep_external'}:raise PlanError('unsupported_mode')
        if mode!='keep_external':
            if source==destination or source in destination.parents or destination in source.parents:raise PlanError('source_destination_overlap')
            if destination.exists():raise PlanError('destination_occupied_or_partial')
            if any(destination==other or destination in other.parents or other in destination.parents for other in destinations):raise PlanError('destination_overlap')
            destinations.append(destination)
        value=inventory(source)
        if previous:
            old=next((p for p in previous.get('components',[]) if p['id']==name),None)
            if not old or old['source']!=str(source) or old['destination']!=str(destination) or old['mode']!=mode or old['inventory']!=value:raise PlanError('source_or_mapping_changed')
        parts.append({'id':name,'mode':mode,'source':str(source),'destination':str(destination),'inventory':value})
        if mode!='keep_external':
            parent=destination.parent
            while not parent.exists():parent=parent.parent
            volume=parent.anchor;entry=volumes.setdefault(volume,{'free_bytes':shutil.disk_usage(parent).free,'required_bytes':0})
            entry['required_bytes']+=value['logical_bytes']
    if not parts:raise PlanError('components_required')
    if previous and {p['id'] for p in previous.get('components',[])}!=seen:raise PlanError('component_set_changed')
    factor=spec.get('space_factor',3);reserve=spec.get('reserve_bytes',5*1024**3)
    if not isinstance(factor,(int,float)) or factor<1 or not isinstance(reserve,int) or reserve<0:raise PlanError('space_policy_invalid')
    for value in volumes.values():
        value['budget_bytes']=int(value['required_bytes']*factor)+reserve
        if value['free_bytes']<value['budget_bytes']:raise PlanError('insufficient_space')
    return {'schema':1,'plan_id':spec['plan_id'],'read_only':True,'content_integrity_verified':False,
            'components':parts,'identities':identities,'volumes':volumes,
            'capacity_accounting':'per_component_logical_bytes_nested_sources_counted_again',
            'limit':'Metadata race detection only; not a content backup or application consistency proof.'}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['plan','check']);parser.add_argument('--spec',type=Path,required=True);parser.add_argument('--previous',type=Path);parser.add_argument('--output',type=Path);args=parser.parse_args()
    try:
        spec=json.loads(args.spec.read_text('utf-8-sig'))
        previous=json.loads(args.previous.read_text('utf-8-sig')) if args.previous else None
        if args.action=='check' and previous is None:raise PlanError('previous_plan_required')
        result=check(spec,previous)
        if args.output:
            private=Path(__file__).resolve().parents[2]/'var/private';output=safe_path(args.output)
            if not output.is_relative_to(private) or not output.parent.is_dir():raise PlanError('new_private_report_required')
            with output.open('x',encoding='utf-8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
        print(json.dumps({'passed':True,'read_only':True,'components':len(result['components']),'no_apply_supported':True}))
    except (PlanError,OSError,ValueError,KeyError,TypeError) as error:
        code=str(error) if isinstance(error,PlanError) else 'invalid_spec_or_filesystem'
        print(json.dumps({'passed':False,'code':code,'read_only':True}));raise SystemExit(2)
if __name__=='__main__':main()
