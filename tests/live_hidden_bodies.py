"""Live: hidden solid bodies in the tessellation tools (6.44.0rc2), SW2026.

    python tests/live_hidden_bodies.py --output D:/.../hidden_a

A part of two prisms from a shape program: Main (x -20..20, y 0..10, z -10..10) and Ghost (x 45..55, y 0..10,
z -5..5); Ghost is hidden after the build and the part saved. The reference mesh is Main alone (reference.stl).
By default every tool takes the visible bodies and names the hidden one it left out:
- compare_mesh: hidden_bodies_left_out [Ghost], model_to_reference max about 0, no MODEL_OUTSIDE_REFERENCE cluster
  and no CREASE_EXTRA (6.44.0rc1 through MCP: a cluster 35 mm deep and 12 CREASE_EXTRA on Ghost); an exclude zone
  {body: Ghost} still resolves to the box of the hidden body;
- section_reference (plane Y 5): bodies [Main], max about 0; with bodies=[Ghost] the hidden body is cut (named);
- probe_model sections (plane Y 5): Main only; a ray down onto Ghost hits nothing (as before: rays take the
  visible bodies);
- probe_reference render beside the model and compare_reference(source='native') of the front view: Main only.
The report is <output>/report.json.
"""
from live_common import call, expert, python, run  # noqa: E402

PROGRAM = """model.rounded_prism('Main', 40, 20, 10, 0, center=(0, 5, 0), axis='Y')       # x -20..20, y 0..10, z -10..10
model.rounded_prism('Ghost', 10, 10, 10, 0, center=(50, 5, 0), axis='Y')     # x 45..55, hidden after the build
"""
HIDE = """import json
from solidworks_mcp.automation.com_utils import com_get
automation._find_body(doc, 'Ghost').HideBody(True)
doc.GraphicsRedraw2()
print(json.dumps({str(com_get(b, 'Name')): bool(com_get(b, 'Visible')) for b in automation._get_solid_bodies(doc)}))
"""
PLANE = {'axis': 'Y', 'offset_mm': 5}
SECTION_KEYS = ('bodies', 'hidden_bodies_left_out', 'model_to_reference')


async def data(name, arguments, tool=call):
    """The data of a successful call."""
    result, _, text = await tool(name, arguments)
    assert result.get('success'), text[:3000]
    return result['data']


async def main(output, report, save):
    import trimesh
    from tests.test_task_fixes import box, subdivided
    path = str(output / 'hidden.SLDPRT')
    reference = str(output / 'reference.stl')
    trimesh.Trimesh(**trimesh.triangles.to_kwargs(subdivided(box([-20, 0, -10], [20, 10, 10]), 2))).export(reference)
    built = await data('execute_model_code', {'mode': 'create', 'code': PROGRAM, 'output_path': path})
    report['build'] = {key: built.get(key) for key in ('status', 'revision')}
    report['visibility'] = await python(HIDE)
    assert report['visibility'] == {'Main': True, 'Ghost': False}, report['visibility']
    await data('save_document', {}, expert)
    save()

    compared = await data('compare_mesh', {'document_path': path, 'reference_mesh': reference, 'views': ['front']})
    report['compare_mesh'] = {key: compared.get(key) for key in ('hidden_bodies_left_out', 'model_to_reference',
                                                                 'cluster_counts', 'finding_counts')}
    save()
    assert compared.get('hidden_bodies_left_out') == ['Ghost'], compared
    assert compared['model_to_reference']['max_mm'] < .05, compared
    assert not [c for c in compared['clusters'] if c['kind'] == 'MODEL_OUTSIDE_REFERENCE'], compared
    assert not [f for f in compared['findings'] if f['kind'] == 'CREASE_EXTRA'], compared
    # A zone may still name the hidden body: its box comes from its own tessellation.
    zoned = await data('compare_mesh', {'document_path': path, 'reference_mesh': reference, 'views': ['front'],
                                        'exclude': [{'body': 'Ghost', 'label': 'old body'}]})
    report['compare_mesh_zone'] = {key: zoned.get(key) for key in ('hidden_bodies_left_out', 'model_to_reference')}
    assert zoned.get('hidden_bodies_left_out') == ['Ghost'] and zoned['model_to_reference']['max_mm'] < .05, zoned

    section = await data('section_reference', {'document_path': path, 'reference_mesh': reference, 'plane': PLANE})
    named = await data('section_reference', {'document_path': path, 'reference_mesh': reference, 'plane': PLANE,
                                             'bodies': ['Ghost']})
    report['section_reference'] = {'default': {key: section.get(key) for key in SECTION_KEYS},
                                   'named': {key: named.get(key) for key in SECTION_KEYS}}
    save()
    assert section['bodies'] == ['Main'] and section.get('hidden_bodies_left_out') == ['Ghost'], section
    assert section['model_to_reference']['max_mm'] < .05, section
    assert named['bodies'] == ['Ghost'] and 'hidden_bodies_left_out' not in named, named
    assert named['model_to_reference']['max_mm'] > 20, named

    probed = await data('probe_model', {'mode': 'sections', 'document_path': path, 'plane': PLANE, 'image': False})
    rays = await data('probe_model', {'mode': 'rays', 'document_path': path,
                                      'rays': [{'origin': [50, 30, 0], 'direction': [0, -1, 0]},
                                               {'origin': [0, 30, 0], 'direction': [0, -1, 0]}]})
    report['probe_model'] = {'sections': [item['body'] for item in probed['bodies']],
                             'sections_hidden': probed.get('hidden_bodies_left_out'),
                             'rays_hit': rays.get('rays_hit'), 'rays_hidden': rays.get('hidden_bodies_left_out')}
    save()
    assert report['probe_model'] == {'sections': ['Main'], 'sections_hidden': ['Ghost'], 'rays_hit': 1,
                                     'rays_hidden': ['Ghost']}, report['probe_model']

    rendered = await data('probe_reference', {'reference_mesh': reference, 'mode': 'render', 'document_path': path,
                                              'views': ['front']})
    silhouette = await data('compare_reference', {'image_path': reference, 'view': 'front', 'document_path': path,
                                                  'source': 'native'})
    report['probe_reference'] = rendered.get('hidden_bodies_left_out')
    report['compare_reference'] = {key: silhouette.get(key) for key in ('bodies', 'hidden_bodies_left_out', 'iou')}
    save()
    assert rendered.get('hidden_bodies_left_out') == ['Ghost'], rendered
    assert silhouette['bodies'] == ['Main'] and silhouette.get('hidden_bodies_left_out') == ['Ghost'], silhouette
    assert silhouette['iou'] > .98, silhouette
    report['status'] = 'HIDDEN_BODIES_PASS'


if __name__ == '__main__':
    run(main, __doc__)
