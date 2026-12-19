"""Print files of a delivery: STL of every body in its print orientation
and, when Bambu Studio is installed, one Bambu Studio project with every body on plates by colour.

18.12.2026: to send six parts (50 objects, 10 colours) to a Bambu Lab H2D the agent wrote about 800 lines of its own
(orientation per body, twelve plates, a 3MF writer with the project settings). export_model now does it:
- print/stl/<body>.stl: the body turned onto its print face (the program's model.print_settings down, else the flat
  face with the least overhang and the most contact), the long side along X, bottom on z = 0, centre at x = y = 0;
- print/<title>.3mf: objects (a body, a model.print_group of several, a model.print_option), one filament per colour
  (the appearance of the body), plates by colour, multi-colour objects on AMS plates with the prime tower corner kept
  free, model.print_option objects on plates of their own; the assembled position for the Assembly view;
- print/plates.png: the plates from above with the names of the objects;
- the project is read back and checked (geometry and settings) before the delivery is published.
The Bambu Studio command line is never used to build the project. The open-and-save check through it is optional
(bambu_check) and runs in a Job Object (limited_process).
"""

from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
from pathlib import Path

import numpy as np

from .geometry import Bed, hull2d, orientation, pack, plate_origin

Q = np.array([[1., 0., 0.], [0., 0., -1.], [0., 1., 0.]])     # model (Y up) -> Bambu world (Z up)
DEFAULT_COLOUR = '#BFBFBF'
OPTION_KEYS = {'project', 'printer', 'process', 'filament', 'gap_mm', 'template_3mf', 'bambu_check', 'title',
               'colour_tolerance'}
# Shades of one colour closer than this (RGB distance, 0-255 per channel) print with one filament: the parts of a game
# model coloured its blacks #1E1E20 and #222225, its steels #787B80 and #76797E, and got 15 plates instead of 12.
COLOUR_TOLERANCE = 12.
SUPPORTS = {'tree': {'enable_support': '1', 'support_type': 'tree(auto)', 'support_on_build_plate_only': '1'},
            'normal': {'enable_support': '1', 'support_type': 'normal(auto)', 'support_on_build_plate_only': '1'},
            'none': {'enable_support': '0'}}


class PrintError(ValueError):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.code, self.details = code, details


def print_options(value):
    """export_model print: True (default), False, or {project, printer, process, filament, gap_mm, template_3mf,
    bambu_check, title, colour_tolerance}."""
    if value is None or value is True:
        return {}
    if value is False:
        return None
    if not isinstance(value, dict) or set(value) - OPTION_KEYS:
        raise PrintError('INVALID_ARGUMENT', 'print is true, false or {project, printer, process, filament, gap_mm, '
                         'template_3mf, bambu_check, title, colour_tolerance}')
    gap = value.get('gap_mm', 15.)
    if isinstance(gap, bool) or not isinstance(gap, (int, float)) or not 2 <= gap <= 50:
        raise PrintError('INVALID_ARGUMENT', 'print gap_mm is 2 to 50')
    tolerance = value.get('colour_tolerance', COLOUR_TOLERANCE)
    if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or not 0 <= tolerance <= 64:
        raise PrintError('INVALID_ARGUMENT', 'print colour_tolerance is 0 to 64 (RGB distance; 0: every shade apart)')
    template = value.get('template_3mf')
    if template is not None and (not isinstance(template, str) or not Path(template).is_absolute()
                                 or not Path(template).is_file()):
        raise PrintError('INVALID_PATH', 'print template_3mf is an absolute path of a project saved by Bambu Studio')
    return dict(value)


def _colour_distance(a, b):
    """RGB distance of two '#rrggbb' colours."""
    return math.dist(*[[int(colour[i:i + 2], 16) for i in (1, 3, 5)] for colour in (a, b)])


def safe_leaf(name):
    return re.sub(r'[^A-Za-z0-9_.-]+', '_', str(name)).strip('._')[:80] or 'body'


def _read_stl(path):
    import trimesh
    return np.asarray(trimesh.load(str(path), force='mesh', process=False).triangles, float)


def _volume(triangles):
    return float(np.einsum('ij,ij->i', triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2])).sum() / 6.)


def plan_objects(bodies, rules, components_of=None):
    """[{name, bodies [names], down, settings, option}] from the bodies and the program's print rules: a
    print_group or print_option is one object of its bodies, every other body an object of its own."""
    rules = rules or {}
    components_of = components_of or {}
    names = [body['name'] for body in bodies]

    def bodies_of(components):
        found = []
        for component in components:
            for name in components_of.get(component) or ([component] if component in names else []):
                if name in names and name not in found:
                    found.append(name)
        return found
    used, objects = set(), []
    for kind in ('options', 'groups'):
        for rule in rules.get(kind) or []:
            members = [name for name in bodies_of(rule['components']) if name not in used]
            if not members:
                continue
            used.update(members)
            objects.append({'name': ('OPTION ' if kind == 'options' else '') + rule['name'], 'bodies': members,
                            'down': rule.get('down'), 'settings': {},
                            **({'option': rule.get('plate') or rule['name'], 'replaces': rule.get('replaces') or []}
                               if kind == 'options' else {})})
    settings = rules.get('settings') or {}
    by_body = {}
    for component, rule in settings.items():
        for name in bodies_of([component]):
            by_body[name] = {**by_body.get(name, {}), **rule}
    for name in names:
        if name not in used:
            objects.append({'name': name, 'bodies': [name], 'down': (by_body.get(name) or {}).get('down'),
                            'settings': {}})
    for entry in objects:
        rule = {}
        for name in entry['bodies']:
            rule.update(by_body.get(name) or {})
        if rule.get('supports'):
            entry['settings'].update(SUPPORTS[rule['supports']])
        if rule.get('brim_mm') is not None:
            entry['settings'].update({'brim_type': 'outer_only', 'brim_width': '%g' % rule['brim_mm']}
                                     if rule['brim_mm'] > 0 else {'brim_type': 'no_brim'})
    return objects


def _bed(config):
    """geometry.Bed of a printer from its settings: printable_area, the area every extruder reaches, the excluded
    zones (bed_exclude_area, wrapping_exclude_area) as boxes."""
    def points(text):
        return np.array([[float(v) for v in item.split('x')] for item in text.split(',') if 'x' in item])
    area = points(','.join(config.get('printable_area') or ['0x0', '256x0', '256x256', '0x256']))
    x0, y0 = area.min(axis=0)
    x1, y1 = area.max(axis=0)
    usable = [x0, y0, x1, y1]
    for text in config.get('extruder_printable_area') or []:
        reach = points(text)
        if len(reach):
            usable = [max(usable[0], reach[:, 0].min()), max(usable[1], reach[:, 1].min()),
                      min(usable[2], reach[:, 0].max()), min(usable[3], reach[:, 1].max())]
    excluded = []
    for key in ('bed_exclude_area', 'wrapping_exclude_area'):
        zone = points(','.join(config.get(key) or []))
        if len(zone) >= 2:
            low, high = zone.min(axis=0), zone.max(axis=0)
            excluded.append([low[0] - 4., low[1] - 4., high[0] + 4., high[1] + 4.])
    return Bed(x1 - x0, y1 - y0, usable, excluded)


def build_print(staging, bodies, options, rules=None, components_of=None, title='model', register=None,
                progress=None):
    """Write the print files of a delivery into staging. bodies [{name, stl (path in staging, model frame), colour
    '#rrggbb'}]; rules: the program's print rules; components_of {component: [bodies]}; register(relative, kind,
    body) records a written file. Returns the 'print' section of the manifest."""
    from ..mesh_cleanup import write_binary_stl
    staging = Path(staging)
    objects = plan_objects(bodies, rules, components_of)
    by_name = {body['name']: body for body in bodies}
    meshes = {name: _read_stl(staging / body['stl']) for name, body in by_name.items()}
    (staging / 'print' / 'stl').mkdir(parents=True, exist_ok=True)
    stl_rows, leaves = [], set()
    for entry in objects:
        if progress:
            progress('print_orientation', object=entry['name'])
        triangles = np.vstack([meshes[name] for name in entry['bodies']])
        rotation, report = orientation(triangles, entry.get('down'))
        turned = triangles @ rotation.T
        low, high = turned.reshape(-1, 3).min(axis=0), turned.reshape(-1, 3).max(axis=0)
        centre = (low + high) / 2.
        entry.update(rotation=rotation, centre=centre, height=float(high[2] - low[2]), orientation=report,
                     hull=hull2d((turned.reshape(-1, 3) - centre)[:, :2]))
        for name in entry['bodies']:
            placed = meshes[name] @ rotation.T - [centre[0], centre[1], low[2]]
            leaf = safe_leaf(name)
            while leaf.lower() in leaves:
                leaf += '_'
            leaves.add(leaf.lower())
            relative = f'print/stl/{leaf}.stl'
            write_binary_stl(staging / relative, placed)
            if register:
                register(relative, 'print_stl', name)
            stl_rows.append({'body': name, 'path': relative, 'object': entry['name'],
                             'rotation': [[round(float(v), 6) for v in row] for row in rotation], **report})
    section = {'stl': stl_rows,
               'stl_frame': 'print: the body turned onto its print face, the long side along X, bottom on z = 0, '
                            'the object centred at x = y = 0 (the bodies of a print_group keep their places)'}
    if options.get('project') is False:
        section['project'] = {'skipped': 'print project=false'}
        return section
    try:
        section['project'] = _project(staging, objects, by_name, meshes, options, title, register, progress)
    except PrintError as exc:
        section['project'] = {'skipped': str(exc), 'code': exc.code, **exc.details}
    return section


def _project(staging, objects, by_name, meshes, options, title, register, progress):
    from . import bambu
    from .check import check_project
    found = bambu.installation()
    bundled = bambu.templates()
    if options.get('template_3mf'):
        template = bambu.template_from_3mf(options['template_3mf'], bundled)
    else:
        if found.get('missing') and not options.get('printer'):
            raise PrintError('BAMBU_NOT_FOUND', found['missing'])
        printer = options.get('printer') or found.get('machine')
        template = bundled.get(printer) or bambu.derived_template(
            printer, bundled, bambu.Presets(found['system']) if found.get('system') else None)
        if template is None:
            raise PrintError('NO_TEMPLATE', f'no project template for {printer!r} (bundled: {sorted(bundled)}, and '
                             'no system preset of the same printer model to derive one from); pass '
                             'print.template_3mf, a project saved by Bambu Studio for that printer')
    config = template['config']
    presets = bambu.Presets(found['system']) if found.get('system') else None
    # The process Bambu Studio has chosen belongs to its own printer; another printer gets its default process.
    chosen = found.get('process') if found.get('machine') == config.get('printer_settings_id') else None
    process = (options.get('process') or chosen or template.get('default_process')
               or config.get('print_settings_id'))
    bed = _bed(config)
    colours, merged = [], {}
    tolerance = float(options.get('colour_tolerance', COLOUR_TOLERANCE))
    for entry in objects:
        entry['filaments'] = []
        for name in entry['bodies']:
            colour = (by_name[name].get('colour') or DEFAULT_COLOUR).upper()
            colour = merged.get(colour, colour)
            if colour not in colours:
                near = next((known for known in colours if _colour_distance(known, colour) <= tolerance), None)
                if near is None:
                    colours.append(colour)
                else:
                    merged[colour] = near
                    colour = near
            entry['filaments'].append(colours.index(colour) + 1)
    if len(colours) > 32:
        raise PrintError('TOO_MANY_COLOURS', f'{len(colours)} colours: a project takes at most 32 filaments')
    # Plates: one colour each, then the multi-colour objects (AMS), then every option on its own.
    keys = []
    for entry in objects:
        key = (('option', entry['option']) if entry.get('option') else
               ('ams',) if len(set(entry['filaments'])) > 1 else ('colour', entry['filaments'][0]))
        entry['key'] = key
        if key not in keys:
            keys.append(key)
    keys.sort(key=lambda key: ({'colour': 0, 'ams': 1, 'option': 2}[key[0]], key[1] if key[0] == 'colour' else 0))
    plates = []
    gap = float(options.get('gap_mm', 15.))
    for key in keys:
        waiting = [entry for entry in objects if entry['key'] == key]
        multi = key[0] != 'colour' and any(len(set(entry['filaments'])) > 1 for entry in waiting)
        while waiting:
            if progress:
                progress('print_layout', plate=len(plates) + 1)
            left = pack(waiting, bed, multi=multi, gap=gap)
            # Identity, not equality: the entries hold numpy arrays.
            placed = [entry for entry in waiting if all(entry is not other for other in left)]
            if not placed:
                raise PrintError('TOO_LARGE_FOR_PLATE', 'an object does not fit on a plate: ' +
                                 ', '.join(entry['name'] for entry in left[:4]), objects=[e['name'] for e in left])
            for entry in placed:
                entry['plate'] = len(plates)
            plates.append({'key': key, 'multi': multi, 'objects': [entry['name'] for entry in placed]})
            waiting = left
    for index, plate in enumerate(plates):
        kind = plate['key'][0]
        names = ', '.join(plate['objects'])
        label = (colours[plate['key'][1] - 1] if kind == 'colour' else 'AMS' if kind == 'ams' else
                 'OPTION ' + plate['key'][1])
        replaced = []
        for entry in objects if kind == 'option' else []:
            if entry.get('option') == plate['key'][1]:
                replaced += [name for name in entry.get('replaces') or [] if name not in replaced]
        if replaced:
            label += ' (instead of ' + ', '.join(replaced) + ')'
        plate['name'] = (label + ' - ' + names)[:120]
    towers = {index: bed.tower_at for index, plate in enumerate(plates) if plate['multi']}
    project_config, notes = bambu.project_config(template, colours, len(plates), towers, presets, process,
                                                 options.get('filament'))
    expected = {}
    for entry in objects:
        ox, oy = plate_origin(entry['plate'], len(plates), bed.width, bed.depth)
        angle = math.radians(entry['rot'])
        turn = np.eye(4)
        turn[:2, :2] = [[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]]
        hull = entry['hull'] @ turn[:2, :2].T
        box_centre = (hull.min(axis=0) + hull.max(axis=0)) / 2.
        item = turn.copy()
        item[:3, 3] = [ox + entry['xy'][0] - box_centre[0], oy + entry['xy'][1] - box_centre[1], entry['height'] / 2.]
        entry['item'] = item
        back = entry['rotation'].T                              # object frame -> model
        # placement: part -> assembly (mm) of a part of an assembly delivery; identity for the bodies of a part.
        place = np.asarray(by_name[entry['bodies'][0]].get('placement') if by_name[entry['bodies'][0]].get(
            'placement') is not None else np.eye(4), float)
        assembled = np.eye(4)
        assembled[:3, :3] = Q @ place[:3, :3] @ back
        assembled[:3, 3] = Q @ (place[:3, :3] @ back @ entry['centre'] + place[:3, 3])
        entry['assembled'] = assembled
        entry['parts'] = []
        for name, filament in zip(entry['bodies'], entry['filaments']):
            local = meshes[name] @ entry['rotation'].T - entry['centre']
            entry['parts'].append({'name': name, 'triangles': local, 'filament': filament})
            world = (meshes[name].reshape(-1, 3) @ place[:3, :3].T + place[:3, 3]) @ Q.T
            expected[name] = {'volume_mm3': abs(_volume(meshes[name])),
                              'assembled_box': [world.min(axis=0).tolist(), world.max(axis=0).tolist()]}
    leaf = safe_leaf(options.get('title') or title)
    relative = f'print/{leaf}.3mf'
    if progress:
        progress('print_3mf', objects=len(objects), plates=len(plates))
    bambu.write_project(staging / relative, objects, plates, project_config, options.get('title') or title)
    checked = check_project(staging / relative, bed, expected)
    if not checked['passed']:
        raise PrintError('PRINT_PROJECT_CHECK_FAILED', 'the written project failed its read check: ' +
                         '; '.join(checked['errors'][:4]), check=checked)
    if register:
        register(relative, 'print_3mf', None)
    preview = _preview(staging, objects, plates, bed, colours)
    if preview and register:
        register(preview, 'print_preview', None)
    answer = {'path': relative, 'printer': config.get('printer_settings_id'),
              'template': Path(template['path']).name, 'template_version': config.get('version'),
              **({'template_derived_for': config.get('printer_settings_id')} if template.get('derived_from') else {}),
              **({'bambu_version': found['version']} if found.get('version') else {}),
              'process': project_config.get('print_settings_id'),
              'filaments': [{'number': i + 1, 'colour': colour} for i, colour in enumerate(colours)],
              **({'colours_merged': merged} if merged else {}),
              'plates': [{'number': i + 1, 'name': plate['name'], 'objects': plate['objects']}
                         for i, plate in enumerate(plates)],
              'objects': [{'name': entry['name'], 'bodies': entry['bodies'], 'plate': entry['plate'] + 1,
                           **({'settings': entry['settings']} if entry['settings'] else {})} for entry in objects],
              'check': {key: checked[key] for key in ('passed', 'objects', 'plates', 'ids_unique')},
              **({'preview': preview} if preview else {}), **({'notes': notes} if notes else {})}
    if found.get('version') and config.get('version') and found['version'] != config['version']:
        answer.setdefault('notes', []).append(f"template saved by Bambu Studio {config['version']}, installed "
                                              f"{found['version']}: open the project once and check it")
    if options.get('bambu_check'):
        answer['bambu_check'] = bambu_check(found, staging / relative, bed, expected)
    return answer


def bambu_check(found, path, bed, expected):
    """Open and save the project with the Bambu Studio command line in a Job Object (4 GB, 180 s), then read the
    saved file with the same check. Never with --load-settings or --load-filaments."""
    from ..limited_process import run_limited
    from .check import check_project
    if not found.get('executable'):
        return {'skipped': 'bambu-studio.exe not found'}
    folder = Path(tempfile.mkdtemp(prefix='bambu-check-', dir=Path(tempfile.gettempdir())))
    out = folder / 'resaved.3mf'
    run = run_limited([found['executable'], '--export-3mf', str(out), str(path)], memory_mb=4096, seconds=180,
                      cwd=str(folder))
    answer = {key: run[key] for key in ('returncode', 'elapsed_ms', 'peak_memory_mb', 'killed', 'limits')}
    if out.is_file():
        answer['check'] = {key: value for key, value in check_project(out, bed, expected).items() if key != 'checked'}
    else:
        answer['error'] = (run['stderr'] or run['stdout'])[-400:]
    try:
        # Bambu Studio writes result.json (its return code and message) beside the output.
        result = json.loads((folder / 'result.json').read_text(encoding='utf-8'))
        answer['result'] = {key: result[key] for key in ('return_code', 'error_string', 'error_message')
                            if key in result}
    except (OSError, ValueError):
        pass
    answer['passed'] = bool(answer.get('check', {}).get('passed')) and run['returncode'] == 0
    shutil.rmtree(folder, ignore_errors=True)
    return answer


def _preview(staging, objects, plates, bed, colours):
    """print/plates.png: every plate from above, the footprints in their colours with the object names."""
    try:
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt
        from matplotlib.patches import Polygon as Patch, Rectangle
    except Exception:
        return None
    columns = min(4, len(plates))
    rows = (len(plates) + columns - 1) // columns
    figure, axes = plt.subplots(rows, columns, figsize=(columns * 4.6, rows * 4.4), squeeze=False)
    for index, plate in enumerate(plates):
        ax = axes.flat[index]
        ax.add_patch(Rectangle((0, 0), bed.width, bed.depth, fc='#2b2b2b', ec='#888'))
        x0, y0, x1, y1 = bed.usable
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fc='none', ec='#666', ls='--'))
        if plate['multi']:
            ax.add_patch(Rectangle(bed.tower_at, 60, 45, fc='#444', ec='#aaa', hatch='//'))
        for entry in objects:
            if entry.get('plate') != index:
                continue
            angle = math.radians(entry['rot'])
            turn = np.array([[math.cos(angle), -math.sin(angle)], [math.sin(angle), math.cos(angle)]])
            hull = entry['hull'] @ turn.T
            hull = hull - (hull.min(axis=0) + hull.max(axis=0)) / 2. + entry['xy']
            ax.add_patch(Patch(hull, closed=True, fc=colours[entry['filaments'][0] - 1], ec='white', lw=.5))
            ax.text(entry['xy'][0], entry['xy'][1], entry['name'][:24], color='white', fontsize=6, ha='center',
                    va='center', bbox=dict(fc='black', alpha=.45, lw=0, pad=.6))
        ax.set_xlim(-5, bed.width + 5)
        ax.set_ylim(-5, bed.depth + 5)
        ax.set_aspect('equal')
        ax.set_title(f"Plate {index + 1}: {plate['name'][:48]}", fontsize=7, color='#dddddd')
        ax.axis('off')
    for ax in list(axes.flat)[len(plates):]:
        ax.axis('off')
    figure.tight_layout()
    relative = 'print/plates.png'
    figure.savefig(Path(staging) / relative, dpi=100, facecolor='#1b1b1b')
    plt.close(figure)
    return relative
