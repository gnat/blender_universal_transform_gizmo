# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable import and export of Blender's native Quick Favorites."""
import base64
import ctypes
import json
import math
import re
import struct
from array import array
from pathlib import Path
import bpy
from bpy.props import StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper
from . import native_favorites as native

FORMAT = 'universal_transform_gizmo.quick_favorites'
KINDS = {1: 'SEPARATOR', 2: 'OPERATOR', 3: 'MENU', 4: 'PROPERTY'}
PROPERTY_TAG = '__utg_property__'
PROPERTY_TYPES = {0: 'STRING', 1: 'INT', 2: 'FLOAT', 5: 'ARRAY', 6: 'GROUP',
				7: 'ID', 8: 'DOUBLE', 9: 'COLLECTION', 10: 'BOOL'}
ARRAY_TYPES = {1: 'i', 2: 'f', 8: 'd', 10: None}
ITEM_TYPES = {1: 'bUserMenuItem', 2: 'bUserMenuItem_Op', 3: 'bUserMenuItem_Menu', 4: 'bUserMenuItem_Prop'}

def bridge():
	if native._BRIDGE is None:
		native._BRIDGE = native.Bridge()
	return native._BRIDGE

def spaces():
	return bpy.types.Area.bl_rna.properties['type'].enum_items

def encode_property(prop):
	b = bridge()
	kind = native.integer(prop.type)
	if kind not in PROPERTY_TYPES:
		raise ValueError(f'Unsupported Quick Favorite property type: {kind}')
	if kind == 6:
		value = {native.text(child.name): encode_property(child)
			for child in native.linked(b.schema.ctype('IDProperty'), prop.data.group.first) if not child.flag & 128}
	elif kind == 9:
		value = [encode_property(child) for child in (b.schema.ctype('IDProperty') * prop.len).from_address(prop.data.pointer)] if prop.len else []
	else:
		value = b.property_value(prop)
		if kind == 7 and value is not None:
			raise ValueError('Quick Favorites cannot safely store references to project data-blocks')
		elif isinstance(value, bytes):
			value = base64.b64encode(value).decode('ascii')
	result = {'type': PROPERTY_TYPES[kind], 'value': value}
	if kind in {0, 5}:
		result['subtype'] = native.integer(prop.subtype)
	return result

def native_menus(context):
	b = bridge()
	menus = []
	space_names = {item.value: item.identifier for item in spaces()}
	for menu in native.linked(b.schema.ctype('bUserMenu'), b.user(context).user_menus.first):
		items = []
		for item in native.linked(b.schema.ctype('bUserMenuItem'), menu.items.first):
			kind = native.integer(item.type)
			if kind not in ITEM_TYPES:
				raise ValueError(f'Unsupported Quick Favorite item type: {kind}')
			data = b.schema.ctype(ITEM_TYPES[kind]).from_address(ctypes.addressof(item))
			entry = {'kind': kind, 'label': native.text(item.ui_name)}
			if kind == 2:
				entry.update(operator=native.text(data.op_idname), field=native.text(data.op_prop_enum),
					call_context=native.integer(data.opcontext), properties=encode_property(
						b.schema.ctype('IDProperty').from_address(data.prop)) if data.prop else None)
			elif kind == 3:
				entry['menu'] = native.text(data.mt_idname)
			elif kind == 4:
				entry.update(path=native.text(data.context_data_path), field=native.text(data.prop_id), index=data.prop_index)
			items.append(entry)
		menus.append({'editor': space_names[native.integer(menu.space_type)], 'context': native.text(menu.context), 'items': items})
	return menus

def plain_property(record):
	kind, value = record['type'], record['value']
	if kind == 'GROUP' and PROPERTY_TAG not in value:
		return {name: plain_property(child) for name, child in value.items()}
	if kind == 'COLLECTION' and all(child['type'] == 'GROUP' for child in value):
		return [plain_property(child) for child in value]
	if kind == 'ARRAY' and value and record['subtype'] in {1, 8, 10}:
		return [bool(item) for item in value] if record['subtype'] == 10 else value
	if kind in {'INT', 'BOOL', 'DOUBLE'} or kind == 'STRING' and record['subtype'] == 0 or kind == 'ID' and value is None:
		return value
	return {PROPERTY_TAG: record}

def export_data(context):
	items = []
	contexts = bpy.types.UILayout.bl_rna.properties['operator_context'].enum_items
	for menu in native_menus(context):
		for saved in menu['items']:
			kind = saved['kind']
			item = {'editor': menu['editor'], 'context': menu['context'], 'kind': KINDS[kind], 'label': saved['label']}
			if kind == 2:
				module, name = saved['operator'].split('_OT_', 1)
				item.update(idname=module.lower() + '.' + name,
					props=plain_property(saved['properties']) if saved['properties'] is not None else None,
					opcontext=next(entry.identifier for entry in contexts if entry.value == saved['call_context']))
				if saved['field']:
					item['enum'] = saved['field']
			elif kind == 3:
				item['idname'] = saved['menu']
			elif kind == 4:
				item.update(path=saved['path'], property=saved['field'], index=saved['index'])
			items.append(item)
	return {'format': FORMAT, 'version': 1, 'items': items}

def property_record(value, depth=0):
	if depth > 32:
		raise ValueError('Excessively nested Quick Favorite properties')
	if isinstance(value, dict):
		if set(value) == {PROPERTY_TAG}:
			decode_property(value[PROPERTY_TAG])
			return value[PROPERTY_TAG]
		return {'type': 'GROUP', 'value': {checked_text(name): property_record(child, depth + 1)
			for name, child in value.items()}}
	if isinstance(value, list):
		if all(isinstance(child, dict) for child in value):
			return {'type': 'COLLECTION', 'value': [property_record(child, depth + 1) for child in value]}
		if all(type(child) is bool for child in value):
			return {'type': 'ARRAY', 'subtype': 10, 'value': [int(child) for child in value]}
		if all(type(child) is int for child in value):
			return {'type': 'ARRAY', 'subtype': 1, 'value': value}
		if all(type(child) in {int, float} for child in value):
			return {'type': 'ARRAY', 'subtype': 8, 'value': value}
		raise ValueError('Unsupported Quick Favorite property array')
	if value is None:
		return {'type': 'ID', 'value': None}
	kind = {bool: 'BOOL', int: 'INT', float: 'DOUBLE', str: 'STRING'}.get(type(value))
	if kind is None:
		raise ValueError('Unsupported Quick Favorite setting')
	result = {'type': kind, 'value': value}
	if kind == 'STRING':
		result['subtype'] = 0
	return result

def normalize_data(data):
	if (not isinstance(data, dict) or data.get('format') != FORMAT or type(data.get('version')) is not int
			or data['version'] != 1 or not isinstance(data.get('items'), list)):
		raise ValueError('Not a supported UTG Quick Favorites JSON file')
	menus = {}
	contexts = bpy.types.UILayout.bl_rna.properties['operator_context'].enum_items
	for saved in data['items']:
		if not isinstance(saved, dict):
			raise ValueError('Expected a Quick Favorite item')
		key = checked_text(saved['editor']), checked_text(saved['context'])
		menu = menus.setdefault(key, {'editor': key[0], 'context': key[1], 'items': []})
		kind = next((number for number, name in KINDS.items() if name == saved['kind']), None)
		if kind is None:
			raise ValueError('Unsupported Quick Favorite item kind')
		entry = {'kind': kind, 'label': saved.get('label', '')}
		props = saved.get('props', {})
		if props is not None and not isinstance(props, dict):
			raise ValueError('Expected a Quick Favorite settings object')
		if kind == 2:
			identifier = saved['idname']
			if not isinstance(identifier, str) or not re.fullmatch(r'[A-Za-z_]\w*\.[A-Za-z_]\w*', identifier):
				raise ValueError('Invalid Quick Favorite operator name')
			module, name = identifier.split('.', 1)
			call_context, field = saved.get('opcontext', 'INVOKE_REGION_WIN'), saved.get('enum', '')
			entry.update(operator=module.upper() + '_OT_' + name, field=field,
				call_context=contexts[call_context].value,
				properties=property_record(props) if props is not None else None)
		elif kind == 3:
			entry['menu'] = saved['idname']
		elif kind == 4:
			entry.update(path=saved['path'], field=saved['property'], index=saved.get('index', -1))
		menu['items'].append(entry)
	return list(menus.values())

def checked_text(value, limit=64):
	if not isinstance(value, str) or '\0' in value or len(value.encode('utf-8')) >= limit:
		raise ValueError(f'Expected text shorter than {limit} UTF-8 bytes')
	return value

def checked_int(value, minimum=-2147483648, maximum=2147483647):
	if type(value) is not int or not minimum <= value <= maximum:
		raise ValueError('Invalid integer in Quick Favorites file')
	return value

def checked_number(value):
	if type(value) not in {int, float} or not math.isfinite(value):
		raise ValueError('Invalid number in Quick Favorites file')
	return value

def decode_property(record, depth=0):
	if depth > 32 or not isinstance(record, dict):
		raise ValueError('Invalid or excessively nested Quick Favorite properties')
	kind, value = record['type'], record['value']
	if kind == 'GROUP':
		if not isinstance(value, dict):
			raise ValueError('Expected a property group')
		return {checked_text(name): decode_property(child, depth + 1) for name, child in value.items()}
	if kind in {'ARRAY', 'COLLECTION'}:
		if not isinstance(value, list):
			raise ValueError('Expected a property array')
		if kind == 'COLLECTION':
			return [decode_property(child, depth + 1) for child in value]
		subtype = checked_int(record['subtype'], 0, 10)
		if subtype not in ARRAY_TYPES:
			raise ValueError('Unsupported Quick Favorite array type')
		if subtype == 10:
			return [bool(checked_int(item, 0, 1)) for item in value] if value else array('i')
		return array(ARRAY_TYPES[subtype], [checked_int(item) if subtype == 1 else checked_number(item) for item in value])
	if kind == 'STRING':
		subtype = checked_int(record['subtype'], 0, 1)
		if subtype == 1:
			return base64.b64decode(value, validate=True)
		return checked_text(value, 16 * 1024 * 1024)
	if kind == 'INT':
		return checked_int(value)
	if kind == 'BOOL':
		if type(value) is not bool:
			raise ValueError('Expected a boolean property')
		return value
	if kind in {'FLOAT', 'DOUBLE'}:
		return float(checked_number(value))
	if kind == 'ID':
		if value is not None:
			raise ValueError('Quick Favorites cannot safely store references to project data-blocks')
		return 0
	raise ValueError(f'Unsupported Quick Favorite property: {kind}')

def normalize_property(prop, record, schema):
	kind = record['type']
	if kind == 'FLOAT':
		prop.type = b'\x02'
		prop.data.val = struct.unpack('=i', struct.pack('=f', record['value']))[0]
		prop.data.val2 = 0
	elif kind == 'ARRAY' and record['subtype'] == 10 and not record['value']:
		prop.subtype = b'\x0a'
	elif kind == 'ID':
		prop.type = b'\x07'
		prop.data.pointer = None
	elif kind == 'GROUP':
		for child in native.linked(schema.ctype('IDProperty'), prop.data.group.first):
			normalize_property(child, record['value'][native.text(child.name)], schema)
	elif kind == 'COLLECTION' and prop.len:
		if native.integer(prop.type) != 9:
			raise ValueError('Unsupported heterogeneous Quick Favorite collection')
		for child, saved in zip((schema.ctype('IDProperty') * prop.len).from_address(prop.data.pointer), record['value']):
			normalize_property(child, saved, schema)

class NativeStorage:
	"""Prepare native allocations without linking partially imported menus."""
	def __init__(self, schema):
		self.schema = schema
		self.carrier = bpy.data.meshes.new('UTG Quick Favorites Import')
		self.buffers = []
		self.properties = []
		self.index = 0

	def property(self, value):
		self.index += 1
		self.carrier[str(self.index)] = value
		id_ = self.schema.ctype('ID').from_address(self.carrier.as_pointer())
		root = self.schema.ctype('IDProperty').from_address(id_.properties)
		return self.schema.ctype('IDProperty').from_address(root.data.group.last)

	def allocate(self, name):
		type_ = self.schema.ctype(name)
		# IDProperty byte buffers use Blender's allocator, so Blender can own and free these structs.
		owner = self.property(bytes(ctypes.sizeof(type_)))
		if (native.integer(owner.type) != 0 or native.integer(owner.subtype) != 1
				or owner.len < ctypes.sizeof(type_) or not owner.data.pointer
				or owner.data.pointer % ctypes.alignment(type_)):
			raise RuntimeError('Unsupported native allocation layout')
		self.buffers.append(owner)
		return type_.from_address(owner.data.pointer)

	def operator_properties(self, record):
		owner = self.property(decode_property(record))
		normalize_property(owner, record, self.schema)
		result = self.allocate('IDProperty')
		ctypes.memmove(ctypes.addressof(result), ctypes.addressof(owner), ctypes.sizeof(result))
		result.next = result.prev = None
		result.name = b''
		self.properties.append(owner)
		return ctypes.addressof(result)

	def release(self):
		# Transfer ownership only after the complete import has been prepared successfully.
		for prop in self.properties:
			prop.type = b'\x01'
			ctypes.memset(ctypes.addressof(prop.data), 0, ctypes.sizeof(prop.data))
			prop.len = prop.totallen = 0
			prop.ui_data = None
		for owner in self.buffers:
			owner.data.pointer = None
			owner.len = owner.totallen = 0

	def reclaim(self, address):
		# Let Blender free replaced allocations through temporary native property ownership.
		owner = self.property(0)
		owner.type = b'\x00'
		owner.subtype = b'\x01'
		owner.data.pointer = address

	def reclaim_menus(self, address):
		for menu in native.linked(self.schema.ctype('bUserMenu'), address):
			for item in native.linked(self.schema.ctype('bUserMenuItem'), menu.items.first):
				if native.integer(item.type) == 2:
					data = self.schema.ctype('bUserMenuItem_Op').from_address(ctypes.addressof(item))
					if data.prop:
						prop = self.schema.ctype('IDProperty').from_address(data.prop)
						owner = self.property(0)
						for name in ('type', 'subtype', 'flag', 'data', 'len', 'totallen', 'ui_data'):
							setattr(owner, name, getattr(prop, name))
						self.reclaim(data.prop)
				self.reclaim(ctypes.addressof(item))
			self.reclaim(ctypes.addressof(menu))

	def close(self):
		bpy.data.meshes.remove(self.carrier)

def append_link(list_, item, type_):
	address = ctypes.addressof(item)
	item.prev, item.next = list_.last, None
	if list_.last:
		type_.from_address(list_.last).next = address
	else:
		list_.first = address
	list_.last = address

def frozen_value(value):
	if isinstance(value, dict):
		return tuple(sorted((name, frozen_value(child)) for name, child in value.items()))
	if isinstance(value, set):
		return frozenset(value)
	if isinstance(value, (str, bytes)) or value is None:
		return value
	try:
		return tuple(frozen_value(child) for child in value)
	except TypeError:
		return value

def matching_properties(owner, stored):
	values = {}
	for name, raw in stored.items():
		prop = owner.bl_rna.properties.get(name)
		if prop is None:
			values[name] = raw
			continue
		value = raw if prop.type == 'ENUM' and isinstance(raw, str) else getattr(owner, name)
		if prop.type == 'POINTER' and isinstance(raw, dict):
			value, default = matching_properties(value, raw), {}
		elif prop.type == 'COLLECTION' and isinstance(raw, list):
			if len(value) != len(raw):
				raise ValueError('Favorite collection cannot be compared')
			value, default = [matching_properties(item, saved) for item, saved in zip(value, raw)], []
		elif getattr(prop, 'is_array', False):
			value, default = tuple(value), tuple(prop.default_array)
		elif prop.type == 'ENUM' and prop.is_enum_flag:
			value, default = set(value), set(prop.default_flag)
		else:
			if prop.type == 'ENUM' and not value:
				raise ValueError('Favorite enum cannot be compared')
			default = prop.default
		if value != default:
			values[name] = value
	return values

def favorite_key(context, entry, keymap, previous):
	from . import favorites
	kind = entry['kind']
	checked_text(entry['label'])
	if kind == 1:
		return kind, previous
	if kind == 2:
		identifier, field = checked_text(entry['operator']), checked_text(entry['field'])
		values = decode_property(entry['properties']) if entry['properties'] is not None else {}
		canonical = values
		item = None
		try:
			item = keymap.keymap_items.new(favorites.operator_name(identifier), 'NONE', 'PRESS')
			favorites.set_rna_values(item.properties, values)
			canonical = matching_properties(item.properties, values)
		except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
			pass
		finally:
			if item is not None:
				keymap.keymap_items.remove(item)
		return kind, identifier, field, entry['call_context'], frozen_value(canonical)
	if kind == 3:
		return kind, checked_text(entry['menu'])
	path, field, index = checked_text(entry['path'], 256), checked_text(entry['field']), checked_int(entry['index'], -1)
	try:
		owner, prop, value = favorites.property_target(context, path, field, -1)
		field = (True, prop.custom_key) if hasattr(prop, 'custom_key') else (False, field)
		if not getattr(prop, 'is_array', False):
			index = -1
	except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
		field = (field.startswith('['), field)
	return kind, 'tool_settings' if path == 'scene.tool_settings' else path, field, index

def unique_menus(context, data):
	keymaps = context.window_manager.keyconfigs.addon.keymaps
	keymap = keymaps.new(name='Universal Gizmo Favorite Matching', space_type='EMPTY')
	seen, imported = {}, []
	try:
		for existing, menus in ((True, native_menus(context)), (False, normalize_data(data))):
			for menu in menus:
				keys = seen.setdefault((menu['editor'], menu['context']), set())
				items, previous = [], None
				for entry in menu['items']:
					key = favorite_key(context, entry, keymap, previous)
					if not existing and key not in keys:
						items.append(entry)
					keys.add(key)
					if entry['kind'] != 1:
						previous = key
				if not existing and items:
					imported.append({**menu, 'items': items})
	finally:
		keymaps.remove(keymap)
	return imported

def prepare_menus(storage, saved_menus):
	schema = storage.schema
	menus = schema.ctype('ListBase')()
	count = 0
	for saved in saved_menus:
		space = spaces()[saved['editor']].value
		context = checked_text(saved['context'])
		menu = storage.allocate('bUserMenu')
		menu.space_type, menu.context = bytes([space]), context.encode('utf-8')
		append_link(menus, menu, type(menu))
		for entry in saved['items']:
			kind = entry['kind']
			data = storage.allocate(ITEM_TYPES[kind])
			item = data if kind == 1 else data.item
			item.type, item.ui_name = bytes([kind]), checked_text(entry['label']).encode('utf-8')
			if kind == 2:
				data.op_idname = checked_text(entry['operator']).encode('utf-8')
				data.op_prop_enum = checked_text(entry['field']).encode('utf-8')
				data.opcontext = bytes([entry['call_context']])
				if entry['properties'] is not None:
					if not isinstance(entry['properties'], dict) or entry['properties'].get('type') != 'GROUP':
						raise ValueError('Operator properties must be a group')
					data.prop = storage.operator_properties(entry['properties'])
			elif kind == 3:
				data.mt_idname = checked_text(entry['menu']).encode('utf-8')
			elif kind == 4:
				data.context_data_path = checked_text(entry['path'], 256).encode('utf-8')
				data.prop_id = checked_text(entry['field']).encode('utf-8')
				data.prop_index = checked_int(entry['index'], -1)
			append_link(menu.items, item, schema.ctype('bUserMenuItem'))
			count += kind != 1
	return menus, count

def import_data(context, data):
	saved_menus = unique_menus(context, data)
	if not saved_menus:
		return 0
	b = bridge()
	user = b.user(context)
	storage = NativeStorage(b.schema)
	try:
		menus, count = prepare_menus(storage, saved_menus)
		current = list(native.linked(b.schema.ctype('bUserMenu'), user.user_menus.first))
		imported = list(native.linked(b.schema.ctype('bUserMenu'), menus.first))
		storage.release()
		by_context = {(native.integer(menu.space_type), native.text(menu.context)): menu for menu in current}
		for menu in imported:
			existing = by_context.get((native.integer(menu.space_type), native.text(menu.context)))
			if existing is None:
				append_link(user.user_menus, menu, type(menu))
			else:
				for item in list(native.linked(b.schema.ctype('bUserMenuItem'), menu.items.first)):
					append_link(existing.items, item, type(item))
				storage.reclaim(ctypes.addressof(menu))
		context.preferences.is_dirty = True
	finally:
		storage.close()
	from . import settings
	settings.redraw()
	return count

def clear_data(context):
	b = bridge()
	user = b.user(context)
	storage = NativeStorage(b.schema)
	try:
		old = user.user_menus.first
		user.user_menus.first = user.user_menus.last = None
		storage.reclaim_menus(old)
		context.preferences.is_dirty = True
	finally:
		storage.close()
	from . import settings
	settings.redraw()

def load_file(operator, context, path):
	try:
		data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
		count = import_data(context, data)
	except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError, RuntimeError) as error:
		operator.report({'ERROR'}, f'Could not load Quick Favorites: {error}')
		return {'CANCELLED'}
	operator.report({'INFO'}, f'Added {count} Quick Favorites')
	return {'FINISHED'}

def draw(layout):
	layout.label(text='Quick Favorites')
	row = layout.row(align=True)
	row.operator('wm.universal_gizmo_favorites_export', text='Save', icon='EXPORT')
	row.operator('wm.universal_gizmo_favorites_import', text='Load', icon='IMPORT')
	row.operator('wm.universal_gizmo_favorites_clear', text='Clear', icon='TRASH')
	layout.operator('wm.universal_gizmo_favorites_starter', text='Add starter Quick Favorites', icon='ADD')

class UTG_OT_favorites_export(bpy.types.Operator, ExportHelper):
	bl_idname = 'wm.universal_gizmo_favorites_export'
	bl_label = 'Save Quick Favorites'
	bl_description = 'Save all Blender Quick Favorites, from every editor and mode, to JSON'
	filename_ext = '.json'
	filter_glob: StringProperty(default='*.json', options={'HIDDEN'})

	def invoke(self, context, event):
		if not self.filepath:
			self.filepath = 'quick_favorites.json'
		return ExportHelper.invoke(self, context, event)

	def execute(self, context):
		try:
			data = export_data(context)
			text = json.dumps(data, ensure_ascii=False, indent='\t', allow_nan=False) + '\n'
			Path(self.filepath).write_text(text, encoding='utf-8')
		except (OSError, ValueError, TypeError, KeyError, RuntimeError) as error:
			self.report({'ERROR'}, f'Could not save Quick Favorites: {error}')
			return {'CANCELLED'}
		count = sum(item['kind'] != 'SEPARATOR' for item in data['items'])
		self.report({'INFO'}, f'Saved {count} Quick Favorites')
		return {'FINISHED'}

class UTG_OT_favorites_import(bpy.types.Operator, ImportHelper):
	bl_idname = 'wm.universal_gizmo_favorites_import'
	bl_label = 'Load Quick Favorites'
	bl_description = 'Load UTG Quick Favorites JSON and add them to the current favorites'
	filename_ext = '.json'
	filter_glob: StringProperty(default='*.json', options={'HIDDEN'})

	def execute(self, context):
		return load_file(self, context, self.filepath)

class UTG_OT_favorites_starter(bpy.types.Operator):
	bl_idname = 'wm.universal_gizmo_favorites_starter'
	bl_label = 'Add starter Quick Favorites'
	bl_description = 'Append the bundled starter Quick Favorites to the current favorites'

	def execute(self, context):
		return load_file(self, context, Path(__file__).with_name('quick_favorites.json'))

class UTG_OT_favorites_clear(bpy.types.Operator):
	bl_idname = 'wm.universal_gizmo_favorites_clear'
	bl_label = 'Clear Quick Favorites'
	bl_description = 'Delete all Blender Quick Favorites in every editor and mode'

	def invoke(self, context, event):
		return context.window_manager.invoke_confirm(self, event, title='Clear All Quick Favorites?',
			message='This will delete ALL existing Quick Favorites in every editor and mode.',
			confirm_text='Clear All', icon='WARNING')

	def execute(self, context):
		try:
			clear_data(context)
		except (ValueError, RuntimeError) as error:
			self.report({'ERROR'}, f'Could not clear Quick Favorites: {error}')
			return {'CANCELLED'}
		self.report({'INFO'}, 'Cleared all Quick Favorites')
		return {'FINISHED'}

CLASSES = (UTG_OT_favorites_export, UTG_OT_favorites_import, UTG_OT_favorites_clear, UTG_OT_favorites_starter)
