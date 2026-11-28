# SPDX-License-Identifier: GPL-3.0-or-later
import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, StringProperty
from . import keymaps, favorites_io
from . import context as ctx

PACKAGE = __package__
ORIENTATION_ITEMS = [
	('GLOBAL', 'Global', 'Include Global when cycling transform orientations', 'ORIENTATION_GLOBAL', 1),
	('LOCAL', 'Local', 'Include Local when cycling transform orientations', 'ORIENTATION_LOCAL', 2),
	('NORMAL', 'Normal', 'Include Normal when cycling transform orientations', 'ORIENTATION_NORMAL', 4),
	('GIMBAL', 'Gimbal', 'Include Gimbal when cycling transform orientations', 'ORIENTATION_GIMBAL', 8),
	('VIEW', 'View', 'Include View when cycling transform orientations', 'ORIENTATION_VIEW', 16),
	('CURSOR', 'Cursor', 'Include Cursor when cycling transform orientations', 'ORIENTATION_CURSOR', 32),
	('PARENT', 'Parent', 'Include Parent when cycling transform orientations', 'ORIENTATION_PARENT', 64),
	('CUSTOM', 'Custom Orientations', 'Include custom orientations when cycling', 'EMPTY_AXIS', 128),
]
PIVOT_ITEMS = [
	('BOUNDING_BOX_CENTER', 'Bounding Box Center', 'Include Bounding Box Center when cycling pivot points', 'PIVOT_BOUNDBOX', 16),
	('CURSOR', '3D Cursor', 'Include 3D Cursor when cycling pivot points', 'PIVOT_CURSOR', 8),
	('INDIVIDUAL_ORIGINS', 'Individual Origins', 'Include Individual Origins when cycling pivot points', 'PIVOT_INDIVIDUAL', 2),
	('MEDIAN_POINT', 'Median Point', 'Include Median Point when cycling pivot points', 'PIVOT_MEDIAN', 1),
	('ACTIVE_ELEMENT', 'Active Element', 'Include Active Element when cycling pivot points', 'PIVOT_ACTIVE', 4),
]

def redraw(self=None, context=None):
	for win in bpy.context.window_manager.windows:
		for area in win.screen.areas:
			if area.type == 'VIEW_3D':
				area.tag_redraw()

def update_visibility(self, context):
	if self.universal_gizmo_enabled:
		self.universal_gizmo_visible = True
	redraw()

def handles_visible(context):
	return not preferences(context).show_visibility_toggle or context.window_manager.universal_gizmo_visible

def preferences(context):
	addon = context.preferences.addons.get(PACKAGE)
	return addon.preferences if addon else _Defaults()

class _Defaults:
	size = 1.0
	opacity = 0.9
	color_center = (0.96, 0.96, 0.96)
	color_hover = (1.0, 0.52, 0.12)
	color_hover_2 = (0.428691, 0.119538, 1.0)
	line_width = 2.0
	arrow_length = 2.3
	arrow_head_width = 0.2
	arrow_head_length = 0.55
	arrows_both_directions = False
	cube_size = 0.085
	plane_size = 0.34
	plane_offset = 0.44
	arc_radius = 0.96
	trackball_scale = 1.0
	trackball_opacity = 0.06
	screen_radius = 1.15
	center_radius = 0.18
	center_line_width = 3.75
	center_dot_radius = 0.06
	font_size = 15.0
	fade_inactive = True
	show_radians = False
	easy_flattening = True
	pie_cancel_margin = 36
	button_gap = 6
	toggle_distance = 1.0
	toggle_vertical_offset = 1.0
	toggle_order = ''
	show_visibility_toggle = True
	show_orientation_toggle = True
	show_pivot_toggle = False
	show_snap_toggle = False
	show_proportional_toggle = False
	show_search_toggle = True
	show_quick_favorites_toggle = True
	orientation_modes = {'GLOBAL', 'LOCAL', 'NORMAL'}
	pivot_modes = {'MEDIAN_POINT', 'INDIVIDUAL_ORIGINS', 'ACTIVE_ELEMENT'}

def colors(context):
	theme = context.preferences.themes[0].user_interface
	return (tuple(theme.axis_x), tuple(theme.axis_y), tuple(theme.axis_z))

def draw_appearance(layout, p):
	col = layout.column(align=True)
	col.use_property_split = False
	col.prop(p, 'arrows_both_directions')
	col.prop(p, 'fade_inactive')
	col.prop(p, 'show_radians')
	col.prop(p, 'easy_flattening')
	layout.use_property_split = True
	layout.prop(p, 'size')
	layout.prop(p, 'opacity')
	layout.prop(p, 'line_width')
	layout.prop(p, 'color_center')
	layout.prop(p, 'color_hover')
	layout.prop(p, 'color_hover_2')
	col = layout.column(align=True)
	for key in ('arrow_length', 'arrow_head_width', 'arrow_head_length',
				'plane_size', 'plane_offset', 'center_dot_radius', 'arc_radius'):
		col.prop(p, key)
	col.prop(p, 'screen_radius')
	col.prop(p, 'trackball_scale')
	col.prop(p, 'trackball_opacity')
	col.prop(p, 'cube_size')
	col.prop(p, 'center_radius')
	col.prop(p, 'center_line_width')
	col.prop(p, 'font_size')
	col.prop(p, 'pie_cancel_margin')
	col.prop(p, 'button_gap')
	col.prop(p, 'toggle_distance')
	col.prop(p, 'toggle_vertical_offset')

def draw_toggles(layout, p):
	from . import controls

	layout.label(text='Shortcut Buttons')
	col = layout.column(align=True)
	col.use_property_split = False
	kinds = controls.ordered_kinds(p)
	for index, kind in enumerate(kinds):
		name = controls.VISIBILITY[kind]
		row = col.row(align=True)
		row.prop(p, name)
		for up, icon in ((True, 'TRIA_UP'), (False, 'TRIA_DOWN')):
			arrow = row.row(align=True)
			arrow.enabled = index > 0 if up else index < len(kinds) - 1
			properties = arrow.operator('view3d.universal_gizmo_move_button', text='', icon=icon)
			properties.button = kind
			properties.up = up
		if kind in {'ORIENTATION', 'PIVOT'}:
			row = col.row()
			row.enabled = getattr(p, name)
			row.alignment = 'LEFT'
			row.scale_x = 1.0
			row.scale_y = 1.0
			items = ORIENTATION_ITEMS if kind == 'ORIENTATION' else PIVOT_ITEMS
			prefix = 'orientation' if kind == 'ORIENTATION' else 'pivot'
			for identifier, name, description, icon, value in items:
				row.prop(p, f'{prefix}_{identifier.lower()}', text='', icon=icon, toggle=True)

class UTG_Preferences(bpy.types.AddonPreferences):
	bl_idname = PACKAGE

	size: FloatProperty(name='Size Multiplier', default=1.0, min=0.4, max=4.0,
						description="Multiplies Blender's global gizmo size", update=redraw)
	opacity: FloatProperty(name='Opacity', default=0.9, min=0.05, max=1, update=redraw)
	color_center: FloatVectorProperty(name='Color Base', subtype='COLOR', size=3, default=_Defaults.color_center, min=0, max=1, update=redraw)
	color_hover: FloatVectorProperty(name='Color Hover', subtype='COLOR', size=3, default=_Defaults.color_hover, min=0, max=1, update=redraw)
	color_hover_2: FloatVectorProperty(name='Color Hover 2', subtype='COLOR', size=3, default=_Defaults.color_hover_2, min=0, max=1,
										description='Color of the second trackball rotation pie', update=redraw)
	line_width: FloatProperty(name='Line Width', default=2.0, min=1, max=6, update=redraw)
	arrow_length: FloatProperty(name='Arrow Length', default=2.3, min=0.8, max=3.5, update=redraw)
	arrow_head_width: FloatProperty(name='Arrowhead Width', default=0.2, min=0.04, max=0.5, update=redraw)
	arrow_head_length: FloatProperty(name='Arrowhead Length', default=0.55, min=0.1, max=1.5,
									description='Length of the tapered head, limited by the total arrow length', update=redraw)
	arrows_both_directions: BoolProperty(name='Arrows in Both Directions', default=False, update=redraw)
	cube_size: FloatProperty(name='Scale Cube Size', default=0.085, min=0.04, max=0.18, update=redraw)
	plane_size: FloatProperty(name='Location Square Size', default=0.34, min=0.08, max=0.65, update=redraw)
	plane_offset: FloatProperty(name='Location Square Offset', default=0.44, min=0.15, max=1.0, update=redraw)
	arc_radius: FloatProperty(name='Rotation Radius', default=0.96, min=0.5, max=1.6, update=redraw)
	trackball_scale: FloatProperty(name='Trackball Scale', default=_Defaults.trackball_scale, min=0.25, max=2,
									description='Scale of the trackball relative to the axis rotation radius', update=redraw)
	trackball_opacity: FloatProperty(name='Trackball Opacity', default=_Defaults.trackball_opacity, min=0, max=1,
									description='Opacity of the trackball fill. Zero hides the trackball', update=redraw)
	screen_radius: FloatProperty(name='Rotation Radius (Screen)', default=1.15, min=0.6, max=2, update=redraw)
	center_radius: FloatProperty(name='Scale Ring Radius', default=0.16, min=0.1, max=0.3, update=redraw)
	center_line_width: FloatProperty(name='Scale Ring Width', default=3.75, min=1, max=12,
									description='Line width of the uniform scale ring in pixels', update=redraw)
	center_dot_radius: FloatProperty(name='Location Dot Size', default=0.06, min=0.01, max=0.15,
									description='Radius of the center screen-space move dot in gizmo units', update=redraw)
	font_size: FloatProperty(name='Readout Font Size', default=15, min=10, max=30, update=redraw)
	fade_inactive: BoolProperty(name='Fade Other Handles During Drag', default=True, update=redraw)
	show_radians: BoolProperty(name='Show Radians', default=_Defaults.show_radians,
								description='Show radians alongside degrees in rotation readouts', update=redraw)
	easy_flattening: BoolProperty(name='Easy Vertex/Edge/Face Flattening', default=_Defaults.easy_flattening,
								description='Stop single-axis scale handles at zero instead of scaling negatively', update=redraw)
	pie_cancel_margin: IntProperty(name='Pie Cancel Margin', default=_Defaults.pie_cancel_margin, min=0, max=256, subtype='PIXEL',
									description='Extra space around the Quick Favorites pie before an outside click cancels it', update=redraw)
	button_gap: IntProperty(name='Button Gap', default=_Defaults.button_gap, min=0, max=48, subtype='PIXEL',
							description='Space between shortcut button icons in pixels', update=redraw)
	toggle_distance: FloatProperty(name='Button Offset Width', default=1.0, min=0.5, max=8,
								description='Distance of the toggle strip from the gizmo center in gizmo units', update=redraw)
	toggle_vertical_offset: FloatProperty(name='Button Offset Height', default=1.0, min=-8, max=8,
											description='Vertical offset of the first toggle button from the gizmo center in gizmo units', update=redraw)
	toggle_order: StringProperty(name='Shortcut Button Order', default=_Defaults.toggle_order,
								options={'HIDDEN'}, update=redraw)
	show_visibility_toggle: BoolProperty(name='Gizmo Visibility', default=True,
									description='Keep a visibility button available when the gizmo is hidden', update=redraw)
	show_orientation_toggle: BoolProperty(name='Transform Orientation', default=True, update=redraw)
	show_pivot_toggle: BoolProperty(name='Transform Pivot Point', default=False, update=redraw)
	show_snap_toggle: BoolProperty(name='Snapping', default=False, update=redraw)
	show_proportional_toggle: BoolProperty(name='Proportional Editing', default=False, update=redraw)
	show_search_toggle: BoolProperty(name='Search', default=_Defaults.show_search_toggle,
									description='Show a button that opens Blender Search (F3)', update=redraw)
	show_quick_favorites_toggle: BoolProperty(name='Quick Favorites', default=_Defaults.show_quick_favorites_toggle,
										description='Show a button that opens Blender Quick Favorites', update=redraw)
	orientation_modes: EnumProperty(name='Transform Orientations', items=ORIENTATION_ITEMS,
									default=_Defaults.orientation_modes, options={'ENUM_FLAG'}, update=redraw)
	pivot_modes: EnumProperty(name='Transform Pivot Points', items=PIVOT_ITEMS,
									default=_Defaults.pivot_modes, options={'ENUM_FLAG'}, update=redraw)

	def draw(self, context):
		keymaps.draw(self.layout, context)
		self.layout.separator()
		self.layout.operator('view3d.universal_gizmo_reset', icon='LOOP_BACK')
		draw_appearance(self.layout, self)
		self.layout.separator()
		draw_toggles(self.layout, self)
		self.layout.separator()
		favorites_io.draw(self.layout)

class UTG_OT_reset(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_reset'
	bl_label = 'Reset Appearance'
	bl_description = 'Restore default gizmo appearance and inherit the current Blender axis colors'

	def execute(self, context):
		p = preferences(context)
		for key in _Defaults.__dict__:
			if not key.startswith('_'):
				p.property_unset(key)
		context.preferences.is_dirty = True
		redraw()
		return {'FINISHED'}

class UTG_PT_main(bpy.types.Panel):
	bl_label = 'Universal Transform Gizmo'
	bl_idname = 'UTG_PT_main'
	bl_space_type = 'VIEW_3D'
	bl_region_type = 'UI'
	bl_category = 'Universal'

	def draw(self, context):
		layout = self.layout
		p = preferences(context)
		layout.operator('view3d.universal_gizmo_toggle', text='Show Universal Gizmo', icon='GIZMO',
						depress=context.window_manager.universal_gizmo_enabled).keep_button = False
		keymaps.draw(layout, context)
		if not context.space_data.show_gizmo:
			layout.prop(context.space_data, 'show_gizmo', text='Enable Viewport Gizmos', icon='ERROR')
		layout.separator()
		layout.label(text='Appearance')
		layout.operator('view3d.universal_gizmo_reset', icon='LOOP_BACK')
		draw_appearance(layout.column(), p)
		layout.separator()
		draw_toggles(layout.column(), p)
		layout.separator()
		favorites_io.draw(layout.column())

def draw_header(self, context):
	if context.mode in ctx.SUPPORTED_MODES:
		self.layout.operator('view3d.universal_gizmo_toggle', text='', icon='GIZMO',
						depress=context.window_manager.universal_gizmo_enabled).keep_button = False

def mode_property(property_name, identifier, name, description):
	def get(self):
		return identifier in getattr(self, property_name)

	def set(self, enabled):
		modes = getattr(self, property_name)
		if enabled:
			modes.add(identifier)
		else:
			modes.discard(identifier)
		setattr(self, property_name, modes)

	return BoolProperty(name=name, description=description, default=identifier in getattr(_Defaults, property_name),
						get=get, set=set, options={'SKIP_SAVE'})

for identifier, name, description, icon, value in ORIENTATION_ITEMS:
	UTG_Preferences.__annotations__[f'orientation_{identifier.lower()}'] = mode_property('orientation_modes', identifier, name, description)

for identifier, name, description, icon, value in PIVOT_ITEMS:
	UTG_Preferences.__annotations__[f'pivot_{identifier.lower()}'] = mode_property('pivot_modes', identifier, name, description)

CLASSES = (UTG_Preferences, UTG_OT_reset, UTG_PT_main)
