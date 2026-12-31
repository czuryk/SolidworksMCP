"""Folders of the FeatureManager tree for the readers of the tree (6.46.0rc55).

Measured on SW2026 SP2.1 on 14.12.2026 (probe %TEMP%\\sw-mcp-leftovers\\folders\\probes\\probe_folders.py, a part
with the folders Detail A and Detail B made by group_features):
- a feature folder is two top-level entries of type FtrFolder (GetTypeName2 and GetTypeName alike): the folder and
  its end tag '<first name>___EndTag___' after its last member. Neither has faces, parents or children, and
  IFeatureFolder.GetFeatures of either lists the same top-level members. get_feature_status called both
  'DEAD (0 faces)';
- the end tag takes a number when its name is in the tree already: after the part was closed and opened again the
  default name Folder1 is free (the first folder was renamed) but its end tag is not, so the next folder ends with
  'Folder1___EndTag___0' (27.12.2026). Taken for the head of a folder, such a tag
  made a folder inside a folder, FOLDER_NAME_TAKEN for the program's own folder and DELETE_UNEXPECTED_LOSS;
- the tree holds other folders without faces as well: CommentsFolder, FavoriteFolder, HistoryFolder,
  SelectionSetFolder, SensorFolder, DocsFolder, SurfaceBodyFolder, SolidBodyFolder, EnvFolder, InkMarkupFolder,
  EqnFolder, MaterialFolder, and DetailCabinet (the annotations);
- DeleteSelection2(swDelete_Advanced) of a folder deletes the folder and its end tag; its features stay. delete_features
  read the end tag as an unexpected loss and put the part back from its checkpoint (DELETE_UNEXPECTED_LOSS). Deleting
  every member of a folder leaves it empty, with its end tag;
- EditSuppress2 of a folder suppresses its members and its end tag; suppress_features called them dependents.
"""

from __future__ import annotations

import re

from .com_utils import com_get, typed

FOLDER_TYPE = 'FtrFolder'
END_TAG = '___EndTag___'
END_TAG_NAME = re.compile(re.escape(END_TAG) + r'\d*$')
# Tree entries that hold no geometry by nature without ending in 'Folder'.
OTHER_FOLDER_TYPES = frozenset({'DetailCabinet'})


def is_folder_type(type_name):
    """Whether a GetTypeName2 value is a folder of the tree (a feature folder or a system one): never geometry."""
    text = str(type_name or '')
    return text.endswith('Folder') or text in OTHER_FOLDER_TYPES


def is_end_tag(name, type_name=FOLDER_TYPE):
    """Whether a tree entry is the end tag of a feature folder, numbered or not: the one place that knows the name."""
    return str(type_name or '') == FOLDER_TYPE and END_TAG_NAME.search(str(name or '')) is not None


def _name_type(entry):
    if isinstance(entry, (tuple, list)):
        return str(entry[0]), str(entry[1] or '')
    return str(entry.name), str(entry.type or '')


def spans(entries):
    """{folder: {'end_tag', 'start', 'end', 'contents'}} from the top-level entries of a tree walk in tree order
    (objects with name and type, or (name, type) pairs; sub-features with a parent are skipped). contents are the
    entries between the folder and its end tag, absorbed sketches and inner folders included. Folders nest, so a
    folder is paired with the first end tag that is not the end of a folder opened after it."""
    order = [_name_type(entry) for entry in entries if getattr(entry, 'parent', None) is None]
    found, stack = {}, []
    for index, (name, kind) in enumerate(order):
        if kind != FOLDER_TYPE:
            continue
        if not is_end_tag(name, kind):
            stack.append((name, index))
        elif stack:
            folder, start = stack.pop()
            found[folder] = {'end_tag': name, 'start': start, 'end': index,
                             'contents': [item for item, _ in order[start + 1:index]]}
    return found


def folder_of_tag(entries, tag):
    """The folder an end tag closes, or None."""
    for folder, span in spans(entries).items():
        if span['end_tag'] == tag:
            return folder
    return None


def members(feature):
    """The top-level features of a feature folder (IFeatureFolder.GetFeatures), in tree order; [] when unreadable."""
    try:
        specific = com_get(typed(feature, 'IFeature') or feature, 'GetSpecificFeature2', default=None)
        if specific is None:
            return []
        folder = typed(specific, 'IFeatureFolder') or specific
        return [str(com_get(item, 'Name')) for item in list(folder.GetFeatures() or [])]
    except Exception:
        return []
