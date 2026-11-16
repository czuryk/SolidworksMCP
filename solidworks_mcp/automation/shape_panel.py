"""Native surface_panel: its section swept along an arc about the axis.

A rectangular panel is one sweep. A frame is two sweeps, the outline and the opening, and one
body cut inside the same component, so the program sees a single component either way. The
path and the section are equation curves that carry every value: no native dimension, no body
move and no equation-manager entry, and a definition edit rewrites the curves in place.
"""

from .com_utils import com_get, typed, create_select_data, resolve_solidworks_constant


def build_surface_panel(c, spec):
    """Build one surface_panel component with the compiler c from its planned spec."""
    from .shape_parametric import persist
    doc, name = c.doc, spec['id']
    c.stage = 'parametric_panel_sweep'
    sweeps = spec['panel']['sweeps']
    made = []
    for sweep in sweeps:
        result = c.a.create_sweep_feature(path_sketch=sweep['path'], profile_sketch=sweep['profile'],
                                          profile_type='sketch', body_name=sweep['body'],
                                          feature_name=sweep['feature'], merge=False, unit='mm')
        c.require(result.get('success'), result.get('message', 'Panel sweep failed'), 'NATIVE_PANEL_FAILED',
                  sweep=sweep['feature'], path=sweep['path'], profile=sweep['profile'])
        made.append(result)
    if len(sweeps) == 1:
        c.components[name] = {'feature': name, 'bodies': [name], 'face_count': made[0]['data']['face_count']}
        return
    outline, opening = sweeps
    for sweep in sweeps:
        c.feature_refs[sweep['feature']] = persist(doc, c.a._find_feature(doc, sweep['feature']))
    untouched = c.body_names() - {outline['body'], opening['body']}
    doc.ClearSelection2(True)
    for index, (body_name, mark) in enumerate(((outline['body'], 1), (opening['body'], 2))):
        body = c.a._find_body(doc, body_name)
        c.require(body is not None and bool(typed(body, 'IBody2').Select2(index > 0, create_select_data(doc, mark))),
                  'Cannot select a panel body: ' + body_name, 'NATIVE_PANEL_FAILED')
    try:
        feature = typed(doc.FeatureManager, 'IFeatureManager').InsertCombineFeature(
            resolve_solidworks_constant('SWBODYCUT'), None, None)
    except Exception as exc:
        from .com_utils import is_rpc_disconnect
        from ..shape_program import ProgramError
        raise ProgramError('RPC_CONNECTION_LOST' if is_rpc_disconnect(exc) else 'NATIVE_PANEL_FAILED', str(exc),
                           component=name, stage=c.stage, com_method='InsertCombineFeature',
                           com_hresult=getattr(exc, 'hresult', None)) from exc
    c.require(feature is not None, 'The opening of the panel frame could not be cut from its outline',
              'NATIVE_PANEL_FAILED')
    feature.Name = name
    result = [b for b in c.bodies() if str(com_get(b, 'Name')) not in untouched]
    c.require(len(result) == 1 and int(com_get(result[0], 'GetFaceCount')) > 0,
              f'A panel frame is one body; the cut left {len(result)}', 'NATIVE_PANEL_FAILED',
              actual_bodies=len(result))
    result[0].Name = name
    doc.ClearSelection2(True)
    # The two sweeps own no faces once the cut has consumed them, like the inputs of a combine.
    c.components[name] = {'feature': name, 'bodies': [name], 'face_count': int(com_get(result[0], 'GetFaceCount')),
                          'internal_boolean': True}
