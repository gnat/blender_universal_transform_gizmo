# SPDX-License-Identifier: GPL-3.0-or-later
"""Access live Quick Favorites using the running build's own DNA schema."""
import ctypes
import re
import struct
import tempfile
from pathlib import Path
import bpy

_BRIDGE = None

class Schema:
	def __init__(self):
		# An empty library provides the exact running build's schema, without saving user data.
		with tempfile.TemporaryDirectory(prefix='utg-schema-') as directory:
			path = Path(directory) / 'schema.blend'
			bpy.data.libraries.write(str(path), set(), compress=False)
			data = path.read_bytes()
		self.data = data[data.index(b'SDNANAME'):]
		self.offset = 8
		self.names = self.strings()
		self.expect(b'TYPE')
		self.types = self.strings()
		self.expect(b'TLEN')
		self.lengths = dict(zip(self.types, self.unpack('H' * len(self.types))))
		self.align()
		self.expect(b'STRC')
		self.structs = {}
		for i in range(self.unpack('I')[0]):
			type_index, count = self.unpack('HH')
			self.structs[self.types[type_index]] = [(self.types[t], self.names[n])
							for t, n in (self.unpack('HH') for j in range(count))]
		self.built = {}

	def take(self, count):
		data = self.data[self.offset:self.offset + count]
		self.offset += count
		return data

	def expect(self, value):
		if self.take(len(value)) != value:
			raise RuntimeError('Unsupported Blender data schema')

	def unpack(self, format):
		return struct.unpack('=' + format, self.take(struct.calcsize('=' + format)))

	def align(self):
		self.offset = (self.offset + 3) & ~3

	def strings(self):
		values = []
		for i in range(self.unpack('I')[0]):
			end = self.data.index(b'\0', self.offset)
			values.append(self.take(end - self.offset + 1)[:-1].decode())
		self.align()
		return values

	def ctype(self, name):
		primitive = {'char': ctypes.c_char, 'uchar': ctypes.c_ubyte,
			'short': ctypes.c_short, 'ushort': ctypes.c_ushort, 'int': ctypes.c_int, 'uint': ctypes.c_uint,
			'int8_t': ctypes.c_int8, 'uint8_t': ctypes.c_uint8, 'int64_t': ctypes.c_int64,
			'uint64_t': ctypes.c_uint64, 'float': ctypes.c_float, 'double': ctypes.c_double}
		if name in primitive:
			return primitive[name]
		if name in self.built:
			return self.built[name]
		fields = []
		for type_name, field in self.structs[name]:
			kind = ctypes.c_void_p if '*' in field else self.ctype(type_name)
			for count in reversed(re.findall(r'\[(\d+)\]', field)):
				kind = kind * int(count)
			fields.append((re.search(r'[A-Za-z_]\w*', field).group(), kind))
		result = type(name, (ctypes.Structure,), {'_fields_': fields})
		if ctypes.sizeof(result) != self.lengths[name]:
			raise RuntimeError('Unsupported Blender structure: ' + name)
		self.built[name] = result
		return result

def integer(value):
	return value[0] if isinstance(value, bytes) else int(value)

def text(value):
	return value.split(b'\0', 1)[0].decode('utf-8', errors='replace')

def linked(type_, address):
	seen = set()
	while address:
		if address in seen or address % ctypes.alignment(type_):
			raise RuntimeError('Invalid Quick Favorites list')
		seen.add(address)
		item = type_.from_address(address)
		yield item
		address = item.next

class Bridge:
	def __init__(self):
		self.schema = Schema()
		self.detached = []
		for name in ('UserDef', 'bUserMenu', 'bUserMenuItem', 'bUserMenuItem_Op',
					'bUserMenuItem_Menu', 'bUserMenuItem_Prop', 'IDProperty', 'ID'):
			self.schema.ctype(name)

	def user(self, context):
		p = context.preferences
		user = self.schema.ctype('UserDef').from_address(p.as_pointer())
		if (integer(user.gizmo_size) != p.view.gizmo_size or user.undosteps != p.edit.undo_steps
				or user.themes.first != p.themes[0].as_pointer()
				or (len(p.addons) and user.addons.first != p.addons[0].as_pointer())):
			raise RuntimeError('Blender preferences layout does not match its schema')
		return user

	def id_value(self, address):
		if not address:
			return None
		id_ = self.schema.ctype('ID').from_address(address)
		name = text(id_.name)[2:]
		for prop in bpy.data.bl_rna.properties:
			if prop.type != 'COLLECTION':
				continue
			collection = getattr(bpy.data, prop.identifier)
			candidate = collection.get(name)
			if candidate is not None:
				if candidate.as_pointer() == address:
					return candidate
				for candidate in collection:
					if candidate.as_pointer() == address:
						return candidate
		raise ValueError('Favorite references an unavailable data-block')

	def property_value(self, prop):
		kind = integer(prop.type)
		data = prop.data
		if kind == 0:
			binary = integer(prop.subtype) == 1
			value = ctypes.string_at(data.pointer, max(0, prop.len - (0 if binary else 1))) if data.pointer else b''
			return value if binary else value.decode('utf-8', errors='replace')
		if kind in {1, 10}:
			return bool(data.val) if kind == 10 else data.val
		if kind == 2:
			return struct.unpack('=f', struct.pack('=i', data.val))[0]
		if kind == 8:
			return struct.unpack('=d', struct.pack('=ii', data.val, data.val2))[0]
		if kind == 6:
			return self.properties(data.group.first)
		if kind == 7:
			return self.id_value(data.pointer)
		if kind == 5:
			type_ = {1: ctypes.c_int, 2: ctypes.c_float, 8: ctypes.c_double, 10: ctypes.c_int8}.get(integer(prop.subtype))
			if type_ is not None and prop.len >= 0:
				return list((type_ * prop.len).from_address(data.pointer)) if prop.len else []
		if kind == 9 and prop.len >= 0:
			type_ = self.schema.ctype('IDProperty')
			return [self.property_value(item) for item in (type_ * prop.len).from_address(data.pointer)] if prop.len else []
		raise ValueError('Unsupported favorite property type')

	def properties(self, address):
		return {text(prop.name): self.property_value(prop)
				for prop in linked(self.schema.ctype('IDProperty'), address) if not prop.flag & 128}

	def menus(self, context):
		user = self.user(context)
		mode = {'OBJECT': 'objectmode', 'EDIT_MESH': 'mesh_edit', 'POSE': 'posemode'}.get(context.mode)
		if mode is None:
			raise ValueError('Unsupported favorites context')
		spaces = context.area.bl_rna.properties['type'].enum_items
		types = [spaces[context.area.type].value, spaces['TOPBAR'].value, spaces['PROPERTIES'].value]
		menus = list(linked(self.schema.ctype('bUserMenu'), user.user_menus.first))
		for space in types:
			for menu in menus:
				if integer(menu.space_type) == space and text(menu.context) == mode:
					yield menu

	def has_entries(self, context, predicate=None):
		return any(predicate(context, entry) if predicate else True for entry in self.entries(context, with_properties=False))

	def entries(self, context, with_properties=True):
		for menu in self.menus(context):
			for item in linked(self.schema.ctype('bUserMenuItem'), menu.items.first):
				kind = integer(item.type)
				if kind == 1:
					continue
				address = ctypes.addressof(item)
				entry = {'label': text(item.ui_name), 'kind': kind, 'key': f'{ctypes.addressof(menu):x}:{address:x}'}
				if kind == 2:
					data = self.schema.ctype('bUserMenuItem_Op').from_address(address)
					entry.update(operator=text(data.op_idname), field=text(data.op_prop_enum), call_context=integer(data.opcontext))
					if with_properties:
						try:
							entry['properties'] = self.property_value(self.schema.ctype('IDProperty').from_address(data.prop)) if data.prop else {}
						except (ValueError, TypeError, KeyError) as error:
							entry['error'] = str(error)
				elif kind == 3:
					data = self.schema.ctype('bUserMenuItem_Menu').from_address(address)
					entry['menu'] = text(data.mt_idname)
				elif kind == 4:
					data = self.schema.ctype('bUserMenuItem_Prop').from_address(address)
					entry.update(path=text(data.context_data_path), field=text(data.prop_id), index=data.prop_index)
				else:
					continue
				yield entry

	def remove(self, context, key):
		entry = next((entry for entry in self.entries(context) if entry['key'] == key), None)
		if entry is None:
			raise ValueError('This favorite is no longer in the current Favorites list')
		menu_address, item_address = (int(part, 16) for part in key.split(':'))
		menu = self.schema.ctype('bUserMenu').from_address(menu_address)
		type_ = self.schema.ctype('bUserMenuItem')
		item = type_.from_address(item_address)
		previous = type_.from_address(item.prev) if item.prev else None
		following = type_.from_address(item.next) if item.next else None
		if ((previous.next if previous else menu.items.first) != item_address
				or (following.prev if following else menu.items.last) != item_address):
			raise RuntimeError('Quick Favorites list changed before removal')
		# Retain detached allocations for the session; Python cannot call Blender's allocator.
		self.detached.append(item)
		if previous:
			previous.next = item.next
		else:
			menu.items.first = item.next
		if following:
			following.prev = item.prev
		else:
			menu.items.last = item.prev
		item.next = item.prev = None
		context.preferences.is_dirty = True

def entries(context):
	global _BRIDGE
	if _BRIDGE is None:
		_BRIDGE = Bridge()
	return list(_BRIDGE.entries(context))

def has_entries(context, predicate=None):
	global _BRIDGE
	if _BRIDGE is None:
		_BRIDGE = Bridge()
	return _BRIDGE.has_entries(context, predicate)

def popup_regions(context):
	global _BRIDGE
	if _BRIDGE is None:
		_BRIDGE = Bridge()
	schema = _BRIDGE.schema
	screen = schema.ctype('bScreen').from_address(context.window.screen.as_pointer())
	return {ctypes.addressof(region): (region.winrct.xmin, region.winrct.ymin, region.winrct.xmax, region.winrct.ymax)
		for region in linked(schema.ctype('ARegion'), screen.regionbase.first)}

def remove(context, key):
	if _BRIDGE is None:
		raise RuntimeError('Quick Favorites has not been loaded')
	_BRIDGE.remove(context, key)
