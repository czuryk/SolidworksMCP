"""A fake part with a feature tree for feature_health and delete_features (no SolidWorks).

Features know their parents; a feature whose parent is gone reports error 1 (as SolidWorks does
at once after swDelete_Advanced). DeleteSelection2 deletes the selection; with options without
swDelete_Advanced it also takes the features that use a deleted body (what SW2026 does with 0),
and `extra_loss` names features it deletes besides (an unexpected loss).
"""
import json
from pathlib import Path
from types import SimpleNamespace

ADVANCED = 4
ABSORBED = 2


class FakeFeature:
    def __init__(self, part, name, kind, parents=(), body=False, sub_of=None, error=0, warning=False,
                 definition=None, specific=None):
        self.part, self.Name, self.kind = part, name, kind
        self.parent_names, self.body, self.sub_of = list(parents), body, sub_of
        self.error, self.warning = error, warning
        self.definition, self.specific = definition, specific
        self.alive = True

    def GetTypeName2(self):
        return self.kind

    def GetChildren(self):
        return [f for f in self.part.features if f.alive and self.Name in f.parent_names]

    def GetErrorCode2(self):
        if self.error:
            return self.error, self.warning
        broken = any(not self.part.by_name(parent).alive for parent in self.parent_names
                     if self.part.by_name(parent) is not None)
        return (1, False) if broken else (0, False)

    def GetNextFeature(self):
        top = self.part.top()
        index = top.index(self)
        return top[index + 1] if index + 1 < len(top) else None

    def GetFirstSubFeature(self):
        subs = self.part.subs(self)
        return subs[0] if subs else None

    def GetNextSubFeature(self):
        owner = self.part.by_name(self.sub_of)
        subs = self.part.subs(owner) if owner is not None else []
        index = subs.index(self) if self in subs else -1
        return subs[index + 1] if 0 <= index < len(subs) - 1 else None

    def GetDefinition(self):
        return self.definition

    def GetSpecificFeature2(self):
        return self.specific

    def Select2(self, append, mark):
        if not self.alive:
            return False
        if not append:
            self.part.selection.clear()
        self.part.selection.append(self)
        return True


class FakeExtension:
    def __init__(self, part):
        self.part = part
        self.deletions = []

    def GetWhatsWrongCount(self):
        return len(self._problems())

    def GetWhatsWrong(self):
        problems = self._problems()
        return (True, [f for f, _, _ in problems], [c for _, c, _ in problems], [w for _, _, w in problems])

    def _problems(self):
        found = []
        for feature in self.part.features:
            if feature.alive:
                code, warning = feature.GetErrorCode2()
                if code:
                    found.append((feature, code, warning))
        return found

    def DeleteSelection2(self, options):
        self.deletions.append(options)
        selected = list(self.part.selection)
        owners = {f.Name for f in selected}
        # A sketch selected with the feature that absorbed it survives as a sketch of its own (SW2026).
        doomed = [f for f in selected if f.sub_of not in owners]
        if not options & ADVANCED:
            # SW2026 with 0: the features that use a deleted body go too.
            queue = list(doomed)
            while queue:
                current = queue.pop()
                for child in current.GetChildren():
                    if child.kind not in {'ProfileFeature', '3DProfileFeature'} and child not in doomed:
                        doomed.append(child)
                        queue.append(child)
        for name in self.part.extra_loss:
            extra = self.part.by_name(name)
            if extra is not None:
                doomed.append(extra)
        for feature in doomed:
            feature.alive = False
            for sub in self.part.features:
                if sub.sub_of == feature.Name and sub.alive:
                    if options & ABSORBED:
                        sub.alive = False
                    else:
                        sub.sub_of = None
        self.part.selection.clear()
        self.part.GetSaveFlag = True
        return bool(doomed)

    def SaveAs(self, path, version, options, data, errors, warnings):
        Path(path).write_bytes(self.part.memory())
        return True


class FakePart:
    def __init__(self, path):
        self.GetPathName = str(path)
        self.GetTitle = Path(path).name
        self.GetSaveFlag = False
        self.GetType = 1
        self.features = []
        self.selection = []
        self.extra_loss = []
        self.rebuilds = 0
        self.Extension = FakeExtension(self)

    def add(self, name, kind, **options):
        feature = FakeFeature(self, name, kind, **options)
        self.features.append(feature)
        return feature

    def by_name(self, name):
        return next((f for f in self.features if f.Name == name), None)

    def top(self):
        return [f for f in self.features if f.alive and f.sub_of is None]

    def subs(self, owner):
        return [f for f in self.features if f.alive and f.sub_of == owner.Name]

    def FirstFeature(self):
        top = self.top()
        return top[0] if top else None

    @property
    def GetFeatureCount(self):
        return sum(f.alive for f in self.features)

    def GetBodies2(self, kind, visible_only):
        return [SimpleNamespace(Name=f.Name, GetFaceCount=6) for f in self.features if f.alive and f.body]

    def ClearSelection2(self, value):
        self.selection.clear()
        return True

    def ForceRebuild3(self, top_only):
        # SW2026 sets the save flag of a clean part after a rebuild.
        self.rebuilds += 1
        self.GetSaveFlag = True
        return True

    def memory(self):
        return json.dumps([f.Name for f in self.features if f.alive]).encode()


def mirror_combine_part(path):
    """B (box with its sketch) -> mirror -> combine; an extrude up to the body of B; a sketch on a
    face of B with a boss; an independent cylinder C. Like the live probe of 6.36."""
    part = FakePart(path)
    for name in ('Front Plane', 'Top Plane', 'Right Plane'):
        part.add(name, 'RefPlane')
    part.add('B_BOX', 'Extrusion', parents=['Top Plane'], body=True)
    part.add('B_SK', 'ProfileFeature', parents=['Top Plane'], sub_of='B_BOX')
    part.by_name('B_BOX').parent_names.append('B_SK')
    part.add('A_UPTO', 'ICE', parents=['Front Plane', 'B_BOX'], body=True)
    part.add('A_SK', 'ProfileFeature', parents=['Front Plane'], sub_of='A_UPTO')
    part.by_name('A_UPTO').parent_names.append('A_SK')
    part.add('B_MIRROR', 'MirrorSolid', parents=['Top Plane', 'B_BOX'], body=True)
    part.add('BB_JOIN', 'CombineBodies', parents=['B_BOX', 'B_MIRROR'])
    part.add('E_SK', 'ProfileFeature', parents=['B_BOX'])
    part.add('E_BOSS', 'Extrusion', parents=['E_SK'], body=True)
    part.add('C_CYL', 'Extrusion', parents=['Front Plane'], body=True)
    part.add('C_SK', 'ProfileFeature', parents=['Front Plane'], sub_of='C_CYL')
    part.by_name('C_CYL').parent_names.append('C_SK')
    Path(path).write_bytes(part.memory())
    return part
