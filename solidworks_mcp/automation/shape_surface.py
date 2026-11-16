"""Surface-following solids with native offset/thicken/Boolean dependencies."""
from .com_utils import com_get,typed,create_select_data,resolve_solidworks_constant
from .shape_parametric import persist,short_dimension
from ..shape_program import ProgramError


ZONE_MARGIN_M=.001     # Host faces whose box comes within 1 mm of the mask box are offset.


def _box(entity):
    values=list(com_get(entity,'GetBox',default=None) or com_get(entity,'GetBodyBox',default=None) or [])
    return (values[:3],values[3:6]) if len(values)>=6 else None


def zone_faces(faces,mask_body):
    """Host faces whose box meets the mask box grown by ZONE_MARGIN_M; [] when it cannot be told."""
    mask=_box(typed(mask_body,'IBody2')) if mask_body is not None else None
    if mask is None:
        return []
    low=[v-ZONE_MARGIN_M for v in mask[0]];high=[v+ZONE_MARGIN_M for v in mask[1]]
    found=[]
    for face in faces:
        box=_box(typed(face,'IFace2'))
        if box is None:
            return []
        if all(box[0][k]<=high[k] and box[1][k]>=low[k] for k in range(3)):
            found.append(face)
    return found


def offset_sheet(c,faces,surface,existing_sheets):
    """InsertOffsetSurface of the given host faces: (feature or None, new sheet bodies)."""
    doc=c.doc;doc.ClearSelection2(True)
    for i,face in enumerate(faces):
        c.require(bool(typed(face,'IEntity').Select4(i>0,create_select_data(doc,0))),
                  'Cannot select explicit host faces')
    typed(doc,'IModelDoc2').InsertOffsetSurface(surface['offset']*.001,surface['reverse'])
    offset=c.last_feature()
    if com_get(offset,'GetTypeName2')!='OffsetRefSurface':
        doc.ClearSelection2(True)
        return None,[]
    sheets=[b for b in (typed(doc,'IPartDoc').GetBodies2(1,False) or [])
            if persist(doc,b) not in existing_sheets]
    return offset,sheets


def thicken_failure(c,faces,surface,existing_sheets,curved_count,limit=6):
    """NATIVE_RECIPE_FAILED for a failed thickening, naming the host faces it fails on.

    Every face of the zone is offset and thickened on its own (deleted again); the faces that
    fail alone are the place. Failure path only.
    """
    doc=c.doc
    failing,checked=[],[]
    for index,face in enumerate(faces[:limit]):
        box=_box(typed(face,'IFace2'))
        offset,sheets=offset_sheet(c,[face],surface,existing_sheets)
        ok=False
        if offset is not None and len(sheets)==1:
            doc.ClearSelection2(True)
            if typed(sheets[0],'IBody2').Select2(False,create_select_data(doc,1)):
                test=typed(doc.FeatureManager,'IFeatureManager').FeatureBossThicken(
                    surface['thickness']*.001,1 if surface['inward'] else 0,0,False,False,False,True)
                ok=test is not None
                if ok:c.delete_feature(test)
        if offset is not None:c.delete_feature(offset)
        item={'face':index+1,**({'box_mm':[[round(v*1000,3) for v in box[0]],[round(v*1000,3) for v in box[1]]]}
                                if box else {})}
        checked.append(item)
        if not ok:failing.append(item)
    return ProgramError('NATIVE_RECIPE_FAILED',
        'Native surface thickening failed'+(f' on {len(failing)} of the {len(faces)} host face(s) under the mask'
                                           if failing else ' although every host face under the mask thickens alone')+
        ': reduce the thickness, keep the mask on a face with a larger radius, or use surface_panel on a '
        'cylinder or sphere', component=c.component, stage=c.stage, zone_faces=len(faces),
        host_curved_faces=curved_count, failing_faces=failing, checked_faces=checked,
        thickness_mm=surface['thickness'], inward=bool(surface['inward']))


def _on_host(face,host_faces,tolerance_mm=1e-3):
    """Whether a face lies on the host surface: a point of it is on one of the host faces."""
    box=_box(typed(face,'IFace2'))
    if box is None:
        return False
    center=[(a+b)/2 for a,b in zip(*box)]
    on_face=typed(face,'IFace2').GetClosestPointOn(*center)
    if not on_face:
        return False
    point=list(on_face)[:3]
    for host in host_faces:
        nearest=typed(host,'IFace2').GetClosestPointOn(*point)
        if nearest and sum((a-b)**2 for a,b in zip(list(nearest)[:3],point))**.5*1000<=tolerance_mm:
            return True
    return False


def zone_patch(c,name,surface,host_name,mask_name,existing_sheets,before):
    """The offset sheet and thickening of the host surface inside the mask only.

    Copies of host and mask are intersected (the zone body); its faces that lie on the host surface
    are offset and thickened; the zone body is deleted again. Returns (offset, thicken, face count).
    Every helper feature is owned by the component.
    """
    doc=c.doc;manager=typed(doc.FeatureManager,'IFeatureManager')
    host_body,mask_body=c.a._find_body(doc,host_name),c.a._find_body(doc,mask_name)
    c.require(host_body is not None and mask_body is not None,'Host or mask body is missing for the zone')
    host_faces=[f for f in com_get(host_body,'GetFaces') or []
                if not bool(com_get(com_get(f,'GetSurface'),'IsPlane'))]
    copies=[]
    for index,body in enumerate((host_body,mask_body)):
        existing=c.body_names()
        doc.ClearSelection2(True)
        c.require(bool(typed(body,'IBody2').Select2(False,create_select_data(doc,1))),'Cannot select a body to copy')
        feature=manager.InsertMoveCopyBody2(0.,0.,0.,0.,0.,0.,0.,0.,0.,0.,True,1)
        c.require(feature is not None,'Cannot copy a body for the patch zone')
        feature.Name=f'{name}_ZoneCopy{index+1}'
        c.feature_refs[str(feature.Name)]=persist(doc,feature)
        new=[b for b in c.bodies() if str(com_get(b,'Name')) not in existing]
        c.require(len(new)==1,'The body copy did not give one body')
        new[0].Name=f'{name}_ZoneCopy{index+1}'
        copies.append(str(com_get(new[0],'Name')))
    doc.ClearSelection2(True)
    for i,body_name in enumerate(copies):
        c.require(bool(typed(c.a._find_body(doc,body_name),'IBody2').Select2(i>0,create_select_data(doc,2))),
                  'Cannot select the zone copies')
    combined=manager.InsertCombineFeature(resolve_solidworks_constant('SWBODYINTERSECT'),None,None)
    c.require(combined is not None,'The mask does not overlap the host')
    combined.Name=name+'_Zone'
    c.feature_refs[str(combined.Name)]=persist(doc,combined)
    zone=[b for b in c.bodies() if str(com_get(b,'Name')) not in before]
    c.require(len(zone)==1,'The host and the mask must overlap in one piece')
    zone_body=zone[0];zone_body.Name=name+'_Zone'
    on_host=[f for f in com_get(zone_body,'GetFaces') or [] if _on_host(f,host_faces)]
    c.require(bool(on_host),'No face of the zone lies on the host surface')
    offset,sheets=offset_sheet(c,on_host,surface,existing_sheets)
    c.require(offset is not None and len(sheets)==1,'The zone faces do not form one offset sheet')
    offset.Name=name+'_Surface'
    c.feature_refs[str(offset.Name)]=persist(doc,offset)
    doc.ClearSelection2(True)
    c.require(bool(typed(sheets[0],'IBody2').Select2(False,create_select_data(doc,1))),'Cannot select the zone sheet')
    thicken=manager.FeatureBossThicken(surface['thickness']*.001,1 if surface['inward'] else 0,0,False,False,False,True)
    c.require(thicken is not None,'The zone sheet does not thicken either')
    doc.ClearSelection2(True)
    c.require(bool(typed(c.a._find_body(doc,name+'_Zone'),'IBody2').Select2(False,create_select_data(doc,1))),
              'Cannot select the zone body')
    removed=manager.InsertDeleteBody2(False)
    c.require(removed is not None,'Cannot remove the zone body')
    removed.Name=name+'_ZoneDelete'
    c.feature_refs[str(removed.Name)]=persist(doc,removed)
    doc.ClearSelection2(True)
    return offset,thicken,len(on_host)


def build_surface_patch(compiler,spec):
    c=compiler;doc=c.doc;a=c.a;name=spec['id'];surface=spec['surface']
    c.stage='native_surface_patch'
    host,mask=spec['seeds']
    host_bodies=c.components[host]['bodies'];mask_bodies=c.components[mask]['bodies']
    for role,key,owned in (('host',host,host_bodies),('mask',mask,mask_bodies)):
        consumer=c.components[key].get('consumed_by')
        if not owned and consumer:
            # Name the component that absorbed the body instead of a bare scope error.
            raise ProgramError('COMPONENT_CONSUMED',
                f'Surface patch {role} {key} has no live body: it is consumed by {consumer}',
                component=key,consumed_by=consumer,role=role,patch=name,stage=c.stage)
    c.require(len(host_bodies)==len(mask_bodies)==1,'Host and mask must each own one solid')
    host_body=a._find_body(doc,host_bodies[0]);before=c.body_names()
    curved=[f for f in com_get(host_body,'GetFaces')
            if not bool(com_get(com_get(f,'GetSurface'),'IsPlane'))]
    c.require(bool(curved),'Host has no curved faces')
    existing_sheets={persist(doc,b) for b in (typed(doc,'IPartDoc').GetBodies2(1,False) or [])}
    # Offset only the host faces under the mask (its box plus 1 mm): a sheet over the whole host runs
    # through concave stretches and the loft seam, where thickening fails (RearGlassRecess, round 1).
    zone=zone_faces(curved,a._find_body(doc,mask_bodies[0]))
    attempts=[zone,curved] if zone and len(zone)<len(curved) else [curved]
    offset=sheets=None
    for faces in attempts:
        offset,sheets=offset_sheet(c,faces,surface,existing_sheets)
        if offset is not None and len(sheets)==1:
            break
        if offset is not None:
            c.delete_feature(offset)
        offset=None
    c.require(offset is not None,'Native offset surface failed',faces=len(attempts[-1]))
    c.require(len(sheets)==1,'Host faces must form one connected offset sheet')
    offset.Name=name+'_Surface'
    c.feature_refs[str(offset.Name)]=persist(doc,offset)
    offset_faces=len(faces)
    doc.ClearSelection2(True)
    c.require(bool(typed(sheets[0],'IBody2').Select2(False,create_select_data(doc,1))),
              'Cannot select the owned offset sheet')
    thicken=typed(doc.FeatureManager,'IFeatureManager').FeatureBossThicken(
        surface['thickness']*.001,1 if surface['inward'] else 0,0,False,False,False,True)
    fallback_error=None
    if thicken is None:
        # Solid fallback: offset only the part of the host surface inside the mask (host copy x mask
        # copy), so stretches outside the mask (a thin loft tail) cannot break the thickening.
        c.delete_feature(offset)
        try:
            offset,thicken,offset_faces=zone_patch(c,name,surface,host_bodies[0],mask_bodies[0],
                                                  existing_sheets,before)
        except ProgramError as exc:
            fallback_error={'code':exc.code,'message':str(exc)}
            thicken=None
    if thicken is None:
        error=thicken_failure(c,faces,surface,existing_sheets,len(curved))
        if fallback_error:
            error.details['zone_fallback']=fallback_error
        raise error
    thicken.Name=name+'_Thicken'
    c.feature_refs[str(thicken.Name)]=persist(doc,thicken)
    for feature,key in [(offset,'offset_expression'),(thicken,'thickness_expression')]:
        if feature is offset and not surface['offset']:continue
        display=com_get(feature,'GetFirstDisplayDimension')
        c.require(display is not None,'Surface feature has no native driving dimension')
        dimension=short_dimension(com_get(display,'GetDimension2',0))
        c.require(dimension=='D1@'+str(feature.Name),'Unexpected surface driving dimension')
        c.add_equation(dimension,surface[key])
    solids=[b for b in c.bodies() if str(com_get(b,'Name')) not in before]
    c.require(len(solids)==1,'Surface recipe must produce one skin solid')
    doc.ClearSelection2(True)
    for i,body in enumerate([solids[0],a._find_body(doc,mask_bodies[0])]):
        c.require(bool(typed(body,'IBody2').Select2(i>0,create_select_data(doc,2))),
                  'Cannot select skin and clipping mask')
    feature=typed(doc.FeatureManager,'IFeatureManager').InsertCombineFeature(
        resolve_solidworks_constant('SWBODYINTERSECT'),None,None)
    c.require(feature is not None,'Mask does not produce a valid surface patch')
    feature.Name=name
    untouched=before-set(mask_bodies)
    bodies=c.bodies()
    c.require(untouched.issubset({str(com_get(b,'Name')) for b in bodies}),
              'Surface patch modified an unrelated body')
    patches=[b for b in bodies if str(com_get(b,'Name')) not in untouched]
    c.require(len(patches)==1,'Mask must intersect exactly one connected patch')
    patch=patches[0];patch.Name=name
    c.require(int(com_get(patch,'GetFaceCount'))>0,'Patch has no faces')
    c.components[mask]['bodies']=[];c.components[mask]['face_count']=0
    c.components[mask]['consumed_by']=name
    c.components[name]={'feature':name,'bodies':[name],
                        'face_count':int(com_get(patch,'GetFaceCount')),
                        'dependencies':[host,mask],'consumes':[mask],'offset_faces':offset_faces}
    # The thicken consumes the sheet; no visible auxiliary surface is delivered.
    remaining={persist(doc,b) for b in (typed(doc,'IPartDoc').GetBodies2(1,False) or [])}
    c.require(remaining==existing_sheets,'Surface recipe left an unconsumed sheet')
    doc.ClearSelection2(True)
