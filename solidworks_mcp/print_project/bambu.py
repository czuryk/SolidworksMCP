"""Bambu Studio projects: the local installation, the system presets,
the project settings in the shape the same version saves them, and the 3MF writer.

What a session with a game model learnt (17-18.12.2026):
- Bambu Studio looks the sub-objects of a 3MF up by id alone, not by p:path: with id 1 in every object file all
  50 objects got the mesh of the first. Ids are unique over the whole package (the parts, then their object).
- A 3MF marked BambuStudio without Metadata/project_settings.config crashes the command line (0xC0000005).
- The settings must have the shape of a project saved by the same version for the same printer: per filament one,
  three, four or eight entries (per_filament_stride of the template, found by comparing saved projects with two and
  three filaments), different_settings_to_system n + 2, flush_volumes_matrix extruders x n x n, wipe_tower_x/y one
  per plate.
- Process and filament values come from the system presets: the parent first, then include, then the own keys.
- Only app.version and presets.machine/process are read from BambuStudio.conf: it also holds access codes.
"""

from __future__ import annotations

import colorsys
import copy
import json
import os
import uuid
import zipfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

import numpy as np

TEMPLATES = Path(__file__).with_name('templates')
PRESET_META = {'type', 'name', 'inherits', 'from', 'setting_id', 'instantiation', 'include', 'filament_id',
               'description', 'compatible_printers', 'compatible_prints', 'renamed_from'}
# Process keys no preset of a chain sets: the code defaults of Bambu Studio.
CODE_DEFAULTS = {'brim_type': 'auto_brim', 'independent_support_layer_height': '1'}
EXECUTABLES = (r'C:\Program Files\Bambu Studio\bambu-studio.exe', r'C:\Program Files (x86)\Bambu Studio\bambu-studio.exe')


def installation():
    """{version, machine, process, system} of the local Bambu Studio, or {'missing': reason}."""
    root = Path(os.environ.get('APPDATA') or '') / 'BambuStudio'
    conf = root / 'BambuStudio.conf'
    if not conf.is_file():
        return {'missing': 'Bambu Studio not found (no %APPDATA%\\BambuStudio\\BambuStudio.conf)'}
    try:
        text = conf.read_text(encoding='utf-8', errors='replace')
        data = json.loads(text[text.index('{'):text.rindex('}') + 1])
    except (OSError, ValueError) as exc:
        return {'missing': f'BambuStudio.conf cannot be read: {exc}'}
    presets = data.get('presets') if isinstance(data.get('presets'), dict) else {}
    found = {'version': str((data.get('app') or {}).get('version') or ''), 'machine': presets.get('machine'),
             'process': presets.get('process'), 'system': str(root / 'system' / 'BBL')}
    executable = next((path for path in EXECUTABLES if Path(path).is_file()), None)
    if executable:
        found['executable'] = executable
    if not found['machine']:
        return {'missing': 'Bambu Studio has no printer chosen (presets.machine)'}
    return found


class Presets:
    """The system presets of Bambu Studio (system/BBL/{machine,process,filament}/*.json) by name."""

    def __init__(self, system):
        self.system, self._index = Path(system), None

    def index(self):
        if self._index is None:
            self._index = {}
            for kind in ('machine', 'process', 'filament'):
                folder = self.system / kind
                for path in (folder.glob('*.json') if folder.is_dir() else []):
                    try:
                        data = json.loads(path.read_text(encoding='utf-8'))
                    except (OSError, ValueError):
                        continue
                    self._index[(kind, data.get('name'))] = data
        return self._index

    def has(self, kind, name):
        return (kind, name) in self.index()

    def flatten(self, kind, name):
        """Every key of a preset: the parent chain first, then include, then its own keys."""
        data = self.index()[(kind, name)]
        out = {}
        if data.get('inherits'):
            out.update(self.flatten(kind, data['inherits']))
        for included in data.get('include') or []:
            out.update(self.flatten(kind, included))
        out.update({key: value for key, value in data.items() if key not in PRESET_META})
        return out


def templates():
    """{printer: template} of the bundled templates (and of a template_3mf a call names)."""
    found = {}
    for path in sorted(TEMPLATES.glob('*.json')):
        data = json.loads(path.read_text(encoding='utf-8'))
        found[data['config']['printer_settings_id']] = {**data, 'path': str(path)}
    return found


def derived_template(printer, bundled, presets):
    """A template for a system printer preset that no bundled template covers, or None.

    The MCP check of 6.46.0rc58 found Bambu Studio set to the H2D 0.6 nozzle while only the 0.4 one is bundled, so no
    export wrote a project. A printer of the same model (printer_model) and number of extruders saves the same keys
    in the same shape, so a bundled template of that model gives the shape and the flattened machine preset of the
    printer its values; default_process is the process Bambu Studio offers for it.
    """
    if presets is None or not printer or not presets.has('machine', printer):
        return None
    machine = presets.flatten('machine', printer)
    for name, template in sorted(bundled.items()):
        config = template['config']
        if (config.get('printer_model') != machine.get('printer_model')
                or len(config.get('nozzle_diameter') or []) != len(machine.get('nozzle_diameter') or [])):
            continue
        derived = copy.deepcopy(template)
        for key, value in machine.items():
            if key in derived['config']:
                derived['config'][key] = _norm(value, derived['config'][key])
        derived['config']['printer_settings_id'] = printer
        derived.update(derived_from=name, default_process=machine.get('default_print_profile'))
        return derived
    return None


def template_from_3mf(path, bundled):
    """A template from a project saved by Bambu Studio: its settings; the strides of a bundled template of the same
    printer, else derived from the number of filaments it holds."""
    with zipfile.ZipFile(path) as archive:
        config = json.loads(archive.read('Metadata/project_settings.config'))
    known = bundled.get(config.get('printer_settings_id'))
    count = len(config.get('filament_settings_id') or []) or 1
    if known:
        stride, special = known['per_filament_stride'], known['special']
    else:
        special = {'different_settings_to_system': 'n+2', 'flush_volumes_matrix': 'e*n*n',
                   'flush_volumes_vector': 'e*n', 'filament_nozzle_map': 'n', 'wipe_tower_x': 'plates',
                   'wipe_tower_y': 'plates'}
        stride = {key: len(value) // count for key, value in config.items()
                  if isinstance(value, list) and key.startswith('filament') and key not in special
                  and value and len(value) % count == 0} if count > 1 else {}
    index = next((i for i, name in enumerate(config.get('filament_settings_id') or []) if 'PLA' in name), 0)
    return {'config': config, 'per_filament_stride': stride, 'special': special, 'template_filament_index': index,
            'path': str(path), '_note': 'template_3mf'}


def _special_size(rule, n, plates, extruders):
    return {'n+2': n + 2, '2*n*n': 2 * n * n, 'e*n*n': extruders * n * n, '2*n': 2 * n, 'e*n': extruders * n,
            'n': n, 'plates': plates}[rule]


def _norm(new, old):
    """A preset value in the form Bambu Studio saves it (the template value shows the form)."""
    if isinstance(old, list):
        if not isinstance(new, list):
            new = [new]
        if len(new) != len(old) and len(set(new)) == 1 and old:
            new = new[:1] * len(old)
        if len(new) != len(old):
            return new
        return [_norm(a, b) for a, b in zip(new, old)]
    if isinstance(new, list) and len(new) == 1:
        new = new[0]
    if isinstance(old, str) and isinstance(new, str):
        try:
            if float(new.rstrip('%')) == float(old.rstrip('%')):
                return old
            if old.endswith('%') and not new.endswith('%'):
                return '%g%%' % float(new)
        except ValueError:
            pass
    return new


def flush_volume(source, target, nozzle_volume):
    """Purge volume (mm3) of a change from colour source to target (#rrggbb): the colour model of Bambu Studio (HSV
    distance and luminance) with a 20 % margin, plus the nozzle volume, at most 800."""
    f = [int(source[i:i + 2], 16) / 255. for i in (1, 3, 5)]
    t = [int(target[i:i + 2], 16) / 255. for i in (1, 3, 5)]
    if f == t:
        return int(60 + nozzle_volume)
    hf, sf, vf = colorsys.rgb_to_hsv(*f)
    ht, st, vt = colorsys.rgb_to_hsv(*t)
    dx = np.cos(2 * np.pi * hf) * sf * vf - np.cos(2 * np.pi * ht) * st * vt
    dy = np.sin(2 * np.pi * hf) * sf * vf - np.sin(2 * np.pi * ht) * st * vt
    hs = min(1.2, float(np.hypot(dx, dy)))
    lf, lt = .3 * f[0] + .59 * f[1] + .11 * f[2], .3 * t[0] + .59 * t[1] + .11 * t[2]
    if lt >= lf:
        lumi = (lt - lf) ** .7 * 560.
    else:
        lumi = (lf - lt) * 80.
        hs = min(.67 * vt + .33 * vf, hs)
    hsf = 230. * hs
    value = np.sqrt(hsf ** 2 + lumi ** 2 + hsf * lumi)
    return int(min(max(1.2 * value, 140.) + nozzle_volume, 800.))


def nozzle_volumes(config, extruders):
    """The volume of the standard hotend of each extruder."""
    out = []
    for number in range(1, extruders + 1):
        values = [float(v) for v, extruder, variant in zip(config.get('nozzle_volume') or [],
                                                           config.get('printer_extruder_id') or [],
                                                           config.get('printer_extruder_variant') or [])
                  if extruder == str(number) and 'Standard' in variant]
        out.append(values[0] if values else 130.)
    return out


def project_config(template, colours, plates, towers, presets=None, process=None, filament=None):
    """The project settings for len(colours) filaments of the template's filament (or filament, a system preset),
    process (a system preset) and plates plates; towers {plate index: (x, y)} of the prime towers."""
    config = copy.deepcopy(template['config'])
    n, notes = len(colours), []
    extruders = max(1, len(config.get('nozzle_diameter') or ['0.4']))
    if process and presets is not None and presets.has('process', process):
        for key, value in presets.flatten('process', process).items():
            if key in config:
                config[key] = _norm(value, config[key])
        config.update({key: value for key, value in CODE_DEFAULTS.items() if key in config})
        config['print_settings_id'] = process
        # compatible_printers is preset metadata (not flattened); the project keeps it as print_compatible_printers.
        compatible = presets.index()[('process', process)].get('compatible_printers')
        if compatible and 'print_compatible_printers' in config:
            config['print_compatible_printers'] = list(compatible)
        if compatible and config.get('printer_settings_id') not in compatible:
            notes.append(f"process {process!r} is not made for {config.get('printer_settings_id')!r}")
    elif process:
        notes.append(f'process {process!r} is not a system preset here: the template process is kept')
    source = int(template.get('template_filament_index') or 0)
    names = config.get('filament_settings_id') or []
    flattened = None
    if filament and filament != (names[source] if source < len(names) else None):
        if presets is not None and presets.has('filament', filament):
            flattened = presets.flatten('filament', filament)
        else:
            notes.append(f'filament {filament!r} is not a system preset here: the template filament is used')
    for key, stride in template['per_filament_stride'].items():
        if key not in config or not isinstance(config[key], list):
            continue
        block = config[key][source * stride:(source + 1) * stride]
        if flattened is not None and key in flattened:
            block = _norm(flattened[key], block)
            block = (block if isinstance(block, list) else [block])[:stride]
        config[key] = list(block) * n
    if flattened is not None:
        config['filament_settings_id'] = [filament] * n
    config['filament_colour'] = list(colours)
    if 'filament_multi_colour' in config:
        config['filament_multi_colour'] = list(colours)
    if 'filament_self_index' in config:
        stride = template['per_filament_stride'].get('filament_self_index', 1)
        config['filament_self_index'] = [str(i + 1) for i in range(n) for _ in range(stride)]
    special = template['special']
    sizes = {key: _special_size(rule, n, plates, extruders) for key, rule in special.items()}
    if 'different_settings_to_system' in config:
        config['different_settings_to_system'] = [''] * sizes['different_settings_to_system']
    if 'filament_nozzle_map' in config:
        config['filament_nozzle_map'] = ['0'] * sizes['filament_nozzle_map']
    if 'flush_volumes_vector' in config:
        config['flush_volumes_vector'] = ['140'] * sizes['flush_volumes_vector']
    if 'flush_volumes_matrix' in config:
        volumes = nozzle_volumes(config, extruders)
        per = max(1, sizes['flush_volumes_matrix'] // max(1, n * n))
        config['flush_volumes_matrix'] = [str(0 if i == j else flush_volume(colours[i], colours[j], volume))
                                          for volume in (volumes + volumes[-1:] * per)[:per]
                                          for i in range(n) for j in range(n)]
    for axis, index in (('wipe_tower_x', 0), ('wipe_tower_y', 1)):
        if axis in config:
            default = config[axis][0] if config[axis] else '165'
            config[axis] = ['%g' % towers[p][index] if p in towers else default for p in range(plates)]
    check_config(config, template, n, plates, extruders)
    return config, notes


def check_config(config, template, n, plates, extruders):
    """The settings have the template's keys, types and array sizes scaled to n filaments and plates plates."""
    shape = template['config']
    if set(config) != set(shape):
        raise ValueError(f'project settings keys differ from the template: {sorted(set(config) ^ set(shape))[:8]}')
    sizes = {key: _special_size(rule, n, plates, extruders) for key, rule in template['special'].items()}
    for key, value in config.items():
        if type(value) is not type(shape[key]):
            raise ValueError(f'project setting {key} has another type than in the template')
        if isinstance(value, list):
            want = sizes.get(key, (template['per_filament_stride'].get(key, 0) * n) or len(shape[key]))
            if len(value) != want or not all(isinstance(item, str) for item in value):
                raise ValueError(f'project setting {key} has {len(value)} entries, the shape wants {want}')


# ---------------------------------------------------------------------------------------------------- 3MF writer
MODEL_HEAD = ('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
              'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" '
              'xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" '
              'xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">\n')


def _attr(text):
    return escape(str(text), {'"': '&quot;'})


def _fmt(value):
    return ('%.7g' % value) if abs(value) > 1e-9 else '0'


def transform_text(matrix):
    """4 x 4 (column vectors) as a 3MF transform (row vectors, 4 x 3)."""
    r, t = matrix[:3, :3], matrix[:3, 3]
    return ' '.join(_fmt(v) for v in [r[0, 0], r[1, 0], r[2, 0], r[0, 1], r[1, 1], r[2, 1], r[0, 2], r[1, 2],
                                      r[2, 2], t[0], t[1], t[2]])


def _mesh_xml(identifier, vertices, faces):
    points = '\n'.join('     <vertex x="%s" y="%s" z="%s"/>' % (_fmt(a), _fmt(b), _fmt(c)) for a, b, c in vertices)
    triangles = '\n'.join('     <triangle v1="%d" v2="%d" v3="%d"/>' % (a, b, c) for a, b, c in faces)
    return ('  <object id="%d" p:UUID="%s" type="model">\n   <mesh>\n    <vertices>\n%s\n    </vertices>\n'
            '    <triangles>\n%s\n    </triangles>\n   </mesh>\n  </object>\n' % (identifier, uuid.uuid4(), points,
                                                                             triangles))


def indexed(triangles):
    """(vertices, faces) of a triangle soup, equal vertices welded."""
    flat = np.asarray(triangles, float).reshape(-1, 3)
    vertices, inverse = np.unique(np.round(flat, 6), axis=0, return_inverse=True)
    return vertices, inverse.reshape(-1, 3)


def write_project(path, objects, plates, config, title):
    """objects [{name, parts [{name, triangles (object frame), filament}], settings, plate, item (4x4 on the plate),
    assembled (4x4)}]; plates [{name}]. Ids are unique over the package: the parts of an object, then the object."""
    files, rels, resources, build, settings, assemble = {}, [], [], [], [], []
    next_id = 0
    for number, entry in enumerate(objects, 1):
        part_ids = list(range(next_id + 1, next_id + 1 + len(entry['parts'])))
        object_id = part_ids[-1] + 1
        next_id = object_id
        sub = '3D/Objects/object_%d.model' % number
        meshes = [indexed(part['triangles']) for part in entry['parts']]
        files[sub] = (MODEL_HEAD + ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n' +
                      ''.join(_mesh_xml(pid, *mesh) for pid, mesh in zip(part_ids, meshes)) +
                      ' </resources>\n <build/>\n</model>\n')
        rels.append(' <Relationship Target="/%s" Id="rel-%d" '
                    'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>' % (sub, number))
        components = ''.join('    <component p:path="/%s" objectid="%d" p:UUID="%s" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
                             % (sub, pid, uuid.uuid4()) for pid in part_ids)
        resources.append('  <object id="%d" p:UUID="%s" type="model">\n   <components>\n%s   </components>\n  </object>\n'
                         % (object_id, uuid.uuid4(), components))
        build.append('  <item objectid="%d" p:UUID="%s" transform="%s" printable="1"/>\n'
                     % (object_id, uuid.uuid4(), transform_text(entry['item'])))
        lines = ['  <object id="%d">' % object_id, '    <metadata key="name" value="%s"/>' % _attr(entry['name']),
                 '    <metadata key="extruder" value="%d"/>' % entry['parts'][0]['filament']]
        lines += ['    <metadata key="%s" value="%s"/>' % (_attr(k), _attr(v)) for k, v in entry['settings'].items()]
        lines.append('    <metadata face_count="%d"/>' % sum(len(mesh[1]) for mesh in meshes))
        for pid, part, mesh in zip(part_ids, entry['parts'], meshes):
            lines += ['    <part id="%d" subtype="normal_part">' % pid,
                      '      <metadata key="name" value="%s"/>' % _attr(part['name']),
                      '      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>']
            if len(entry['parts']) > 1:
                lines.append('      <metadata key="extruder" value="%d"/>' % part['filament'])
            lines += ['      <mesh_stat face_count="%d" edges_fixed="0" degenerate_facets="0" facets_removed="0" '
                      'facets_reversed="0" backwards_edges="0"/>' % len(mesh[1]), '    </part>']
        lines.append('  </object>')
        settings.append('\n'.join(lines))
        assemble.append('   <assemble_item object_id="%d" instance_id="0" transform="%s" offset="0 0 0" />'
                        % (object_id, transform_text(entry['assembled'])))
        assemble += ['   <assemble_item object_id="%d" volume_id="%d" transform="1 0 0 0 1 0 0 0 1 0 0 0" />'
                     % (object_id, volume) for volume in range(len(entry['parts']))]
        entry['object_id'] = object_id
    plate_xml, identify = [], 100
    for index, plate in enumerate(plates):
        lines = ['  <plate>', '    <metadata key="plater_id" value="%d"/>' % (index + 1),
                 '    <metadata key="plater_name" value="%s"/>' % _attr(plate['name']),
                 '    <metadata key="locked" value="false"/>',
                 '    <metadata key="filament_map_mode" value="Auto For Flush"/>']
        for entry in objects:
            if entry['plate'] == index:
                identify += 1
                lines += ['    <model_instance>', '      <metadata key="object_id" value="%d"/>' % entry['object_id'],
                          '      <metadata key="instance_id" value="0"/>',
                          '      <metadata key="identify_id" value="%d"/>' % identify, '    </model_instance>']
        lines.append('  </plate>')
        plate_xml.append('\n'.join(lines))
    version = config.get('version', '')
    files['3D/3dmodel.model'] = (
        MODEL_HEAD + ' <metadata name="Application">BambuStudio-%s</metadata>\n' % _attr(version) +
        ' <metadata name="BambuStudio:3mfVersion">1</metadata>\n'
        ' <metadata name="Title">%s</metadata>\n' % _attr(title) +
        ' <metadata name="CreationDate">%s</metadata>\n' % date.today().isoformat() +
        ' <resources>\n' + ''.join(resources) + ' </resources>\n <build p:UUID="%s">\n' % uuid.uuid4() +
        ''.join(build) + ' </build>\n</model>\n')
    files['3D/_rels/3dmodel.model.rels'] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships '
        'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n' + '\n'.join(rels) +
        '\n</Relationships>\n')
    files['Metadata/model_settings.config'] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n' + '\n'.join(settings) + '\n' + '\n'.join(plate_xml) +
        '\n  <assemble>\n' + '\n'.join(assemble) + '\n  </assemble>\n</config>\n')
    files['[Content_Types].xml'] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Types '
        'xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        ' <Default Extension="png" ContentType="image/png"/>\n'
        ' <Default Extension="gcode" ContentType="text/x.gcode"/>\n</Types>\n')
    files['_rels/.rels'] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships '
        'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>\n')
    # Without the project settings the Bambu Studio command line crashes on a file marked BambuStudio.
    files['Metadata/project_settings.config'] = json.dumps(config, indent=4, ensure_ascii=False)
    files['Metadata/slice_info.config'] = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<config>\n  <header>\n'
        '    <header_item key="X-BBL-Client-Type" value="slicer"/>\n'
        '    <header_item key="X-BBL-Client-Version" value="%s"/>\n  </header>\n</config>\n' % _attr(version))
    order = (['[Content_Types].xml', '_rels/.rels', '3D/3dmodel.model', '3D/_rels/3dmodel.model.rels'] +
             sorted((name for name in files if name.startswith('3D/Objects/')),
                    key=lambda name: int(name.rsplit('_', 1)[1].split('.')[0])) +
             ['Metadata/project_settings.config', 'Metadata/model_settings.config', 'Metadata/slice_info.config'])
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in order:
            archive.writestr(name, files[name])
