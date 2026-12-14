"""Live: feature folders through the tools that read the tree (6.46.0rc55).

    python tests/live_folder_status.py --output D:/.../folders_a

One part, folders.SLDPRT, built in <output> by a script: the folder Detail A (a block A_Block with its sketch, a plane,
a pocket A_Cut, a 3D curve) and the folder Detail B (a block B_Block), both made by group_features. Then:
- get_feature_status: Detail A is a folder of 4 features, its end tag names Detail A, Equations is a folder, none of
  them DEAD; A_Block is OK with 6 faces;
- delete_features of the end tag alone is refused (FOLDER_END_TAG) and changes nothing; its dry run of Detail A
  lists the 4 features that stay;
- suppress_features of Detail A names its contents in in_folders, not as dependents, and unsuppresses them back;
- delete_features of Detail A deletes the folder and its end tag, keeps its features and the bodies, and the tree
  stays healthy (6.46.0rc54 put the part back with DELETE_UNEXPECTED_LOSS).
The report is <output>/report.json. Run it with its own LOCALAPPDATA and SOLIDWORKS_MCP_AUTO_RESTART_ABOVE_GB=off.
"""
from live_common import expert, python, run  # noqa: E402

BUILD = r"""import json
automation.create_new_part()
automation.save_document(ARGS['part'])
known = feature_index().ids()
steps = [outline('A_SK', 'Top', [[(0, 0, 0), (40, 0, 0), (40, 0, 20), (0, 0, 20)]]),
         extrude_checked('boss', 'A_SK', end='blind', depth=10, toward=(0, 1, 0), name='A_Block'),
         plane('A_Plane', base='Top', offset=10),
         outline('A_HOLE_SK', 'A_Plane', [[(10, 10, 5), (20, 10, 5), (20, 10, 15), (10, 10, 15)]]),
         extrude_checked('cut', 'A_HOLE_SK', end='blind', depth=5, toward=(0, -1, 0), name='A_Cut'),
         curve('A_Curve', [(0, 20, 0), (20, 25, 10), (40, 20, 20)])]
made = [e['name'] for e in feature_index(refresh=True).entries if e['id'] not in known]
group_a = group_features(made, 'Detail A')
known = feature_index(refresh=True).ids()
steps += [outline('B_SK', 'Top', [[(60, 0, 0), (80, 0, 0), (80, 0, 20), (60, 0, 20)]]),
          extrude_checked('boss', 'B_SK', end='blind', depth=8, toward=(0, 1, 0), name='B_Block')]
made = [e['name'] for e in feature_index(refresh=True).entries if e['id'] not in known]
group_b = group_features(made, 'Detail B')
automation.save_document()
print(json.dumps({'steps': [bool(step.get('ok')) for step in steps], 'group_a': group_a.get('ok'),
                  'group_b': group_b.get('ok')}))
"""

TREE = r"""import json
print(json.dumps({'tree': [[e['name'], e['type']] for e in feature_index(refresh=True).entries],
                  'volumes': {body.Name: round(volume(body.Name), 3) for body in bodies()}}))
"""


def check(report, name, ok, detail=None):
    report.setdefault('checks', []).append({'check': name, 'ok': bool(ok), 'detail': detail})
    print(('PASS ' if ok else 'FAIL ') + name, '' if ok else detail, flush=True)


async def main(output, report, save):
    part = str(output / 'folders.SLDPRT')
    result, _, text = await expert('execute_python', {'code': BUILD, 'args': {'part': part}}, quiet=True)
    built = (result.get('data') or {}).get('stdout') or text[:2000]
    report['build'] = built
    check(report, 'the part is built with two folders', result.get('success') and '"group_b": true' in built
          and '"group_a": true' in built and 'false' not in built, built)
    before = await python(TREE)
    report['before'] = before
    tags = [name for name, kind in before['tree'] if name.endswith('___EndTag___')]
    check(report, 'two end tags of type FtrFolder', len(tags) == 2 and all(
        kind == 'FtrFolder' for name, kind in before['tree'] if name in tags), tags)
    save()

    statuses = {}
    for name in ('Detail A', tags[0], 'Equations', 'A_Block'):
        result, _, _ = await expert('get_feature_status', {'name': name}, quiet=True)
        statuses[name] = {'success': result.get('success'), 'message': result.get('message'),
                          'data': {k: v for k, v in (result.get('data') or {}).items() if k != 'executor'}}
    report['statuses'] = statuses
    folder = statuses['Detail A']
    check(report, 'get_feature_status: Detail A is a folder of 4 features, not DEAD',
          folder['success'] and 'DEAD' not in folder['message'] and folder['data'].get('kind') == 'folder'
          and folder['data'].get('member_count') == 4 and folder['data'].get('alive') is True, folder)
    tag = statuses[tags[0]]
    check(report, 'get_feature_status: the end tag names Detail A, not DEAD',
          tag['success'] and 'DEAD' not in tag['message'] and tag['data'].get('folder') == 'Detail A', tag)
    system = statuses['Equations']
    check(report, 'get_feature_status: Equations is a folder without geometry',
          system['success'] and 'FOLDER (no geometry)' in system['message'], system)
    block = statuses['A_Block']
    check(report, 'get_feature_status: A_Block stays OK with 6 faces',
          block['success'] and 'OK, 6 face(s)' in block['message'], block)
    save()

    result, _, _ = await expert('delete_features', {'names': [tags[0]]}, quiet=True)
    report['delete_tag'] = {'success': result.get('success'), 'error': result.get('error_name'),
                            'message': result.get('message')}
    after_tag = await python(TREE)
    check(report, 'delete_features of an end tag alone: FOLDER_END_TAG, nothing changed',
          result.get('error_name') == 'FOLDER_END_TAG' and after_tag['tree'] == before['tree'],
          report['delete_tag'])
    result, _, _ = await expert('delete_features', {'names': ['Detail A'], 'dry_run': True}, quiet=True)
    dry = result.get('data') or {}
    report['dry_run'] = {'message': result.get('message'), 'folders': dry.get('folders'),
                         'would_break': dry.get('would_break')}
    check(report, 'dry run of Detail A: no dependents, its 4 features stay',
          result.get('success') and not dry.get('would_break') and dry.get('folders') == [
              {'folder': 'Detail A', 'end_tag': tags[0], 'members_kept': ['A_Block', 'A_Plane', 'A_Cut', 'A_Curve']}],
          report['dry_run'])
    save()

    for state in ('suppressed', 'unsuppressed'):
        result, _, _ = await expert('suppress_features', {'names': ['Detail A'], 'state': state}, quiet=True)
        data = result.get('data') or {}
        report.setdefault('suppress', {})[state] = {'success': result.get('success'), 'message': result.get('message'),
                                                    'in_folders': data.get('in_folders'),
                                                    'folder_features': data.get('folder_features'),
                                                    'also_changed': data.get('also_changed')}
        held = set(data.get('in_folders') or [])
        check(report, f'suppress_features {state}: the contents of Detail A in in_folders, no dependents',
              result.get('success') and {'A_SK', 'A_Block', 'A_Cut', 'A_Curve', tags[0]} <= held
              and data.get('folder_features') == ['A_Block', 'A_Plane', 'A_Cut', 'A_Curve']
              and 'with the 4 feature(s) of the folder(s)' in (result.get('message') or '')
              and not data.get('also_changed') and 'dependent' not in (result.get('message') or ''),
              report['suppress'][state])
    unsuppressed = await python(TREE)
    check(report, 'the bodies are back after unsuppress', unsuppressed['volumes'] == before['volumes'],
          {'before': before['volumes'], 'after': unsuppressed['volumes']})
    save()

    result, _, _ = await expert('delete_features', {'names': ['Detail A']}, quiet=True)
    data = result.get('data') or {}
    report['delete_folder'] = {'success': result.get('success'), 'error': result.get('error_name'),
                               'message': result.get('message'), 'deleted': data.get('deleted'),
                               'folders': data.get('folders'), 'bodies_removed': data.get('bodies_removed'),
                               'health': data.get('health')}
    after = await python(TREE)
    report['after'] = after
    names = [name for name, _ in after['tree']]
    check(report, 'delete_features of Detail A: the folder and its end tag go, nothing is restored',
          result.get('success') and data.get('deleted') == ['Detail A'] and 'Detail A' not in names
          and tags[0] not in names, report['delete_folder'])
    check(report, 'its features stay and every body is the same',
          all(name in names for name in ('A_Block', 'A_Plane', 'A_Cut', 'A_Curve')) and not data.get('bodies_removed')
          and after['volumes'] == before['volumes'], {'tree': names[-12:], 'volumes': after['volumes']})
    result, _, _ = await expert('feature_health', {}, quiet=True)
    report['health'] = result.get('message')
    check(report, 'the tree is healthy', result.get('success') and (result.get('data') or {}).get('healthy'),
          result.get('message'))
    report['status'] = 'PASSED' if all(item['ok'] for item in report['checks']) else 'FAILED'
    save()


run(main, __doc__)
