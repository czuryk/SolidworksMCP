"""Opt-in create/save/reopen/edit/inspect/export qualification at 128/256/512 nodes, and at the limit of 1024.

The family plain proves the limit itself (--counts 1024 --families plain): a box per node, joined in groups of 32, one box
of every group follows H. In blocks every box follows H: the same count costs gigabytes of SolidWorks and an hour."""

import argparse
import hashlib
import json

from live_improvement_support import run_script
from solidworks_mcp.shape_program import run_program


GROUP=32


def plain(count):
    groups=-(-(count-1)//(GROUP+1))
    rods=count-1-groups
    return f"""H=model.parameter("H",5)
groups=[]
for g in range({groups}):
    rods=[]
    for i in range({GROUP}*g,min({GROUP}*(g+1),{rods})):
        h=H if i%{GROUP}==7 else 5
        rods.append(model.rounded_prism("Rod"+str(i),1.2,h+.1*(i%3)+.1*(i%4),1+.1*(i%3),0,center=(i,(h+.1*(i%4)-.1*(i%3))/2,0)))
    groups.append(model.combine("Group"+str(g),rods,expected_bodies=1))
model.combine("Frame",groups,expected_bodies=1)
"""


def program(count,family):
    if family=='plain':
        code=plain(count)
        assert len(run_program(code)['nodes'])==count
        return code
    prefix='H=model.parameter("H",5)\nparts=[]\n'
    if family=='lattice':
        prefix+=f'parts.append(model.rounded_prism("Platform",{count},3,1,0,center=({(count-3)/2},0,0),axis="Y"))\n'
    rods=count-2 if family=='lattice' else count-1
    if family=='blocks':
        # No two neighbours share a plane; every box follows H.
        body=('model.rounded_prism("Rod"+str(i),1.2,H+.1*(i%3)+.1*(i%4),1+.1*(i%3),0,'
              'center=(i,(H+.1*(i%4)-.1*(i%3))/2,0))')
    elif family in {'straight','lattice'}:
        body='model.tube("Rod"+str(i),[(i,0,0),(i,H,0)],.65)'
    elif family=='curved':
        body='model.tube("Rod"+str(i),[(i,0,0),(i+.15,H/2,0),(i,H,0)],.65)'
    else:
        body='model.sectioned_solid("Rod"+str(i),[(0,.65,.7),(H,.65,.7)],center_xz=(i,0))'
    code=prefix+f'for i in range({rods}):\n    parts.append({body})\nmodel.combine("Frame",parts,expected_bodies=1)\n'
    assert len(run_program(code)['nodes'])==count
    return code


async def acceptance(run,args):
    await run.ready()
    for topic in ('index','all','limits'):
        data=(await run.call('model_api_lookup',{'topic':topic}))['data']
        assert data['limits']['max_components']==1024,data
    invalid=program(1024,'straight').replace('range(1023)','range(1024)')
    rejected=await run.call('execute_model_code',{'mode':'create','code':invalid,
        'output_path':str(run.output/'Rejected1025.SLDPRT'),'observe':False},allow_failure=True)
    assert not rejected['success'] and rejected['data']['error']['code']=='PROGRAM_LIMIT',rejected
    assert not (run.output/'Rejected1025.SLDPRT').exists()
    for count in args.counts:
        for family in args.families:
            code=program(count,family)
            path=run.output/f'Limit_{count}_{family}.SLDPRT'
            path.with_suffix('.py').write_text(code,encoding='utf-8')
            analyzed=await run.call('execute_model_code',{'mode':'analyze','code':code})
            assert analyzed['data']['component_count']==count
            created=await run.call('execute_model_code',{'mode':'create','code':code,'output_path':str(path),'observe':False})
            await run.expert('close_document',document_path=str(path),save=False)
            context=await run.context(path)
            assert context['component_count']==count,context
            baseline=await run.inspect(path,context['revision'])
            for height in (5.5,5.):
                edited=await run.call('execute_model_code',{'mode':'edit','document_path':str(path),
                    'expected_revision':context['revision'],'parameters':{'H':height},'observe':False})
                context=await run.context()
                facts=await run.inspect(path,context['revision'])
                assert len(facts['bodies'])==1,facts
            assert abs(sum(b['volume'] for b in facts['bodies'])-sum(b['volume'] for b in baseline['bodies']))<.001
            await run.call('export_model',{'document_path':str(path),'expected_revision':context['revision'],
                'directory':str(run.output/f'Export_{count}_{family}'),'expected_bodies':['Frame'],'mesh_cleanup':'none'})
            await run.expert('close_document',document_path=str(path),save=False)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True)
    parser.add_argument('--counts',type=int,nargs='+',default=[128,256,512],choices=[128,256,512,1024])
    parser.add_argument('--families',nargs='+',default=['straight','curved','loft','lattice'],
                        choices=['straight','curved','loft','lattice','blocks','plain'])
    run_script(acceptance,parser.parse_args())
