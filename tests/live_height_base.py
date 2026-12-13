"""Live: the quadratic base of probe_model height_map (6.44.0rc8) on
SW2026.

    python tests/live_height_base.py --output D:/.../height_base_a

The cylinder of outputs/mcp642/check_probe.py built natively: r 20 along Z, a niche 3 mm deep in its crest. A frame
looking down on a 27 mm box over the niche, native rays:
- base="plane" (as before): a BUMP on the crest, RECESS regions on the flanks, the niche read less than 1 mm deep;
- base="quadratic": the niche the only region off the box edge, 3 mm deep; the regions at the box edge are slivers
  under 0.5 mm; the radius of the base across the cylinder 15..22 mm (a crest), none along its axis;
- the draft of the same program (source="draft") gives the same regions and the radius within 0.5 mm.
The report is <output>/report.json; the part is closed and deleted.
"""
from live_common import call, run  # noqa: E402

PROGRAM = ("body = model.revolve('Body', [(0, 20), (60, 20)], axis='Z')\n"
           "top = model.plane('Top20', origin=(0, 20, 0), normal=(0, 1, 0))\n"
           "lamp = model.outline('LampOutline', top, [('line', (-6, -34), (6, -34)), ('line', (6, -34), (6, -26)), "
           "('line', (6, -26), (-6, -26)), ('line', (-6, -26), (-6, -34))])\n"
           "model.recess('Lamp', body, lamp, depth=3, draft=20)\n")
FRAME = {'origin': [0, 30, 30], 'u': [1, 0, 0], 'v': [0, 0, 1]}
BOX = [-13.5, 13.5, -13.5, 13.5]


def brief(data):
    base = data.get('base_surface') or data.get('base_plane')
    return {'base': base, 'features': [{key: item.get(key) for key in ('kind', 'area_mm2', 'max_mm', 'size_mm',
                                                                        'at_box_edge')} for item in data['features']],
            'rays_cast': data.get('rays_cast')}


async def main(output, report, save):
    path = str(output / 'cylinder.SLDPRT')
    created, wall, text = await call('execute_model_code', {'mode': 'create', 'output_path': path, 'code': PROGRAM,
                                                            'observe': False})
    assert created.get('success'), text[:3000]
    report['create_sec'] = wall
    revision = created['data']['revision']
    for base in ('plane', 'quadratic'):
        for source in ('native', 'draft'):
            arguments = {'mode': 'height_map', 'source': source, 'document_path': path, 'frame': FRAME, 'box': BOX,
                         'step_mm': .25, 'image': False, 'base': base, 'directory': str(output / 'probe')}
            if source == 'native':
                arguments['expected_revision'] = revision
            result, wall, text = await call('probe_model', arguments)
            assert result.get('success'), text[:3000]
            report[f'{base}_{source}'] = {**brief(result['data']), 'wall_sec': wall}
            save()
    plane = report['plane_native']
    kinds = [item['kind'] for item in plane['features']]
    assert 'BUMP' in kinds and kinds.count('RECESS') >= 3, plane
    inner_plane = [item for item in plane['features'] if not item.get('at_box_edge')]
    assert max(item['max_mm'] for item in inner_plane if item['kind'] == 'RECESS') < 1, plane
    for source in ('native', 'draft'):
        quadratic = report[f'quadratic_{source}']
        inner = [item for item in quadratic['features'] if not item.get('at_box_edge')]
        assert [item['kind'] for item in inner] == ['RECESS'], quadratic
        assert abs(inner[0]['max_mm'] - 3) < .1, quadratic
        assert all(item['max_mm'] < .5 for item in quadratic['features'] if item.get('at_box_edge')), quadratic
        across, along = quadratic['base']['radii']
        assert 15 < across['radius_mm'] < 22 and along['radius_mm'] is None, quadratic['base']
    native, draft = report['quadratic_native'], report['quadratic_draft']
    report['radius_native_minus_draft'] = round(native['base']['radii'][0]['radius_mm'] -
                                                draft['base']['radii'][0]['radius_mm'], 4)
    save()
    assert abs(report['radius_native_minus_draft']) < .5, report
    report['status'] = 'HEIGHT_BASE_PASS'


if __name__ == '__main__':
    run(main, __doc__)
