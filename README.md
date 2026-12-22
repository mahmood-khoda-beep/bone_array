# Blender Bone Array

A Blender add-on that works like the Array modifier, but for bones. It copies a bone together with its child bones and meshes, and keeps their parent relations.

## Features

- **Linear array:** set the count, axis and spacing.
- **Circular array:** around the 3D cursor, with a choice of X, Y or Z axis and either a total angle or a fixed angle per item.
- **Live update:** the array rebuilds when you change a setting, move the 3D cursor, or edit the source bone or mesh.
- **Apply or remove:** keep the copies as normal bones and meshes, or delete them.

## Install

1. In Blender, open **Edit > Preferences > Add-ons**.
2. From the menu in the top right, choose **Install from Disk** and select `bone_array.py`.

## Use

1. Select the armature, then select the source bone in Pose or Edit mode.
2. Press **N** in the 3D View and open the **Bone Array** tab.
3. Click **Add Linear** or **Add Circular** and adjust the settings.

## Limits

- Animation keyframes and drivers on bones are not copied.
- The armature needs a uniform scale (apply it with **Ctrl+A > Scale**).
- A rebuild replaces the copies, so don't edit them before applying.
- Meshes skinned to bones outside the arrayed segment are not copied.

Tested with Blender 5.3.1.
