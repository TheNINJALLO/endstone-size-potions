"""Version-pinned Linux ABI bridge. No pattern scanning or user-supplied offsets.

Endstone's internal symbols are hidden from dlsym. Resolve their named ELF
symbols from the exact file already mapped in this process. A stripped or
unexpected image is rejected, not guessed. See native/collision.cpp.
"""
from __future__ import annotations
import ctypes as C
from dataclasses import dataclass
import hashlib
from importlib import metadata
import mmap
import os
from pathlib import Path
import platform
import struct

from .compatibility import select_native_profile

# This order matches the Functions struct in native/collision.cpp.
COMPANION_ABI = 3
SYMBOLS = (
    '_ZN8endstone4core14EndstoneServer11getInstanceEv',
    '_ZNK8endstone4core14EndstoneServer18getProtocolVersionEv',
    '_ZNK8endstone4core14EndstoneServer15isPrimaryThreadEv',
    '_ZNK8endstone4core14EndstoneServer16getEndstoneLevelEv',
    '_ZNK8endstone4core13EndstoneLevel9getHandleEv',
    '_ZNK5Actor7getAABBEv',
    '_ZNK5Actor10getAABBDimEv',
    '_ZNK5Actor8isPlayerEv',
    '_ZNK5Actor9isRemovedEv',
    '_ZNK5Actor12getRuntimeIDEv',
    '_ZN5Actor7setAABBERK4AABB',
    '_ZN5Actor22queueBBUpdateFromValueERK4Vec2',
    '_ZNK5Actor11getPositionEv',
    '_ZNK5Actor8isRidingEv',
    '_ZNK5Actor10isSneakingEv',
    '_ZNK5Actor13getStatusFlagE10ActorFlags',
)

class NativeError(ValueError):
    pass

@dataclass(frozen=True)
class MapEntry:
    start: int
    end: int
    permissions: str
    offset: int
    device: str
    inode: int
    path: str

def process_maps(text: str | None = None) -> list[MapEntry]:
    if text is None:
        text = Path('/proc/self/maps').read_text()
    out = []
    for line in text.splitlines():
        fields = line.split(None, 5)
        if len(fields) != 6:
            continue
        lo, hi = fields[0].split('-')
        out.append(MapEntry(int(lo,16),int(hi,16),fields[1],int(fields[2],16),fields[3],int(fields[4]),fields[5]))
    return out

class ElfImage:
    """Bounded ELF64 little-endian reader for the required STT_FUNC symbols."""
    def __init__(self, data):
        self.data = data
        self.size = len(data)
        h = self.unpack('<16sHHIQQQIHHHHHH', 0)
        ident, kind, machine, version, _, phoff, shoff, _, hsize, phsize, phnum, shsize, shnum, _ = h
        if ident[:6] != b'\x7fELF\x02\x01' or kind != 3 or machine != 62 or version != 1 or hsize != 64:
            raise NativeError('Native runtime must be a little-endian x86_64 ELF shared object.')
        if not 1 <= phnum <= 256 or phsize != 56 or not 1 <= shnum <= 65535 or shsize != 64:
            raise NativeError('Unsupported ELF section/program-header layout.')
        self.programs = [self.unpack('<IIQQQQQQ',phoff+i*phsize) for i in range(phnum)]
        self.sections = [self.unpack('<IIQQQQIIQQ',shoff+i*shsize) for i in range(shnum)]
        self.image_zero = next((p[3] for p in self.programs if p[0]==1 and p[2]==0), None)
        if self.image_zero is None:
            raise NativeError('No zero-offset ELF load segment.')
    def unpack(self, fmt: str, offset: int):
        size=struct.calcsize(fmt)
        if offset < 0 or offset+size > self.size:
            raise NativeError('Truncated ELF metadata.')
        return struct.unpack_from(fmt,self.data,offset)
    def slice(self, offset: int, size: int):
        if offset < 0 or size < 0 or offset+size > self.size:
            raise NativeError('ELF section extends past the file.')
        return self.data[offset:offset+size]
    def functions(self, wanted=SYMBOLS) -> dict[str,int]:
        wanted_bytes = {n.encode():n for n in wanted}
        found = {}
        for sh in self.sections:
            _,kind,_,_,offset,size,link,_,_,entry_size=sh
            if kind not in (2,11):
                continue
            if entry_size != 24 or size % 24 or size//24 > 4_000_000 or link >= len(self.sections):
                raise NativeError('Invalid ELF symbol table.')
            strings=self.sections[link]
            if strings[1] != 3:
                raise NativeError('ELF symbol table has no valid string table.')
            st=self.slice(strings[4],strings[5])
            # Validate the entire symbol table extent before iterating it.
            if offset+size>self.size:
                raise NativeError('Truncated ELF symbol table.')
            for pos in range(offset,offset+size,24):
                name,info,_,section,value,length=self.unpack('<IBBHQQ',pos)
                if info & 15 != 2 or section==0 or value==0 or length==0:
                    continue
                if name >= len(st):
                    raise NativeError('ELF symbol name points past the string table.')
                end=st.find(b'\0',name,min(len(st),name+1024))
                if end<0:
                    continue
                label=wanted_bytes.get(st[name:end])
                if label is None:
                    continue
                if not any(p[0]==1 and p[1]&1 and p[3]<=value and value+length<=p[3]+p[6] for p in self.programs):
                    raise NativeError(f'Native symbol {label} is outside executable ELF segments.')
                if label in found and found[label]!=value:
                    raise NativeError(f'Ambiguous native function: {label}')
                found[label]=value
        missing=set(wanted)-set(found)
        if missing:
            raise NativeError('Required named native symbols are absent (possibly stripped runtime): '+', '.join(sorted(missing)))
        return found

def resolve_loaded_runtime(path: Path, maps: list[MapEntry]) -> tuple[dict[str,int],dict]:
    resolved=path.resolve(strict=True)
    rows=[m for m in maps if m.path==str(resolved)]
    if not rows or any(m.path.endswith(' (deleted)') for m in rows):
        raise NativeError('Runtime file is not a current, intact mapped image.')
    stat=resolved.stat()
    expected_device=f'{os.major(stat.st_dev):02x}:{os.minor(stat.st_dev):02x}'
    if any(m.inode!=stat.st_ino or m.device.lower()!=expected_device for m in rows):
        raise NativeError('Mapped runtime inode/device differs from the on-disk file.')
    zero=[m for m in rows if m.offset==0]
    if len(zero)!=1 or stat.st_size>1_000_000_000:
        raise NativeError('Ambiguous/oversized runtime image.')
    with resolved.open('rb') as handle, mmap.mmap(handle.fileno(),0,access=mmap.ACCESS_READ) as data:
        image=ElfImage(data)
        base=zero[0].start-image.image_zero
        symbols={name:base+offset for name,offset in image.functions().items()}
        digest=hashlib.sha256(data).hexdigest()
    for name,address in symbols.items():
        if not any(m.start<=address<m.end and 'x' in m.permissions for m in rows):
            raise NativeError('Resolved native function is not in a mapped executable segment: '+name)
    return symbols,{'runtime_path':str(resolved),'runtime_sha256':digest,
                    'symbols_resolved':len(symbols),'profile':'not selected (symbol resolution only)',
                    'companion_abi':COMPANION_ABI,'native_pose_flags':True}

class Vec3(C.Structure):
    _fields_=[('x',C.c_float),('y',C.c_float),('z',C.c_float)]
class Vec2(C.Structure):
    _fields_=[('x',C.c_float),('y',C.c_float)]
class Box(C.Structure):
    _fields_=[('min',C.c_float*3),('max',C.c_float*3)]
class Readback(C.Structure):
    _fields_=[('box',Box),('dimensions',Vec2),('runtime_id',C.c_uint64),('riding',C.c_uint32),('sneaking',C.c_uint32),('crawling',C.c_uint32),('swimming',C.c_uint32),
              ('gliding',C.c_uint32),('sleeping',C.c_uint32)]
class Bindings(C.Structure):
    _fields_=[('functions',C.c_void_p*len(SYMBOLS)), ('protocol', C.c_int), ('lookup_slot', C.c_int)]

@dataclass(frozen=True)
class Shape:
    minimum: tuple[float,float,float]
    maximum: tuple[float,float,float]
    width: float
    height: float
    runtime_id: int
    riding: bool = False
    sneaking: bool = False
    crawling: bool = False
    swimming: bool = False
    gliding: bool = False
    sleeping: bool = False
    def report(self):
        return {'min':self.minimum,'max':self.maximum,'stored_width':self.width,'stored_height':self.height,
                'aabb_width':self.maximum[0]-self.minimum[0],
                'aabb_height':self.maximum[1]-self.minimum[1],
                'aabb_depth':self.maximum[2]-self.minimum[2],'runtime_id':self.runtime_id,
                'riding':self.riding,'sneaking':self.sneaking,'crawling':self.crawling,
                'swimming':self.swimming,'gliding':self.gliding,'sleeping':self.sleeping}

class NativeBackend:
    def __init__(self, addresses: dict[str,int], details: dict, library: Path | None=None):
        self.details=details
        library=library or Path(__file__).parent/'native/libninjos_size_collision.so'
        # PyDLL preserves the GIL. All calls must additionally pass the native
        # primary-thread check; packet callbacks must never call this object.
        self.lib=C.PyDLL(str(library))
        if not all(hasattr(self.lib, symbol) for symbol in
                   ('ns_abi_version', 'ns_error', 'ns_bind', 'ns_inspect', 'ns_resize')):
            raise NativeError('Incomplete collision library. Replace the complete wheel and restart.')
        self.lib.ns_abi_version.restype=C.c_uint
        if self.lib.ns_abi_version()!=COMPANION_ABI:
            raise NativeError(f'Expected companion ABI {COMPANION_ABI}. Restart after replacing the complete wheel.')
        self.lib.ns_error.restype=C.c_char_p
        self.lib.ns_bind.argtypes=[C.POINTER(Bindings)]
        self.lib.ns_bind.restype=C.c_int
        self.lib.ns_inspect.argtypes=[C.c_uint64,C.POINTER(Vec3),C.POINTER(Readback)]
        self.lib.ns_inspect.restype=C.c_int
        self.lib.ns_resize.argtypes=[C.c_uint64,C.POINTER(Vec3),C.c_float,C.c_float,C.c_int,C.POINTER(Readback)]
        self.lib.ns_resize.restype=C.c_int
        binding=Bindings((C.c_void_p*len(SYMBOLS))(*(addresses[n] for n in SYMBOLS)),
                         details['protocol'], details['lookup_slot'])
        self.check(self.lib.ns_bind(C.byref(binding)))
    @classmethod
    def discover(cls, server):
        if platform.system()!='Linux' or platform.machine().lower() not in ('x86_64','amd64'):
            raise NativeError('Collision companion supports Linux x86_64 only; visual-only mode remains available.')
        try:
            version=metadata.version('endstone')
        except metadata.PackageNotFoundError as exc:
            raise NativeError('Cannot verify the installed Endstone distribution version.') from exc
        try:
            profile=select_native_profile(version,server.minecraft_version,server.protocol_version)
        except ValueError as exc:
            raise NativeError(str(exc)) from exc
        maps=process_maps()
        paths={m.path for m in maps if Path(m.path).name=='libendstone_runtime.so'}
        if len(paths)!=1:
            raise NativeError('Cannot uniquely identify loaded libendstone_runtime.so.')
        addresses,details=resolve_loaded_runtime(Path(paths.pop()),maps)
        details.update(profile=profile.description,lookup_slot=profile.lookup_slot,
                       protocol=profile.protocol,endstone_distribution=profile.endstone,
                       minecraft_version=str(server.minecraft_version),source_commit=profile.source_commit)
        return cls(addresses,details)
    def check(self,result):
        if result:
            raise NativeError((self.lib.ns_error() or b'Native operation failed.').decode('utf-8',errors='replace'))
    @staticmethod
    def _shape(out):
        return Shape(tuple(out.box.min),tuple(out.box.max),out.dimensions.x,out.dimensions.y,out.runtime_id,bool(out.riding),bool(out.sneaking),
                     bool(out.crawling),bool(out.swimming),bool(out.gliding),bool(out.sleeping))
    def inspect(self,player):
        p=player.location
        feet=Vec3(float(p.x),float(p.y),float(p.z));out=Readback()
        self.check(self.lib.ns_inspect(int(player.runtime_id),C.byref(feet),C.byref(out)))
        return self._shape(out)
    def resize(self,player,width,height,*,queue=True):
        p=player.location
        feet=Vec3(float(p.x),float(p.y),float(p.z));out=Readback()
        self.check(self.lib.ns_resize(int(player.runtime_id),C.byref(feet),width,height,int(queue),C.byref(out)))
        return self._shape(out)
