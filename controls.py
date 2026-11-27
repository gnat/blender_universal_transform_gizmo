# SPDX-License-Identifier: GPL-3.0-or-later
import ast
import bpy
import blf
import gpu
from bpy.props import BoolProperty, EnumProperty, FloatProperty
from gpu_extras.batch import batch_for_shader
from mathutils import Matrix, Vector
from . import settings, interaction, gizmos, favorites
from . import context as ctx

ICON_SIZE = 24.0
_SEARCHES = []

KINDS = (
	('VISIBILITY', 'Gizmo Visibility', 'Show or hide the gizmo while keeping its visibility button'),
	('ORIENTATION', 'Transform Orientation', 'Cycle Blender transform orientations'),
	('PIVOT', 'Transform Pivot Point', 'Cycle Blender transform pivot points'),
	('SNAP', 'Snapping', 'Toggle Blender snapping'),
	('PROPORTIONAL', 'Proportional Editing', 'Toggle proportional editing in the current mode'),
	('QUICK_FAVORITES', 'Quick Favorites', 'Open Blender Quick Favorites'),
	('SEARCH', 'Search', 'Open Blender Search (F3)'),
)
VISIBILITY = {
	'VISIBILITY': 'show_visibility_toggle',
	'ORIENTATION': 'show_orientation_toggle',
	'PIVOT': 'show_pivot_toggle',
	'SNAP': 'show_snap_toggle',
	'PROPORTIONAL': 'show_proportional_toggle',
	'QUICK_FAVORITES': 'show_quick_favorites_toggle',
	'SEARCH': 'show_search_toggle',
}

def orientation_values(context):
	slot = context.scene.transform_orientation_slots[0]
	values = list(slot.bl_rna.properties['type'].enum_items.keys())
	# RNA's static enum list omits custom orientations. A rejected empty value
	# exposes the context's valid identifiers without changing the setting.
	try:
		slot.type = ''
	except TypeError as error:
		try:
			available = ast.literal_eval(str(error).partition(' not found in ')[2])
		except (ValueError, SyntaxError):
			available = ()
		if isinstance(available, (tuple, list)) and available and all(isinstance(value, str) for value in available):
			values = list(available)
	if slot.type not in values:
		values.append(slot.type)
	enabled = settings.preferences(context).orientation_modes
	builtins = set(slot.bl_rna.properties['type'].enum_items.keys())
	return [value for value in values if value in enabled or (value not in builtins and 'CUSTOM' in enabled)]

def proportional_property(context):
	if context.mode == 'OBJECT':
		return 'use_proportional_edit_objects'
	if context.mode == 'EDIT_MESH':
		return 'use_proportional_edit'

def ordered_kinds(preferences):
	kinds = []
	order = preferences.toggle_order.split(',')
	if 'SEARCH' not in order and 'QUICK_FAVORITES' in order:
		order.insert(order.index('QUICK_FAVORITES') + 1, 'SEARCH')
	for kind in order + list(VISIBILITY):
		if kind in VISIBILITY and kind not in kinds:
			kinds.append(kind)
	return kinds

def visible_kinds(context, preferences):
	handles_visible = settings.handles_visible(context)
	return [kind for kind in ordered_kinds(preferences) if getattr(preferences, VISIBILITY[kind])
			and (handles_visible or kind in {'VISIBILITY', 'QUICK_FAVORITES', 'SEARCH'})
			and (kind != 'PROPORTIONAL' or proportional_property(context) is not None)
			and (kind != 'QUICK_FAVORITES' or favorites.available(context))]

def state(context, kind):
	tool_settings = context.scene.tool_settings
	if kind == 'SEARCH':
		return 'Search', 'VIEWZOOM', False
	if kind == 'QUICK_FAVORITES':
		return 'Quick Favorites', 'SOLO_OFF', False
	if kind == 'VISIBILITY':
		visible = settings.handles_visible(context)
		return ('Visible' if visible else 'Hidden'), ('HIDE_OFF' if visible else 'HIDE_OFF'), False
	if kind == 'ORIENTATION':
		slot = context.scene.transform_orientation_slots[0]
		item = slot.bl_rna.properties['type'].enum_items.get(slot.type)
		return (item.name, item.icon, False) if item else (slot.type, 'ORIENTATION_LOCAL', False)
	if kind == 'PIVOT':
		item = tool_settings.bl_rna.properties['transform_pivot_point'].enum_items[tool_settings.transform_pivot_point]
		return item.name, item.icon, False
	if kind == 'SNAP':
		enabled = tool_settings.use_snap
		return ('On' if enabled else 'Off'), ('SNAP_ON' if enabled else 'SNAP_OFF'), enabled
	prop = proportional_property(context)
	enabled = prop is not None and getattr(tool_settings, prop)
	icon = 'PROP_OFF'
	if enabled:
		icon = 'PROP_ON'
		if context.mode != 'OBJECT':
			if tool_settings.use_proportional_connected:
				icon = 'PROP_CON'
			elif tool_settings.use_proportional_projected:
				icon = 'PROP_PROJECTED'
	return ('On' if enabled else 'Off'), icon, enabled

def cycle(context, kind, reverse=False):
	tool_settings = context.scene.tool_settings
	if kind == 'VISIBILITY':
		context.window_manager.universal_gizmo_visible = not context.window_manager.universal_gizmo_visible
	elif kind == 'SNAP':
		tool_settings.use_snap = not tool_settings.use_snap
	elif kind == 'PROPORTIONAL':
		prop = proportional_property(context)
		if prop is None:
			return
		setattr(tool_settings, prop, not getattr(tool_settings, prop))
	else:
		if kind == 'ORIENTATION':
			owner = context.scene.transform_orientation_slots[0]
			prop = 'type'
			values = orientation_values(context)
		else:
			owner, prop = tool_settings, 'transform_pivot_point'
			enabled = settings.preferences(context).pivot_modes
			values = [item[0] for item in settings.PIVOT_ITEMS if item[0] in enabled]
		if not values:
			return
		current = getattr(owner, prop)
		index = values.index(current) if current in values else (0 if reverse else -1)
		setattr(owner, prop, values[(index + (-1 if reverse else 1)) % len(values)])
	settings.redraw()

class UTG_OT_toggle_visibility(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_toggle'
	bl_label = 'Show / Hide the Universal Transform Gizmo'
	bl_description = 'Show / Hide the Universal Transform Gizmo'

	keep_button: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

	@classmethod
	def description(cls, context, properties):
		if properties.keep_button:
			return 'Hide the gizmo and keep this button visible' if settings.handles_visible(context) else 'Show the gizmo'
		return cls.bl_description

	def execute(self, context):
		wm = context.window_manager
		prop = 'universal_gizmo_visible' if self.keep_button else 'universal_gizmo_enabled'
		setattr(wm, prop, not getattr(wm, prop))
		return {'FINISHED'}

class UTG_OT_cycle_setting(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_cycle_setting'
	bl_label = 'Universal Gizmo Setting'
	bl_options = {'UNDO', 'INTERNAL'}

	setting: EnumProperty(items=[item for item in KINDS if item[0] not in {'SEARCH', 'QUICK_FAVORITES'}])
	reverse: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

	@classmethod
	def description(cls, context, properties):
		label = next(item[1] for item in KINDS if item[0] == properties.setting)
		value = state(context, properties.setting)[0]
		return f'{label}: {value}\nLeft-click: next; Right-click: previous'

	def invoke(self, context, event):
		self.reverse = event.type == 'RIGHTMOUSE'
		return self.execute(context)

	def execute(self, context):
		cycle(context, self.setting, self.reverse)
		return {'FINISHED'}

class UTG_OT_move_button(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_move_button'
	bl_label = 'Reorder Shortcut Button'
	bl_options = {'INTERNAL'}

	button: EnumProperty(items=KINDS, options={'HIDDEN', 'SKIP_SAVE'})
	up: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})

	@classmethod
	def description(cls, context, properties):
		label = next(item[1] for item in KINDS if item[0] == properties.button)
		return f'Move {label} {"up" if properties.up else "down"}'

	def execute(self, context):
		p = settings.preferences(context)
		kinds = ordered_kinds(p)
		index = kinds.index(self.button)
		target = index + (-1 if self.up else 1)
		if not 0 <= target < len(kinds):
			return {'CANCELLED'}
		kinds[index], kinds[target] = kinds[target], kinds[index]
		p.toggle_order = ','.join(kinds)
		context.preferences.is_dirty = True
		return {'FINISHED'}

class MenuLauncher:
	def invoke(self, context, event):
		self.mouse = (event.mouse_region_x, event.mouse_region_y)
		if event.type in {'LEFTMOUSE', 'RIGHTMOUSE'} and event.value in {'PRESS', 'DOUBLE_CLICK'}:
			self.button = event.type
			context.window_manager.modal_handler_add(self)
			return {'RUNNING_MODAL'}
		return self.execute(context)

	def modal(self, context, event):
		if event.type == 'ESC' and event.value == 'PRESS':
			return {'CANCELLED'}
		if event.type == self.button and event.value == 'RELEASE':
			self.mouse = (event.mouse_region_x, event.mouse_region_y)
			return self.execute(context)
		return {'RUNNING_MODAL'}

class SearchNote:
	def __init__(self, context, regions):
		self.window, self.area, self.region = context.window, context.area, context.region
		self.screen, self.regions = context.window.screen, regions
		self.handler, self.bounds = None, None
		self.scale = context.preferences.system.ui_scale
		self.font_size = 10 * self.scale
		self.shader = gpu.shader.from_builtin('UNIFORM_COLOR')
		_SEARCHES.append(self)
		bpy.app.timers.register(self, first_interval=0.05)

	def __call__(self):
		try:
			if self.window.screen != self.screen or self.area.type != 'VIEW_3D':
				self.finish()
				return None
			with bpy.context.temp_override(window=self.window, area=self.area, region=self.region):
				popups = favorites.native_favorites.popup_regions(bpy.context)
			rects = [rect for address, rect in popups.items() if address in self.regions]
			if not rects:
				self.finish()
				return None
			bounds = min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)
			if bounds != self.bounds:
				self.layout(bounds)
				if self.handler is None:
					self.handler = bpy.types.SpaceView3D.draw_handler_add(self.draw, (), 'WINDOW', 'POST_PIXEL')
				self.area.tag_redraw()
		except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError, KeyError, OSError):
			self.finish()
			return None
		return 0.1

	def layout(self, bounds):
		self.bounds = bounds
		scale = self.scale
		blf.size(0, self.font_size)
		with bpy.context.temp_override(window=self.window, area=self.area, region=self.region):
			left, right = favorites.viewport_bounds(bpy.context)
		width = max(self.font_size, min(bounds[2] - bounds[0] - 24 * scale, right - left - 32 * scale))
		self.lines = favorites.wrap_label('Right click and "Add to Quick Favorites" to add to gizmo pie menu.', width)
		width = max(blf.dimensions(0, line)[0] for line in self.lines) + 16 * scale
		height = len(self.lines) * self.font_size * 1.25 + 12 * scale
		x = min(max(bounds[0] - self.region.x + 12 * scale, left + 8 * scale), right - width - 8 * scale)
		y = bounds[1] - self.region.y - 4 * scale - height
		if y < 8 * scale:
			y = bounds[3] - self.region.y + 4 * scale
		y = min(max(y, 8 * scale), self.region.height - height - 8 * scale)
		self.rect = x, y, x + width, y + height
		self.background = batch_for_shader(self.shader, 'TRIS', {'pos': favorites.rounded_rectangle(self.rect, 4 * scale)})

	def draw(self):
		if bpy.context.area != self.area or bpy.context.region != self.region:
			return
		blend = gpu.state.blend_get()
		try:
			gpu.state.blend_set('ALPHA')
			theme = bpy.context.preferences.themes[0].user_interface.wcol_menu_back
			self.shader.bind()
			self.shader.uniform_float('color', tuple(theme.inner[:3]) + (0.95,))
			self.background.draw(self.shader)
			blf.size(0, self.font_size)
			for i, line in enumerate(self.lines):
				favorites.text_at(line, (self.rect[0] + self.rect[2]) / 2,
					self.rect[3] - self.font_size * (1.1 + i * 1.25), tuple(theme.text) + (1,))
		finally:
			gpu.state.blend_set(blend)

	def finish(self):
		if self.handler is not None:
			bpy.types.SpaceView3D.draw_handler_remove(self.handler, 'WINDOW')
			self.handler = None
		if bpy.app.timers.is_registered(self):
			bpy.app.timers.unregister(self)
		if self in _SEARCHES:
			_SEARCHES.remove(self)
		try:
			self.area.tag_redraw()
		except ReferenceError:
			pass

def invoke_search(context):
	for search in list(_SEARCHES):
		search.finish()
	if not settings.preferences(context).show_quick_favorites_toggle:
		bpy.ops.wm.search_menu('INVOKE_DEFAULT')
		return
	try:
		before = favorites.native_favorites.popup_regions(context)
	except (AttributeError, RuntimeError, TypeError, ValueError, KeyError, OSError):
		before = None
	bpy.ops.wm.search_menu('INVOKE_DEFAULT')
	if before is not None:
		after = favorites.native_favorites.popup_regions(context)
		regions = after.keys() - before.keys()
		if regions:
			SearchNote(context, regions)

class UTG_OT_search(MenuLauncher, bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_search'
	bl_label = 'Search'
	bl_description = 'Open Blender Search (F3)'
	bl_options = {'INTERNAL'}

	def execute(self, context):
		favorites.defer(context, invoke_search)
		return {'FINISHED'}

class UTG_OT_quick_favorites(MenuLauncher, bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_quick_favorites'
	bl_label = 'Quick Favorites'
	bl_description = 'Open Blender Quick Favorites'
	bl_options = {'INTERNAL'}
	anchor_x: FloatProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
	anchor_y: FloatProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})

	def execute(self, context):
		anchor = (self.anchor_x, self.anchor_y) if self.anchor_x >= 0 and self.anchor_y >= 0 else getattr(self, 'mouse', None)
		favorites.open_menu(context, anchor)
		return {'FINISHED'}

class UTG_GGT_controls(bpy.types.GizmoGroup):
	bl_idname = 'UTG_GGT_controls'
	bl_label = 'Universal Shortcut Buttons'
	bl_space_type = 'VIEW_3D'
	bl_region_type = 'WINDOW'
	bl_options = {'3D', 'PERSISTENT', 'SCALE', 'SHOW_MODAL_ALL'}

	@classmethod
	def poll(cls, context):
		p = settings.preferences(context)
		return gizmos.UTG_GGT_universal.available(context) and bool(visible_kinds(context, p))

	@classmethod
	def setup_keymap(cls, keyconfig):
		keymap = keyconfig.keymaps.get('Universal Transform Mode Buttons')
		if keymap is None:
			keymap = keyconfig.keymaps.new(name='Universal Transform Mode Buttons', space_type='VIEW_3D')
			for button in ('LEFTMOUSE', 'RIGHTMOUSE'):
				keymap.keymap_items.new('gizmogroup.gizmo_tweak', button, 'PRESS', any=True)
		return keymap

	def setup(self, context):
		self.buttons = {}
		self.variants = {}
		self.side = 1
		for kind, label, description in KINDS:
			self.buttons[kind] = self.button_for_icon(kind, state(context, kind)[1])

	def button_for_icon(self, kind, icon):
		key = kind, icon
		if key not in self.variants:
			# Blender caches the initial icon, so each icon keeps its own button.
			button = self.gizmos.new('GIZMO_GT_button_2d')
			button.icon = icon
			button.draw_options = set()
			button.use_draw_scale = True
			button.use_draw_offset_scale = False
			button.use_event_handle_all = False
			button.use_tooltip = True
			button.show_drag = False
			button.line_width = 1.0
			if kind == 'VISIBILITY':
				properties = button.target_set_operator(UTG_OT_toggle_visibility.bl_idname)
				properties.keep_button = True
			elif kind == 'SEARCH':
				button.target_set_operator(UTG_OT_search.bl_idname)
			elif kind == 'QUICK_FAVORITES':
				self.quick_favorites_properties = button.target_set_operator(UTG_OT_quick_favorites.bl_idname)
			else:
				properties = button.target_set_operator(UTG_OT_cycle_setting.bl_idname)
				properties.setting = kind
			self.variants[key] = button
		return self.variants[key]

	def draw_prepare(self, context):
		p = settings.preferences(context)
		active = interaction.current(context)
		center = gizmos.draw_center(context)
		if center is None or context.region_data is None:
			for button in self.buttons.values():
				button.hide = True
			return
		clip = context.region_data.window_matrix @ context.region_data.view_matrix @ center.to_4d()
		visible = visible_kinds(context, p)
		handles_visible = settings.handles_visible(context)
		pixel = ctx.world_per_pixel(context, center)
		if clip.w <= 1e-8 or not visible or pixel is None:
			for button in self.buttons.values():
				button.hide = True
			return
		point = Vector(((clip.x / clip.w + 1) * context.region.width / 2,
						(clip.y / clip.w + 1) * context.region.height / 2))
		ui_scale = context.preferences.system.ui_scale
		radius = (ICON_SIZE / 2 + 4) * ui_scale
		spacing = (ICON_SIZE + p.button_gap) * ui_scale
		margin = radius + 6
		if 'QUICK_FAVORITES' in visible:
			margin = max(margin, favorites.pie_inner_radius(context) + 11 * ui_scale)
		left, right = margin, context.region.width - margin
		for region in context.area.regions:
			if region.type == 'UI' and not context.space_data.show_region_ui:
				continue
			if region.type == 'TOOLS' and not context.space_data.show_region_toolbar:
				continue
			if region.type in {'UI', 'TOOLS'} and region.width > 1:
				if region.x > context.region.x:
					right = min(right, region.x - context.region.x - margin)
				else:
					left = max(left, region.x + region.width - context.region.x + margin)
		size = context.preferences.view.gizmo_size * p.size
		distance = size * p.toggle_distance
		width = spacing * (len(visible) - 1)
		if self.side > 0 and point.x + distance + width > right:
			self.side = -1
		elif self.side < 0 and point.x + distance + width < right - radius * 2:
			self.side = 1
		x = point.x + self.side * distance
		if self.side < 0:
			x -= width
		x = min(max(x, left), max(left, right - width))
		y = min(max(point.y + size * p.toggle_vertical_offset, margin), context.region.height - margin)
		basis = ctx.view_basis(context)
		theme = context.preferences.themes[0].user_interface
		for kind, button in self.buttons.items():
			button.hide = kind not in visible
			if button.hide:
				continue
			value, icon, enabled = state(context, kind)
			if button.icon != icon:
				button.hide = True
				button = self.button_for_icon(kind, icon)
				self.buttons[kind] = button
			button.hide = False
			button.color = (0.08, 0.08, 0.08) if kind == 'VISIBILITY' and not handles_visible else (tuple(theme.wcol_radio.inner_sel[:3]) if enabled else (0.18, 0.18, 0.18))
			button.color_highlight = p.color_hover
			button.alpha = 0.22 if active and p.fade_inactive else 1.0
			button.alpha_highlight = 1.0
			button.hide_select = active is not None
			button.scale_basis = pixel * ICON_SIZE / 2
			position = center + basis.col[0] * ((x + visible.index(kind) * spacing - point.x) * pixel)
			position += basis.col[1] * ((y - point.y) * pixel)
			button.matrix_basis = Matrix.Translation(position)
			if kind == 'QUICK_FAVORITES':
				self.quick_favorites_properties.anchor_x = x + visible.index(kind) * spacing + 2 * ui_scale
				self.quick_favorites_properties.anchor_y = y + 2 * ui_scale

def shutdown():
	for search in list(_SEARCHES):
		search.finish()

CLASSES = (UTG_OT_toggle_visibility, UTG_OT_cycle_setting, UTG_OT_move_button, UTG_OT_search, UTG_OT_quick_favorites, UTG_GGT_controls)
