bl_info = {
    "name": "Bone Array",
    "author": "Claude",
    "version": (2, 0, 0),
    "blender": (4, 2, 0),
    "location": "View3D > Sidebar (N) > Bone Array",
    "description": "Linear and circular array of bones together with their child bones and meshes",
    "category": "Rigging",
}

import uuid
from math import radians

import bpy
from bpy.app.handlers import persistent
from mathutils import Matrix, Vector

SRC = "bone_array_uid"    # tag on source bones
COPY = "bone_array_copy"  # tag on generated bones and objects


# ---------------------------------------------------------------- helpers

def selected_bone_names(context):
    arm = context.object
    if context.mode == 'POSE':
        names = [b.name for b in (context.selected_pose_bones or []) if b.id_data == arm]
    elif context.mode == 'EDIT_ARMATURE':
        names = [b.name for b in (context.selected_bones or []) if b.id_data == arm.data]
    else:
        names = []
    if not names:
        active = arm.data.edit_bones.active if context.mode == 'EDIT_ARMATURE' else arm.data.bones.active
        if active:
            names = [active.name]
    return names


def remove_array(arm, uid):
    """Delete everything generated for this array. Armature must be in Object mode."""
    def belongs(o):  # a duplicated rig carries the same tags; leave its copies alone
        if any(m.type == 'ARMATURE' and m.object == arm for m in o.modifiers):
            return True
        while o:
            if o == arm:
                return True
            o = o.parent
        return False

    for obj in [o for o in bpy.data.objects if o.get(COPY) == uid and belongs(o)]:
        data = obj.data
        bpy.data.objects.remove(obj)
        if isinstance(data, bpy.types.Mesh) and data.users == 0:
            bpy.data.meshes.remove(data)

    bpy.ops.object.mode_set(mode='EDIT')
    bones = arm.data.edit_bones
    for bone in [b for b in bones if b.get(COPY) == uid]:
        bones.remove(bone)
    bpy.ops.object.mode_set(mode='OBJECT')


def skinned_meshes(arm, names):
    """Meshes deformed by the armature whose weights use ONLY the arrayed bones."""
    all_bones = set(arm.data.bones.keys())
    result = []
    for obj in bpy.context.scene.objects:
        if obj.type != 'MESH' or obj.get(COPY):
            continue
        if obj.parent == arm and obj.parent_type == 'BONE':
            continue
        if not any(m.type == 'ARMATURE' and m.object == arm for m in obj.modifiers):
            continue
        used = {g.group for v in obj.data.vertices for g in v.groups if g.weight > 0}
        weighted = {obj.vertex_groups[i].name for i in used if i < len(obj.vertex_groups)}
        weighted &= all_bones
        if weighted and weighted <= names:
            result.append(obj)
    return result


def retarget(item, arm, bone_map, obj_map):
    """Point a constraint (or constraint target) at the copied bone / object."""
    for target_attr, bone_attr in (("target", "subtarget"), ("pole_target", "pole_subtarget")):
        target = getattr(item, target_attr, None)
        if target is None:
            continue
        if target == arm:
            name = getattr(item, bone_attr, "")
            if name in bone_map:
                setattr(item, bone_attr, bone_map[name])
        elif target in obj_map:
            setattr(item, target_attr, obj_map[target])


def retarget_constraint(con, arm, bone_map, obj_map):
    retarget(con, arm, bone_map, obj_map)
    for target in getattr(con, "targets", []):  # Armature constraint
        retarget(target, arm, bone_map, obj_map)


def retarget_modifiers(obj, obj_map):
    for mod in obj.modifiers:
        for prop in mod.bl_rna.properties:
            if prop.type == 'POINTER' and not prop.is_readonly:
                value = getattr(mod, prop.identifier)
                if isinstance(value, bpy.types.Object) and value in obj_map:
                    setattr(mod, prop.identifier, obj_map[value])


def copy_pose_settings(src, dst):
    dst.rotation_mode = src.rotation_mode
    dst.location = src.location
    dst.rotation_euler = src.rotation_euler
    dst.rotation_quaternion = src.rotation_quaternion
    dst.rotation_axis_angle = src.rotation_axis_angle
    dst.scale = src.scale
    for attr in ("lock_location", "lock_rotation", "lock_scale", "lock_rotation_w",
                 "ik_stretch", "lock_ik_x", "lock_ik_y", "lock_ik_z",
                 "use_ik_limit_x", "use_ik_limit_y", "use_ik_limit_z",
                 "ik_min_x", "ik_max_x", "ik_min_y", "ik_max_y", "ik_min_z", "ik_max_z",
                 "custom_shape", "custom_shape_scale_xyz", "custom_shape_translation",
                 "custom_shape_rotation_euler", "use_custom_shape_bone_size"):
        setattr(dst, attr, getattr(src, attr))
    for key in src.keys():
        try:
            dst[key] = src[key]
        except (TypeError, KeyError):
            pass


# ---------------------------------------------------------------- core

def build_array(context, arm, uid, transforms, include_children, linked, skinned):
    """transforms: one world-space matrix per copy. Replaces any previous copies."""
    bpy.ops.object.mode_set(mode='OBJECT')
    remove_array(arm, uid)
    bones = arm.data.bones
    names = {b.name for b in bones if b.get(SRC) == uid}
    if include_children:
        for name in list(names):
            names.update(c.name for c in bones[name].children_recursive if not c.get(COPY))

    # Parents first
    ordered = sorted(names, key=lambda n: (len(bones[n].parent_recursive), n))

    attached = []
    for child in arm.children:
        if child.parent_type == 'BONE' and child.parent_bone in names and not child.get(COPY):
            attached.append(child)
            attached.extend(o for o in child.children_recursive if not o.get(COPY))
    skins = [o for o in skinned_meshes(arm, names) if o not in attached] if skinned else []
    sources = attached + skins

    world = arm.matrix_world.copy()
    local = [world.inverted() @ t @ world for t in transforms]  # armature space

    # 1. Bones
    bpy.ops.object.mode_set(mode='EDIT')
    edit = arm.data.edit_bones
    maps = []
    for matrix in local:
        bone_map = {}
        for name in ordered:
            src = edit[name]
            new = edit.new(name)
            new.head = matrix @ src.head
            new.tail = matrix @ src.tail
            new.align_roll(matrix.to_3x3() @ src.z_axis)
            if src.parent and src.parent.name in bone_map:
                new.parent = edit[bone_map[src.parent.name]]
                new.use_connect = src.use_connect
            else:
                new.parent = src.parent
                new.use_connect = False
            for attr in ("use_deform", "inherit_scale", "use_inherit_rotation",
                         "use_local_location", "use_relative_parent", "envelope_distance",
                         "envelope_weight", "head_radius", "tail_radius",
                         "bbone_segments", "bbone_x", "bbone_z"):
                setattr(new, attr, getattr(src, attr))
            for collection in src.collections:
                collection.assign(new)
            new[COPY] = uid
            bone_map[name] = new.name
        maps.append(bone_map)
    bpy.ops.object.mode_set(mode='OBJECT')

    # 2. Objects
    obj_maps = []
    for matrix, world_t, bone_map in zip(local, transforms, maps):
        obj_map = {}
        for obj in sources:
            new = obj.copy()
            # Skinned meshes need their own data: vertex groups get renamed
            if obj.data and (not linked or obj in skins
                             or (obj.type == 'MESH' and obj.vertex_groups)):
                new.data = obj.data.copy()
            for collection in obj.users_collection:
                collection.objects.link(new)
            new[COPY] = uid
            obj_map[obj] = new

        for obj, new in obj_map.items():
            if obj in skins:
                if obj.parent == arm:
                    new.matrix_parent_inverse = matrix @ obj.matrix_parent_inverse
                elif obj.parent is None:
                    new.matrix_basis = world_t @ obj.matrix_basis
                else:
                    new.parent = None
                    new.matrix_world = world_t @ obj.matrix_world
                for old_name, new_name in bone_map.items():
                    group = new.vertex_groups.get(old_name)
                    if group:
                        group.name = new_name
            elif obj.parent == arm and obj.parent_type == 'BONE':
                # Same local offset, new bone -> same relation as the original
                new.parent_bone = bone_map[obj.parent_bone]
                new.matrix_parent_inverse = obj.matrix_parent_inverse.copy()
                new.matrix_basis = obj.matrix_basis.copy()
            else:
                new.parent = obj_map[obj.parent]
            if obj not in skins:  # bone-parented meshes can have weights too
                for old_name, new_name in bone_map.items():
                    group = new.vertex_groups.get(old_name) if new.type == 'MESH' else None
                    if group:
                        group.name = new_name
            for con in new.constraints:
                retarget_constraint(con, arm, bone_map, obj_map)
            retarget_modifiers(new, obj_map)
        obj_maps.append(obj_map)

    # 3. Pose settings and bone constraints (after objects, so targets exist)
    for bone_map, obj_map in zip(maps, obj_maps):
        for old_name, new_name in bone_map.items():
            src, dst = arm.pose.bones[old_name], arm.pose.bones[new_name]
            copy_pose_settings(src, dst)
            for con in src.constraints:
                retarget_constraint(dst.constraints.copy(con), arm, bone_map, obj_map)

    # 4. Place bone-parented copies so they sit on their bone exactly like the original
    context.view_layer.update()
    for bone_map, obj_map in zip(maps, obj_maps):
        for obj, new in obj_map.items():
            if not (obj.parent == arm and obj.parent_type == 'BONE') or obj.constraints:
                continue
            old_bone = arm.pose.bones[obj.parent_bone]
            new_bone = arm.pose.bones[new.parent_bone]
            wanted = (world @ new_bone.matrix @ old_bone.matrix.inverted()
                      @ world.inverted() @ obj.matrix_world)
            basis = new.matrix_basis.copy()
            new.matrix_parent_inverse = (new.matrix_parent_inverse @ basis
                                         @ new.matrix_world.inverted() @ wanted
                                         @ basis.inverted())

    return len(ordered), len(sources)


# ---------------------------------------------------------------- live update

_busy = False


def transforms_for(context, arm, item):
    steps = range(1, item.count)
    if item.mode == 'LINEAR':
        direction = Vector([1.0 if a == item.axis else 0.0 for a in "XYZ"])
        return [Matrix.Translation(direction * item.spacing * i) for i in steps]
    pivot = context.scene.cursor.location.copy()
    if item.use_step:
        step = item.step
    else:
        full = abs(abs(item.angle) - radians(360)) < 1e-4
        step = item.angle / (item.count if full else item.count - 1)
    return [Matrix.Translation(pivot) @ Matrix.Rotation(step * i, 4, item.axis)
            @ Matrix.Translation(-pivot) for i in steps]


def signature(context, arm, item):
    """Fingerprint of everything outside the settings that affects the result."""
    def flat(m):
        return tuple(round(v, 4) for row in m for v in row)

    sources = {b.name for b in arm.data.bones if b.get(SRC) == item.uid}
    if item.include_children:
        for name in list(sources):
            sources.update(c.name for c in arm.data.bones[name].children_recursive
                           if not c.get(COPY))
    state = [flat(arm.matrix_world)]
    if item.mode == 'CIRCULAR':
        state.append(tuple(round(v, 4) for v in context.scene.cursor.location))
    for name in sorted(sources):
        bone, pose = arm.data.bones[name], arm.pose.bones[name]
        state += [name, flat(bone.matrix_local), round(bone.length, 4),
                  flat(pose.matrix_basis), len(pose.constraints)]
    for obj in context.scene.objects:
        if obj.get(COPY):
            continue
        if ((obj.parent == arm and obj.parent_bone in sources)
                or (obj.parent and obj.parent.parent == arm and obj.parent.parent_bone in sources)
                or any(m.type == 'ARMATURE' and m.object == arm for m in obj.modifiers)):
            state += [obj.name, flat(obj.matrix_basis), flat(obj.matrix_parent_inverse),
                      len(obj.modifiers), len(obj.data.vertices) if obj.type == 'MESH' else 0]
    return str(hash(repr(state)))


def rebuild(context, arm, item):
    global _busy
    if _busy or not arm.visible_get():
        return
    _busy = True
    view_layer = context.view_layer
    previous = view_layer.objects.active
    previous_name = previous.name if previous else ""
    mode = previous.mode if previous else 'OBJECT'
    try:
        if mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        view_layer.objects.active = arm
        build_array(context, arm, item.uid, transforms_for(context, arm, item),
                    item.include_children, item.linked, item.skinned)
        item.signature = signature(context, arm, item)
    finally:
        restored = bpy.data.objects.get(previous_name)
        view_layer.objects.active = restored or arm
        if restored and restored.mode != mode:
            bpy.ops.object.mode_set(mode=mode)
        _busy = False


def on_change(item, context):
    if not _busy:
        rebuild(context, item.id_data, item)


def watch():
    """Rebuild when the 3D cursor or the source bones / meshes change."""
    context = bpy.context
    try:
        windows = context.window_manager.windows
        # Never rebuild in the middle of a drag, or while editing a mesh or bones
        if _busy or any(len(getattr(w, "modal_operators", ())) for w in windows):
            return 0.15
        if context.mode not in {'OBJECT', 'POSE'}:
            return 0.15
        for arm in [o for o in context.view_layer.objects if o.type == 'ARMATURE']:
            for item in arm.bone_arrays:
                if item.live and signature(context, arm, item) != item.signature:
                    if windows:
                        with context.temp_override(window=windows[0]):
                            rebuild(bpy.context, arm, item)
                    else:
                        rebuild(context, arm, item)
    except Exception as error:  # an exception would silently stop the timer
        print("Bone Array live update:", error)
    return 0.15


@persistent
def restart_watch(*_):
    if not bpy.app.timers.is_registered(watch):
        bpy.app.timers.register(watch, first_interval=0.5, persistent=True)


class BoneArraySettings(bpy.types.PropertyGroup):
    uid: bpy.props.StringProperty()
    signature: bpy.props.StringProperty()
    mode: bpy.props.EnumProperty(name="Type", update=on_change, items=[
        ('LINEAR', "Linear", ""), ('CIRCULAR', "Circular", "Around the 3D cursor")])
    count: bpy.props.IntProperty(name="Count", default=4, min=1, soft_max=64, max=500,
                                 description="Total items, including the original",
                                 update=on_change)
    axis: bpy.props.EnumProperty(name="Axis", default='X', update=on_change,
                                 items=[(a, a, f"World {a} axis") for a in "XYZ"])
    spacing: bpy.props.FloatProperty(name="Spacing", default=2.0, unit='LENGTH',
                                     description="Distance between items; negative reverses",
                                     update=on_change)
    use_step: bpy.props.BoolProperty(name="Fixed Angle Spacing", update=on_change)
    step: bpy.props.FloatProperty(name="Angle Spacing", default=radians(30),
                                  subtype='ANGLE', update=on_change)
    angle: bpy.props.FloatProperty(name="Total Angle", default=radians(360), subtype='ANGLE',
                                   min=radians(-360), max=radians(360), update=on_change)
    include_children: bpy.props.BoolProperty(name="Child Bones", default=True, update=on_change)
    skinned: bpy.props.BoolProperty(name="Skinned Meshes", default=True, update=on_change)
    linked: bpy.props.BoolProperty(name="Linked Mesh Data", default=True, update=on_change)
    live: bpy.props.BoolProperty(name="Follow Cursor and Source", default=True)


# ---------------------------------------------------------------- operators

def is_armature(context):
    obj = context.object
    return (obj is not None and obj.type == 'ARMATURE'
            and context.mode in {'OBJECT', 'POSE', 'EDIT_ARMATURE'})


class ARMATURE_OT_bone_array_add(bpy.types.Operator):
    bl_idname = "armature.bone_array_add"
    bl_label = "Add Bone Array"
    bl_options = {'REGISTER', 'UNDO'}

    mode: bpy.props.EnumProperty(items=[('LINEAR', "Linear", ""),
                                        ('CIRCULAR', "Circular", "")])

    @classmethod
    def poll(cls, context):
        return is_armature(context)

    def execute(self, context):
        arm = context.object
        start_mode = arm.mode
        names = selected_bone_names(context)
        bpy.ops.object.mode_set(mode='OBJECT')  # syncs edit-mode changes
        bones = arm.data.bones
        scale = arm.matrix_world.to_scale()
        error = None
        if not names:
            error = "Select at least one bone"
        elif any(COPY in bones[n] for n in names):
            error = "Select the original bone, not an array copy"
        elif any(bones[n].get(SRC) in {i.uid for i in arm.bone_arrays} for n in names):
            error = "This bone already has an array; change its settings in the panel"
        elif max(scale) - min(scale) > 1e-4 or arm.matrix_world.is_negative:
            error = "Apply the armature's scale first (Ctrl+A > Scale)"
        if not error:
            # Clean up copies left by version 1 of this add-on
            for old in {bones[n][SRC] for n in names if SRC in bones[n]}:
                remove_array(arm, old)
                bones = arm.data.bones
            item = arm.bone_arrays.add()
            item.uid = uuid.uuid4().hex
            for name in names:
                bones[name][SRC] = item.uid
            global _busy
            _busy = True  # set both without rebuilding twice
            item.mode = self.mode
            item.axis = 'X' if self.mode == 'LINEAR' else 'Z'
            _busy = False
            rebuild(context, arm, item)
        bpy.ops.object.mode_set(mode=start_mode)
        if error:
            self.report({'ERROR'}, error)
            return {'CANCELLED'}
        return {'FINISHED'}


class ARMATURE_OT_bone_array_remove(bpy.types.Operator):
    bl_idname = "armature.bone_array_remove"
    bl_label = "Remove Bone Array"
    bl_options = {'REGISTER', 'UNDO'}

    index: bpy.props.IntProperty()
    keep: bpy.props.BoolProperty()  # True: keep the copies as normal bones and meshes

    @classmethod
    def poll(cls, context):
        return is_armature(context)

    def execute(self, context):
        arm = context.object
        mode = arm.mode
        uid = arm.bone_arrays[self.index].uid
        bpy.ops.object.mode_set(mode='OBJECT')
        if self.keep:
            for thing in [*arm.data.bones, *bpy.data.objects]:
                if thing.get(COPY) == uid:
                    del thing[COPY]
        else:
            remove_array(arm, uid)
        for bone in arm.data.bones:
            if bone.get(SRC) == uid:
                del bone[SRC]
        arm.bone_arrays.remove(self.index)
        bpy.ops.object.mode_set(mode=mode)
        return {'FINISHED'}


class VIEW3D_PT_bone_array(bpy.types.Panel):
    bl_label = "Bone Array"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "Bone Array"

    def draw(self, context):
        layout = self.layout
        if not is_armature(context):
            layout.label(text="Select the armature to edit arrays")
            return
        row = layout.row(align=True)
        row.operator("armature.bone_array_add", text="Add Linear", icon='MOD_ARRAY').mode = 'LINEAR'
        row.operator("armature.bone_array_add", text="Add Circular", icon='MESH_CIRCLE').mode = 'CIRCULAR'

        arm = context.object
        for index, item in enumerate(arm.bone_arrays):
            box = layout.box()
            names = [b.name for b in arm.data.bones if b.get(SRC) == item.uid]
            box.label(text=", ".join(names) or "(source bone missing)", icon='BONE_DATA')
            box.row().prop(item, "mode", expand=True)
            box.prop(item, "count")
            box.row().prop(item, "axis", expand=True)
            if item.mode == 'LINEAR':
                box.prop(item, "spacing")
            else:
                box.label(text="Center: 3D cursor", icon='PIVOT_CURSOR')
                box.prop(item, "use_step")
                box.prop(item, "step" if item.use_step else "angle")
            col = box.column()
            for prop in ("include_children", "skinned", "linked", "live"):
                col.prop(item, prop)
            row = box.row(align=True)
            op = row.operator("armature.bone_array_remove", text="Apply", icon='CHECKMARK')
            op.index, op.keep = index, True
            op = row.operator("armature.bone_array_remove", text="Remove", icon='TRASH')
            op.index, op.keep = index, False


classes = (BoneArraySettings, ARMATURE_OT_bone_array_add,
           ARMATURE_OT_bone_array_remove, VIEW3D_PT_bone_array)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Object.bone_arrays = bpy.props.CollectionProperty(type=BoneArraySettings)
    bpy.app.handlers.load_post.append(restart_watch)
    restart_watch()


def unregister():
    if bpy.app.timers.is_registered(watch):
        bpy.app.timers.unregister(watch)
    bpy.app.handlers.load_post.remove(restart_watch)
    del bpy.types.Object.bone_arrays
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
