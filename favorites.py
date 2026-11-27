# SPDX-License-Identifier: GPL-3.0-or-later
"""A searchable radial view of Blender's live Quick Favorites."""
import ast
import json
import math
from types import SimpleNamespace
from pathlib import Path
import bpy
import blf
import gpu
from bpy.props import StringProperty, IntProperty, FloatProperty
from gpu_extras.batch import batch_for_shader
from mathutils import Vector
from . import native_favorites, settings

_ACTIVE = []
_PENDING = []
_ICONS = {}

def pie_inner_radius(context):
	return max(1, context.preferences.view.pie_menu_threshold) * 2 * context.preferences.system.ui_scale

class DeferredCall:
	def __init__(self, context, function, args):
		self.window, self.area, self.region = context.window, context.area, context.region
		self.function, self.args = function, args

	def __call__(self):
		if self in _PENDING:
			_PENDING.remove(self)
		try:
			if not any(area == self.area for area in self.window.screen.areas) or not any(region == self.region for region in self.area.regions):
				return None
			with bpy.context.temp_override(window=self.window, area=self.area, region=self.region):
				try:
					self.function(bpy.context, *self.args)
				except (AttributeError, RuntimeError, TypeError, ValueError) as error:
					self.error = str(error)
					bpy.context.window_manager.popup_menu(self.draw_error, title='Quick Favorites', icon='ERROR')
		except ReferenceError:
			pass
		return None

	def draw_error(self, menu, context):
		menu.layout.label(text=self.error)

def defer(context, function, *args):
	callback = DeferredCall(context, function, args)
	_PENDING.append(callback)
	bpy.app.timers.register(callback, first_interval=0)

def invoke_menu(context, mouse):
	args = {'anchor_x': mouse[0], 'anchor_y': mouse[1]} if mouse else {}
	bpy.ops.view3d.universal_gizmo_radial_favorites('INVOKE_DEFAULT', **args)

def open_menu(context, mouse=None):
	defer(context, invoke_menu, mouse)

def activate_entry(context, entry):
	entry.activate(context)

class FavoriteContext:
	def __init__(self, entry, origin):
		self.entry, self.origin = entry, origin

	def draw(self, menu, context):
		row = menu.layout.row()
		row.enabled = bool(self.entry.data.get('key'))
		properties = row.operator('view3d.universal_gizmo_remove_favorite', text='Remove From Quick Favorites', icon='X')
		properties.key = self.entry.data.get('key', '')
		properties.anchor_x, properties.anchor_y = self.origin

def open_favorite_context(context, entry, origin):
	menu = FavoriteContext(entry, origin)
	context.window_manager.popup_menu(menu.draw, title=entry.label)

def operator_name(identifier):
	module, separator, name = identifier.partition('_OT_')
	if not separator:
		raise ValueError('Invalid favorite operator')
	return module.lower() + '.' + name

def operator_for(name):
	module, identifier = name.split('.', 1)
	return getattr(getattr(bpy.ops, module), identifier)

def set_rna_values(owner, values):
	for name, value in values.items():
		if isinstance(value, dict):
			if name not in owner:
				owner[name] = {}
			set_rna_values(owner[name], value)
		else:
			owner[name] = value

# Reads Blender settings and converts them into the forms Python expects.
def rna_values(owner, raw):
	values = {}
	for name, stored in raw.items():
		prop = owner.bl_rna.properties.get(name)
		if prop is None:
			continue
		value = getattr(owner, name)
		if prop.type == 'POINTER' and isinstance(stored, dict):
			value = rna_values(value, stored)
		elif prop.type == 'COLLECTION' and isinstance(stored, list):
			value = [rna_values(item, data) for item, data in zip(value, stored)]
		elif getattr(prop, 'is_array', False):
			value = tuple(value)
		elif prop.type == 'ENUM' and prop.is_enum_flag:
			value = set(value)
		elif prop.type == 'ENUM' and not value:
			raise ValueError('Favorite enum is unavailable in the current context')
		values[name] = value
	return values

def property_target(context, path, field, index):
	owner = context.path_resolve(path)
	prop = owner.bl_rna.properties.get(field)
	if prop is None:
		key = ast.literal_eval(field[1:-1]) if field.startswith('[') else field
		value = owner[key]
		prop = SimpleNamespace(name=key,
			is_readonly=owner.id_data is not None and not owner.id_data.is_editable,
			is_array=not isinstance(value, (str, bytes, dict)) and hasattr(value, '__len__'), custom_key=key)
	else:
		value = getattr(owner, field)
	if getattr(prop, 'is_array', False) and index >= 0:
		value = value[index]
	return owner, prop, value

class Favorite:
	def __init__(self, context, data, keymap):
		self.data = data
		self.label = data['label']
		self.native_only = 'error' in data or 'relative_asset_identifier' in data.get('properties', {})
		self.properties = {}
		self.icon = None
		if data['kind'] == 2:
			self.name = operator_name(data['operator'])
			self.operator = operator_for(self.name)
			self.icon = tool_icon(context, self.name, data.get('properties', {}))
			rna = self.operator.get_rna_type()
			self.label = self.label or rna.name
			contexts = bpy.types.UILayout.bl_rna.properties['operator_context'].enum_items
			self.call_context = next(item.identifier for item in contexts if item.value == data['call_context'])
			if not self.native_only and not data['field']:
				item = keymap.keymap_items.new(self.name, 'NONE', 'PRESS')
				try:
					set_rna_values(item.properties, data['properties'])
					self.properties = rna_values(item.properties, data['properties'])
				except (AttributeError, RuntimeError, TypeError, ValueError, KeyError):
					self.native_only = True
				finally:
					keymap.keymap_items.remove(item)
		elif data['kind'] == 3:
			menu = bpy.types.Menu.bl_rna_get_subclass_py(data['menu'])
			self.label = self.label or (menu.bl_label if menu else data['menu'].partition('_MT_')[2].replace('_', ' ').title())
		else:
			owner, prop, value = property_target(context, data['path'], data['field'], data['index'])
			self.label = self.label or prop.name
		self.label = bpy.app.translations.pgettext_iface(self.label)

	def draw_enum(self, menu, context):
		menu.layout.operator_context = self.call_context
		menu.layout.operator_menu_enum(self.name, self.data['field'])

	def activate(self, context):
		if self.native_only:
			bpy.ops.wm.call_menu('INVOKE_DEFAULT', name='SCREEN_MT_user_menu')
		elif self.data['kind'] == 2:
			if self.data['field']:
				context.window_manager.popup_menu(self.draw_enum, title=self.label)
			else:
				if not self.operator.poll():
					raise RuntimeError(self.label + ' is unavailable in the current context')
				self.operator(self.call_context, True, **self.properties)
		elif self.data['kind'] == 3:
			bpy.ops.wm.call_menu('INVOKE_DEFAULT', name=self.data['menu'])
		else:
			bpy.ops.view3d.universal_gizmo_favorite_property('INVOKE_DEFAULT', True,
				path=self.data['path'], field=self.data['field'], index=self.data['index'], entry_label=self.label)

def entry_available(context, data):
	try:
		if data['kind'] == 2:
			return operator_for(operator_name(data['operator'])).poll()
		if data['kind'] == 3:
			menu = bpy.types.Menu.bl_rna_get_subclass_py(data['menu'])
			return menu is not None and (not hasattr(menu, 'poll') or menu.poll(context))
		if data['kind'] == 4:
			owner, prop, value = property_target(context, data['path'], data['field'], data['index'])
			return not prop.is_readonly
	except (AttributeError, RuntimeError, TypeError, ValueError, KeyError):
		pass
	return False

def available(context):
	try:
		return native_favorites.has_entries(context, entry_available)
	except (AttributeError, RuntimeError, TypeError, ValueError, KeyError, OSError):
		return True

def operator_tooltip(context, name, properties, call_context):
	rna = operator_for(name).get_rna_type()
	description, shortcut = rna.description, ''
	keymaps = context.window_manager.keyconfigs.addon.keymaps
	keymap = keymaps.new(name='Universal Gizmo Tooltip', space_type='EMPTY')
	try:
		item = keymap.keymap_items.new(name, 'NONE', 'PRESS')
		set_rna_values(item.properties, properties)
		cls = bpy.types.Operator.bl_rna_get_subclass_py(rna.identifier)
		if cls and callable(getattr(cls, 'description', None)):
			try:
				description = cls.description(context, item.properties) or description
			except Exception:
				pass
		keymap_, binding = context.window_manager.keyconfigs.find_item_from_operator(
			name, context=call_context, properties=item.properties, include={'KEYBOARD'})
		if binding:
			shortcut = binding.to_string()
	except (AttributeError, RuntimeError, TypeError, ValueError, KeyError):
		pass
	finally:
		keymaps.remove(keymap)
	if description == bpy.ops.wm.tool_set_by_id.get_rna_type().description:
		description = ''
	return bpy.app.translations.pgettext_tip(description), shortcut

def tooltip_text(context, entry):
	data = entry.data
	description, shortcut = '', ''
	if data['kind'] == 2:
		description, shortcut = operator_tooltip(context, entry.name, data.get('properties', {}), entry.call_context)
	elif data['kind'] == 3:
		cls = bpy.types.Menu.bl_rna_get_subclass_py(data['menu'])
		description = bpy.app.translations.pgettext_tip(getattr(cls, 'bl_description', '')) if cls else ''
		ignored, shortcut = operator_tooltip(context, 'wm.call_menu', {'name': data['menu']}, 'INVOKE_DEFAULT')
	else:
		try:
			owner = context.path_resolve(data['path'])
			prop = owner.bl_rna.properties.get(data['field'])
			description = bpy.app.translations.pgettext_tip(prop.description) if prop else ''
		except (AttributeError, ValueError):
			pass
	return [text for text in (description, 'Shortcut: ' + shortcut if shortcut else '') if text]

def load(context):
	entries = []
	keymap = context.window_manager.keyconfigs.addon.keymaps.new(name='Universal Gizmo Favorites Bridge', space_type='EMPTY')
	try:
		for data in native_favorites.entries(context):
			if not entry_available(context, data):
				continue
			try:
				entries.append(Favorite(context, data, keymap))
			except (AttributeError, RuntimeError, TypeError, ValueError, KeyError, StopIteration):
				continue
	finally:
		context.window_manager.keyconfigs.addon.keymaps.remove(keymap)
	return entries

class UTG_OT_remove_favorite(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_remove_favorite'
	bl_label = 'Remove From Quick Favorites'
	bl_description = 'Remove this entry from Blender Quick Favorites'
	bl_options = {'INTERNAL'}
	key: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	anchor_x: FloatProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
	anchor_y: FloatProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})

	def execute(self, context):
		try:
			native_favorites.remove(context, self.key)
		except (RuntimeError, ValueError) as error:
			self.report({'WARNING'}, str(error))
			return {'CANCELLED'}
		settings.redraw()
		mouse = (self.anchor_x, self.anchor_y) if self.anchor_x >= 0 and self.anchor_y >= 0 else None
		open_menu(context, mouse)
		return {'FINISHED'}

class UTG_OT_favorite_property(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_favorite_property'
	bl_label = 'Quick Favorite'
	bl_options = {'UNDO', 'INTERNAL'}
	path: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	field: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})
	index: IntProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
	entry_label: StringProperty(options={'HIDDEN', 'SKIP_SAVE'})

	def invoke(self, context, event):
		owner, prop, value = property_target(context, self.path, self.field, self.index)
		if isinstance(value, bool):
			return self.execute(context)
		return context.window_manager.invoke_popup(self, width=280)

	def draw(self, context):
		owner, prop, value = property_target(context, self.path, self.field, self.index)
		self.layout.label(text=self.entry_label)
		field = '[' + json.dumps(prop.custom_key) + ']' if hasattr(prop, 'custom_key') else self.field
		self.layout.prop(owner, field, index=self.index, text='')

	def execute(self, context):
		owner, prop, value = property_target(context, self.path, self.field, self.index)
		if isinstance(value, bool):
			if hasattr(prop, 'custom_key'):
				if prop.is_array:
					owner[prop.custom_key][self.index] = not value
				else:
					owner[prop.custom_key] = not value
			elif getattr(prop, 'is_array', False):
				getattr(owner, self.field)[self.index] = not value
			else:
				setattr(owner, self.field, not value)
			if self.path.startswith('preferences.'):
				context.preferences.is_dirty = True
		return {'FINISHED'}

def wrap_label(text, width):
	lines = []
	for paragraph in text.split('\n'):
		remaining = paragraph
		if not remaining:
			lines.append('')
		while remaining:
			if blf.dimensions(0, remaining)[0] <= width:
				lines.append(remaining)
				break
			low, high = 1, len(remaining)
			while low < high:
				mid = (low + high + 1) // 2
				if blf.dimensions(0, remaining[:mid])[0] <= width:
					low = mid
				else:
					high = mid - 1
			space = remaining.rfind(' ', 0, low + 1)
			cut = space if space > 0 else low
			lines.append(remaining[:cut].rstrip())
			remaining = remaining[cut:].lstrip()
	return lines or ['']

def label_layout(entry, width, font_size, scale):
	icon_size = 18 * scale if entry.icon else 0
	padding = 24 * scale
	lines = wrap_label(entry.label, max(font_size, width - padding - icon_size))
	text_width = max(blf.dimensions(0, line)[0] for line in lines)
	return SimpleNamespace(lines=lines, width=max(min(70 * scale, width), text_width + padding + icon_size),
		height=max(26 * scale, len(lines) * font_size * 1.25 + 12 * scale), icon_size=icon_size)

def text_at(text, x, y, color):
	width, height = blf.dimensions(0, text)
	blf.color(0, *color)
	blf.position(0, x - width / 2, y - height / 2, 0)
	blf.draw(0, text)

def sector(center, inner, outer, start, end):
	steps = max(2, math.ceil((end - start) * max(64, outer) / 10))
	vertices = []
	for i in range(steps):
		a = start + (end - start) * i / steps
		b = start + (end - start) * (i + 1) / steps
		u = Vector((math.cos(a), math.sin(a)))
		v = Vector((math.cos(b), math.sin(b)))
		points = [center + u * inner, center + u * outer, center + v * outer,
				center + u * inner, center + v * outer, center + v * inner]
		vertices.extend((p.x, p.y, 0) for p in points)
	return vertices

def tool_icon(context, operator, properties):
	handle = 'ops.' + operator
	if operator == 'wm.tool_set_by_id':
		from bl_ui.space_toolsystem_toolbar import VIEW3D_PT_tools_active
		tools = VIEW3D_PT_tools_active._tools_flatten_with_dynamic(
			VIEW3D_PT_tools_active.tools_from_context(context), context=context)
		handle = next((tool.icon for tool in tools if tool and tool.idname == properties.get('name')), None)
	if not handle:
		return None
	if handle in _ICONS:
		return _ICONS[handle]
	directory = Path(bpy.utils.system_resource('DATAFILES', path='icons'))
	path = directory / (handle + '.dat')
	if not path.is_file() and operator.startswith('mesh.primitive_'):
		path = directory / (handle + '_gizmo.dat')
	if handle not in _ICONS:
		_ICONS[handle] = None
		try:
			data = path.read_bytes()
			count, remainder = divmod(len(data) - 8, 6)
			if data[:4] != b'VCO\0' or remainder or count <= 0 or count % 3 or not all(data[4:6]):
				return None
			coords, colors = data[8:8 + count * 2], data[8 + count * 2:]
			_ICONS[handle] = ([(coords[i] / data[4], coords[i + 1] / data[5], 0) for i in range(0, len(coords), 2)],
				[tuple(c / 255 for c in colors[i:i + 4]) for i in range(0, len(colors), 4)])
		except OSError:
			pass
	return _ICONS[handle]

def rounded_rectangle(rect, radius):
	left, bottom, right, top = rect
	radius = min(radius, (right - left) / 2, (top - bottom) / 2)
	points = []
	for x, y, start in ((right - radius, top - radius, 0), (left + radius, top - radius, math.pi / 2),
						(left + radius, bottom + radius, math.pi), (right - radius, bottom + radius, math.pi * 1.5)):
		for i in range(7):
			angle = start + math.pi / 2 * i / 6
			points.append((x + math.cos(angle) * radius, y + math.sin(angle) * radius, 0))
	center = ((left + right) / 2, (bottom + top) / 2, 0)
	return [point for i in range(len(points)) for point in (center, points[i], points[(i + 1) % len(points)])]

def button_geometry(rect, radius, theme, selected=False):
	outline = tuple(theme.outline_sel if selected else theme.outline)
	inner = tuple(theme.inner_sel if selected else theme.inner)
	vertices = rounded_rectangle(rect, radius)
	colors = [outline] * len(vertices)
	border = 1
	inset = (rect[0] + border, rect[1] + border, rect[2] - border, rect[3] - border)
	fill = rounded_rectangle(inset, max(0, radius - border))
	vertices.extend(fill)
	if theme.show_shaded:
		for x, y, z in fill:
			shade = (theme.shadedown + (theme.shadetop - theme.shadedown) * (y - rect[1]) / (rect[3] - rect[1])) / 255
			colors.append(tuple(max(0, min(1, c + shade)) for c in inner[:3]) + (inner[3],))
	else:
		colors.extend([inner] * len(fill))
	return vertices, colors

def viewport_bounds(context):
	left, right = 0, context.region.width
	for region in context.area.regions:
		if region.type == 'UI' and not context.space_data.show_region_ui:
			continue
		if region.type == 'TOOLS' and not context.space_data.show_region_toolbar:
			continue
		if region.type in {'UI', 'TOOLS'} and region.width > 1:
			if region.x > context.region.x:
				right = min(right, region.x - context.region.x)
			else:
				left = max(left, region.x + region.width - context.region.x)
	return left, right

class UTG_OT_radial_favorites(bpy.types.Operator):
	bl_idname = 'view3d.universal_gizmo_radial_favorites'
	bl_label = 'Quick Favorites'
	bl_description = 'Open Quick Favorites as a searchable radial menu'
	bl_options = {'INTERNAL', 'BLOCKING'}
	anchor_x: FloatProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
	anchor_y: FloatProperty(default=-1, options={'HIDDEN', 'SKIP_SAVE'})
	handler = None
	closed = False

	@classmethod
	def poll(cls, context):
		return context.area is not None and context.area.type == 'VIEW_3D' and context.region.type == 'WINDOW'

	def invoke(self, context, event):
		for menu in list(_ACTIVE):
			menu.finish()
		try:
			self.entries = load(context)
		except (AttributeError, RuntimeError, TypeError, ValueError, KeyError, OSError) as error:
			self.report({'WARNING'}, 'Radial Favorites unavailable: ' + str(error))
			bpy.ops.wm.call_menu('INVOKE_DEFAULT', name='SCREEN_MT_user_menu')
			return {'FINISHED'}
		self.area, self.region, self.window = context.area, context.region, context.window
		self.origin = Vector((self.anchor_x, self.anchor_y) if self.anchor_x >= 0 and self.anchor_y >= 0
							else (event.mouse_region_x, event.mouse_region_y))
		self.mouse = self.origin.copy()
		self.query = ''
		self.selected = -1
		self.pressed = False
		self.context_entry = None
		self.closed = False
		self.shader = gpu.shader.from_builtin('UNIFORM_COLOR')
		self.color_shader = gpu.shader.from_builtin('SMOOTH_COLOR')
		self.rebuild(context)
		self.handler = bpy.types.SpaceView3D.draw_handler_add(self.draw_overlay, (), 'WINDOW', 'POST_PIXEL')
		_ACTIVE.append(self)
		context.window_manager.modal_handler_add(self)
		self.area.tag_redraw()
		return {'RUNNING_MODAL'}

	def rebuild(self, context):
		self.filtered = [entry for entry in self.entries if self.query.casefold() in entry.label.casefold()]
		self.dimensions = self.region.width, self.region.height
		self.bounds = viewport_bounds(context)
		self.ui_scale = context.preferences.system.ui_scale
		self.font_size = max(11, context.preferences.ui_styles[0].widget.points) * self.ui_scale
		self.gap = 8 * self.ui_scale
		self.inner = pie_inner_radius(context)
		blf.size(0, self.font_size)
		width = self.bounds[1] - self.bounds[0]
		limit = max(0, min(self.region.height / 2 - 60 * self.ui_scale, width * 0.23))
		requested_width = max((blf.dimensions(0, entry.label)[0] + (42 if entry.icon else 24) * self.ui_scale
			for entry in self.filtered), default=70 * self.ui_scale)
		limit = min(limit, max(26 * self.ui_scale, width / 2 - requested_width - 16 * self.ui_scale))
		button_width = max(70 * self.ui_scale, width / 2 - limit - 16 * self.ui_scale)
		self.formats = [label_layout(entry, button_width, self.font_size, self.ui_scale) for entry in self.filtered]
		self.height = max((format.height for format in self.formats), default=26 * self.ui_scale)
		side_count = max(0, int(2 * limit / (self.height + self.gap)) - 1)
		self.page_size = min(24, 2 * side_count + 2)
		self.radius_limit = limit
		if not side_count or button_width < 100 * self.ui_scale:
			button_width = max(70 * self.ui_scale, width - 20 * self.ui_scale)
			self.formats = [label_layout(entry, button_width, self.font_size, self.ui_scale) for entry in self.filtered]
			self.height = max((format.height for format in self.formats), default=26 * self.ui_scale)
			self.page_size = 2 if 2 * self.height + self.gap + 80 * self.ui_scale <= self.region.height else 1
			self.radius_limit = max(0, (self.region.height - self.height - 60 * self.ui_scale) / 2)
		count = min(len(self.filtered), self.page_size)
		sides = max(0, math.ceil((count - 2) / 2))
		radius = min(self.radius_limit, max(context.preferences.view.pie_menu_radius * self.ui_scale,
			(sides + 1) * (self.height + self.gap) / 2))
		max_width = max((format.width for format in self.formats), default=0)
		extent_x = radius + max_width if count > 2 else max_width / 2
		extent_y = radius + self.height / 2
		margin = 10 * self.ui_scale
		self.stack_direction = 0
		if (self.origin.x - extent_x < self.bounds[0] + margin or self.origin.x + extent_x > self.bounds[1] - margin
				or self.origin.y - extent_y < margin + self.height or self.origin.y + extent_y > self.region.height - margin):
			self.formats = [label_layout(entry, max(70 * self.ui_scale, width - 2 * margin), self.font_size, self.ui_scale)
				for entry in self.filtered]
			self.height = max((format.height for format in self.formats), default=26 * self.ui_scale)
			max_width = max((format.width for format in self.formats), default=0)
			ring_radius = self.inner + 7 * self.ui_scale
			above = self.region.height - self.origin.y - ring_radius - self.gap - margin - self.height
			below = self.origin.y - ring_radius - self.gap - margin - self.height
			self.stack_direction = 1 if above >= below else -1
			capacity = max(1, int((max(above, below) + self.gap) / (self.height + self.gap)))
			self.page_size = min(24, capacity)
			self.stack_x = min(max(self.origin.x, self.bounds[0] + max_width / 2 + margin),
				self.bounds[1] - max_width / 2 - margin)
		self.page = 0
		self.selected = -1
		self.layout_page(context)
		self.hit(self.mouse)

	def layout_page(self, context):
		blf.size(0, self.font_size)
		self.pages = max(1, math.ceil(len(self.filtered) / self.page_size))
		self.page %= self.pages
		self.start = self.page * self.page_size
		entries = self.filtered[self.start:self.start + self.page_size]
		count = len(entries)
		theme = context.preferences.themes[0].user_interface.wcol_pie_menu
		self.roundness = self.height * 0.5 * theme.roundness
		right_count = max(0, math.ceil((count - 2) / 2))
		left_count = max(0, count - 2 - right_count)
		radius = max(context.preferences.view.pie_menu_radius * self.ui_scale,
			(max(left_count, right_count) + 1) * (self.height + self.gap) / 2)
		radius = min(radius, self.radius_limit)
		self.outer = radius
		buttons = []
		for i, entry in enumerate(entries):
			format = self.formats[self.start + i]
			icon_size, width = format.icon_size, format.width
			if self.stack_direction:
				x = self.stack_x - self.origin.x - width / 2
				y = self.stack_direction * (self.inner + 7 * self.ui_scale + self.gap + self.height / 2 + i * (self.height + self.gap))
			elif i == 0 or (count > 1 and i == right_count + 1):
				x = -width / 2
				y = radius if i == 0 else -radius
			else:
				right = i <= right_count
				side_count = right_count if right else left_count
				index = i - 1 if right else i - right_count - 2
				spacing = max(self.height + self.gap, min(self.height * 2, 2 * radius / (side_count + 1)))
				y = ((side_count - 1) / 2 - index) * spacing
				if not right:
					y = -y
				x = math.sqrt(max((radius * 0.4) ** 2, radius ** 2 - y ** 2))
				if not right:
					x = -x - width
			buttons.append(SimpleNamespace(index=self.start + i, entry=entry,
				rect=(x, y - self.height / 2, x + width, y + self.height / 2), icon_size=icon_size, lines=format.lines))
		ring_radius = self.inner + 7 * self.ui_scale
		min_x = min(-ring_radius, min((button.rect[0] for button in buttons), default=0))
		max_x = max(ring_radius, max((button.rect[2] for button in buttons), default=0))
		min_y = min(-ring_radius, min((button.rect[1] for button in buttons), default=0))
		max_y = max(ring_radius, max((button.rect[3] for button in buttons), default=0))
		self.center = self.origin.copy()
		margin = settings.preferences(context).pie_cancel_margin * self.ui_scale
		self.menu_bounds = (self.center.x + min_x - margin, self.center.y + min_y - margin,
			self.center.x + max_x + margin, self.center.y + max_y + margin)
		self.buttons = buttons
		vertices, colors = [], []
		for button in buttons:
			rect = button.rect
			button.rect = (rect[0] + self.center.x, rect[1] + self.center.y, rect[2] + self.center.x, rect[3] + self.center.y)
			rect = button.rect
			button.point = Vector(((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2))
			button.direction = (button.point - self.center).normalized()
			verts, cols = button_geometry(rect, self.roundness, theme)
			vertices.extend(verts)
			colors.extend(cols)
			button.label = button.entry.label
			button.icon_batch = None
			if button.entry.icon:
				coords, rgba = button.entry.icon
				x, y = rect[0] + 8 * self.ui_scale, button.point.y - button.icon_size / 2
				button.icon_batch = batch_for_shader(self.color_shader, 'TRIS', {
					'pos': [(x + u * button.icon_size, y + v * button.icon_size, 0) for u, v, z in coords],
					'color': rgba})
		self.base = batch_for_shader(self.color_shader, 'TRIS', {'pos': vertices, 'color': colors}) if vertices else None
		self.highlight_index, self.highlight_batch = -1, None
		self.tooltip_index, self.tooltip = -1, None
		outer = self.inner + 7 * self.ui_scale
		self.ring = batch_for_shader(self.shader, 'TRIS', {'pos': sector(self.center, self.inner, outer, 0, math.tau)})
		outline = sector(self.center, max(0, self.inner - self.ui_scale), self.inner, 0, math.tau)
		outline.extend(sector(self.center, outer, outer + self.ui_scale, 0, math.tau))
		self.ring_outline = batch_for_shader(self.shader, 'TRIS', {'pos': outline})

	def select(self, context, index):
		index %= len(self.filtered)
		page = index // self.page_size
		if page != self.page:
			self.page = page
			self.layout_page(context)
		self.selected = index

	def outside(self, mouse):
		left, bottom, right, top = self.menu_bounds
		return not (left <= mouse[0] <= right and bottom <= mouse[1] <= top)

	def hit(self, mouse):
		self.mouse = Vector(mouse)
		delta = self.mouse - self.center
		self.selected = -1
		if not self.buttons or self.outside(mouse) or delta.length < self.inner or not (self.bounds[0] <= mouse[0] < self.bounds[1] and 0 <= mouse[1] < self.region.height):
			return
		for button in self.buttons:
			left, bottom, right, top = button.rect
			if left <= mouse[0] <= right and bottom <= mouse[1] <= top:
				self.selected = button.index
				return
		best = -math.inf
		for button in self.buttons:
			score = button.direction.dot(delta)
			if score > best:
				best, self.selected = score, button.index

	def draw_overlay(self):
		context = bpy.context
		if self.closed or context.area != self.area or context.region != self.region:
			return
		blend, depth = gpu.state.blend_get(), gpu.state.depth_test_get()
		try:
			gpu.state.blend_set('ALPHA')
			gpu.state.depth_test_set('NONE')
			theme = context.preferences.themes[0].user_interface.wcol_pie_menu
			if self.base:
				self.color_shader.bind()
				self.base.draw(self.color_shader)
			button = next((button for button in self.buttons if button.index == self.selected), None)
			if button:
				if self.highlight_index != self.selected:
					verts, colors = button_geometry(button.rect, self.roundness, theme, True)
					self.highlight_batch = batch_for_shader(self.color_shader, 'TRIS', {'pos': verts, 'color': colors})
					self.highlight_index = self.selected
				self.color_shader.bind()
				self.highlight_batch.draw(self.color_shader)
			blf.size(0, self.font_size)
			for button in self.buttons:
				color = tuple(theme.text_sel if button.index == self.selected else theme.text) + (1,)
				if button.icon_batch:
					self.color_shader.bind()
					button.icon_batch.draw(self.color_shader)
				x = button.rect[0] + (button.rect[2] - button.rect[0] + button.icon_size) / 2
				for index, line in enumerate(button.lines):
					y = button.point.y + ((len(button.lines) - 1) / 2 - index) * self.font_size * 1.25
					text_at(line, x, y, color)
			self.shader.bind()
			self.shader.uniform_float('color', tuple(theme.inner))
			self.ring.draw(self.shader)
			delta = self.mouse - self.center
			if self.selected >= 0 and delta.length >= self.inner:
				angle = math.atan2(delta.y, delta.x)
				sweep = min(math.pi / 2, math.tau / len(self.buttons))
				batch = batch_for_shader(self.shader, 'TRIS', {'pos': sector(self.center, self.inner,
					self.inner + 7 * self.ui_scale, angle - sweep / 2, angle + sweep / 2)})
				self.shader.uniform_float('color', tuple(theme.inner_sel))
				batch.draw(self.shader)
			self.shader.uniform_float('color', tuple(theme.outline))
			self.ring_outline.draw(self.shader)
			self.draw_tooltip(context)
		finally:
			gpu.state.blend_set(blend)
			gpu.state.depth_test_set(depth)

	def draw_tooltip(self, context):
		button = next((button for button in self.buttons if button.index == self.selected
			and button.rect[0] <= self.mouse.x <= button.rect[2] and button.rect[1] <= self.mouse.y <= button.rect[3]), None)
		if button is None:
			self.tooltip_index, self.tooltip = -1, None
			return
		font_size = max(11, context.preferences.ui_styles[0].tooltip.points) * self.ui_scale
		blf.size(0, font_size)
		if self.tooltip_index != button.index:
			self.tooltip_index, self.tooltip = button.index, None
			if not hasattr(button.entry, 'tooltip'):
				button.entry.tooltip = tooltip_text(context, button.entry)
			if button.entry.tooltip:
				padding = 10 * self.ui_scale
				width = max(font_size, min(480 * self.ui_scale, self.bounds[1] - self.bounds[0] - 4 * padding))
				lines = [line for text in button.entry.tooltip for line in wrap_label(text, width)]
				width = max(blf.dimensions(0, line)[0] for line in lines) + 2 * padding
				height = len(lines) * font_size * 1.3 + 2 * padding
				x = min(max(button.rect[0], self.bounds[0] + padding), self.bounds[1] - width - padding)
				y = button.rect[1] - height - 6 * self.ui_scale
				if y < padding:
					y = button.rect[3] + 6 * self.ui_scale
				y = min(max(y, padding), self.region.height - height - padding)
				rect = x, y, x + width, y + height
				theme = context.preferences.themes[0].user_interface.wcol_tooltip
				vertices, colors = button_geometry(rect, 4 * self.ui_scale, theme)
				self.tooltip = SimpleNamespace(rect=rect, lines=lines, x=x + padding, y=y + height - padding - font_size,
					background=batch_for_shader(self.color_shader, 'TRIS', {'pos': vertices, 'color': colors}))
		if self.tooltip:
			self.color_shader.bind()
			self.tooltip.background.draw(self.color_shader)
			blf.color(0, *context.preferences.themes[0].user_interface.wcol_tooltip.text, 1)
			for i, line in enumerate(self.tooltip.lines):
				blf.position(0, self.tooltip.x, self.tooltip.y - i * font_size * 1.3, 0)
				blf.draw(0, line)

	def activate(self, context):
		if self.selected < 0:
			return {'RUNNING_MODAL'}
		entry = self.filtered[self.selected]
		self.finish()
		defer(context, activate_entry, entry)
		return {'FINISHED'}

	def modal(self, context, event):
		if self.closed or self.area.type != 'VIEW_3D' or event.type in {'ESC', 'WINDOW_DEACTIVATE'}:
			self.finish()
			return {'CANCELLED'}
		if self.dimensions != (self.region.width, self.region.height) or self.bounds != viewport_bounds(context):
			self.rebuild(context)
		if event.type in {'LEFTMOUSE', 'RIGHTMOUSE'} and self.outside((event.mouse_region_x, event.mouse_region_y)):
			self.finish()
			return {'CANCELLED'}
		if event.type == 'MOUSEMOVE':
			mouse = Vector((event.mouse_region_x, event.mouse_region_y))
			if (mouse - self.mouse).length_squared > 1:
				self.hit(mouse)
		elif event.type == 'RIGHTMOUSE':
			if event.value == 'PRESS':
				mouse = Vector((event.mouse_region_x, event.mouse_region_y))
				self.hit(mouse)
				button = next((button for button in self.buttons if button.rect[0] <= mouse.x <= button.rect[2]
					and button.rect[1] <= mouse.y <= button.rect[3]), None)
				if button is None:
					self.finish()
					return {'CANCELLED'}
				self.context_entry = button.entry
			elif event.value == 'RELEASE' and self.context_entry is not None:
				entry, origin = self.context_entry, tuple(self.origin)
				self.finish()
				defer(context, open_favorite_context, entry, origin)
				return {'FINISHED'}
		elif event.type == 'LEFTMOUSE':
			if event.value in {'PRESS', 'DOUBLE_CLICK'}:
				self.pressed = True
				self.hit((event.mouse_region_x, event.mouse_region_y))
			elif event.value == 'RELEASE' and self.pressed:
				self.pressed = False
				self.hit((event.mouse_region_x, event.mouse_region_y))
				if self.selected < 0:
					self.finish()
					return {'CANCELLED'}
				return self.activate(context)
		elif event.type in {'WHEELUPMOUSE', 'WHEELDOWNMOUSE', 'UP_ARROW', 'DOWN_ARROW', 'LEFT_ARROW', 'RIGHT_ARROW', 'HOME', 'END'} and event.value in {'PRESS', 'NOTHING'}:
			if self.filtered:
				direction = -1 if event.type in {'WHEELUPMOUSE', 'UP_ARROW', 'LEFT_ARROW'} else 1
				if event.type.startswith('WHEEL') and self.pages > 1:
					self.page = (self.page + direction) % self.pages
					self.layout_page(context)
					self.hit(self.mouse)
				else:
					index = (self.selected + direction) % len(self.filtered) if self.selected >= 0 else (0 if direction > 0 else len(self.filtered) - 1)
					if event.type in {'HOME', 'END'}:
						index = 0 if event.type == 'HOME' else len(self.filtered) - 1
					self.select(context, index)
		elif event.type in {'RET', 'NUMPAD_ENTER'} and event.value == 'PRESS':
			if self.selected < 0 and self.filtered:
				self.selected = 0
			return self.activate(context)
		elif event.value == 'PRESS' and not (event.ctrl or event.alt or event.oskey):
			query = self.query
			if event.type == 'BACK_SPACE':
				query = query[:-1]
			elif event.type in {'DEL', 'DELETE'}:
				query = ''
			elif event.unicode and event.unicode.isprintable():
				query += event.unicode
			if query != self.query:
				self.query = query
				self.rebuild(context)
				self.selected = 0 if self.filtered else -1
		self.area.tag_redraw()
		return {'RUNNING_MODAL'}

	def finish(self):
		self.closed = True
		if self.handler is not None:
			bpy.types.SpaceView3D.draw_handler_remove(self.handler, 'WINDOW')
			self.handler = None
		if self in _ACTIVE:
			_ACTIVE.remove(self)
		try:
			self.area.tag_redraw()
		except ReferenceError:
			pass

	def cancel(self, context):
		self.finish()

def shutdown():
	for callback in list(_PENDING):
		if bpy.app.timers.is_registered(callback):
			bpy.app.timers.unregister(callback)
		_PENDING.remove(callback)
	for menu in list(_ACTIVE):
		menu.finish()
	_ICONS.clear()

CLASSES = (UTG_OT_remove_favorite, UTG_OT_favorite_property, UTG_OT_radial_favorites)
