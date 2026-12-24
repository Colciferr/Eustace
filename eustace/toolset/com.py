"""Outlook, Word and the default printer, with pywin32 or without it."""

import ctypes
from datetime import datetime, timedelta
import os
import threading

import eustace.toolset.files  # noqa: F401  (the module before this one: see eustace/__init__.py)
from eustace import toolset

# --- Reaching another program's objects (COM automation) ---
# Outlook and Word are driven through pywin32, a package with compiled parts that nobody has signed. Application
# control on some PCs refuses to load those parts, and with them went every tool that touches Outlook and the
# saving of emails as PDF, on a PC where Outlook itself runs fine. What those tools need from pywin32 is small:
# make or find the program's object, read and set properties, call methods, walk a collection. Windows offers all
# of that to any program through IDispatch, and ctypes, which is part of the signed Python, can call it.
#
# So the tools ask here. pywin32 is used wherever it loads, unchanged. Where it does not load, the objects are
# built-in ones (_Object) that behave the same for what Eustace does: item.Subject, mail.To = "...",
# folder.Items.Restrict("..."), collection.Count, collection.Item(1), for x in collection.
# EUSTACE_COM=builtin uses the built-in ones on a PC where pywin32 loads, to try them out.

_S_OK, _S_FALSE = 0, 1
_DISP_E_EXCEPTION, _DISP_E_UNKNOWNNAME = -2147352567, -2147352570
_DISP_E_MEMBERNOTFOUND, _DISP_E_BADPARAMCOUNT, _DISP_E_PARAMNOTOPTIONAL = -2147352573, -2147352562, -2147352561
_DISPATCH_METHOD, _DISPATCH_GET, _DISPATCH_PUT, _DISPATCH_PUTREF = 1, 2, 4, 8
_DISPID_VALUE, _DISPID_PUT, _DISPID_NEWENUM = 0, -3, -4
_LOCALE_USER_DEFAULT = 0x0400
_CLSCTX_INPROC_SERVER, _CLSCTX_LOCAL_SERVER, _CLSCTX_REMOTE_SERVER = 1, 4, 16
_PARAMFLAG_FOPT = 0x10
_TKIND_DISPATCH = 4
(_VT_EMPTY, _VT_NULL, _VT_I2, _VT_I4, _VT_R4, _VT_R8, _VT_CY, _VT_DATE, _VT_BSTR, _VT_DISPATCH, _VT_ERROR, _VT_BOOL,
 _VT_VARIANT, _VT_UNKNOWN, _VT_DECIMAL) = range(15)
_VT_I1, _VT_UI1, _VT_UI2, _VT_UI4, _VT_I8, _VT_UI8, _VT_INT, _VT_UINT = 16, 17, 18, 19, 20, 21, 22, 23
_VT_ARRAY, _VT_BYREF = 0x2000, 0x4000
_OLE_DAY_ZERO = datetime(1899, 12, 30)


class ComError(Exception):
    """A call into another program failed. str() is what the program said, or Windows' words for the code."""

    def __init__(self, hresult: int, text: str):
        super().__init__(text)
        self.hresult = hresult


class _Guid(ctypes.Structure):
    _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]


class _Value(ctypes.Union):
    _fields_ = [("llVal", ctypes.c_longlong), ("ullVal", ctypes.c_ulonglong), ("lVal", ctypes.c_long), ("ulVal", ctypes.c_ulong),
                ("iVal", ctypes.c_short), ("uiVal", ctypes.c_ushort), ("cVal", ctypes.c_byte), ("bVal", ctypes.c_ubyte),
                ("fltVal", ctypes.c_float), ("dblVal", ctypes.c_double), ("pointer", ctypes.c_void_p),
                ("pair", ctypes.c_void_p * 2)]   # the widest member Windows has (a record): two pointers


class _Variant(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("value", _Value)]


class _DispParams(ctypes.Structure):
    _fields_ = [("rgvarg", ctypes.POINTER(_Variant)), ("rgdispidNamedArgs", ctypes.POINTER(ctypes.c_long)),
                ("cArgs", ctypes.c_uint), ("cNamedArgs", ctypes.c_uint)]


class _ExcepInfo(ctypes.Structure):
    _fields_ = [("wCode", ctypes.c_ushort), ("wReserved", ctypes.c_ushort), ("bstrSource", ctypes.c_void_p),
                ("bstrDescription", ctypes.c_void_p), ("bstrHelpFile", ctypes.c_void_p), ("dwHelpContext", ctypes.c_ulong),
                ("pvReserved", ctypes.c_void_p), ("pfnDeferredFillIn", ctypes.c_void_p), ("scode", ctypes.c_long)]


class _TypeAttr(ctypes.Structure):   # the start of TYPEATTR: as far as the count of functions
    _fields_ = [("guid", _Guid), ("lcid", ctypes.c_ulong), ("dwReserved", ctypes.c_ulong), ("memidConstructor", ctypes.c_long),
                ("memidDestructor", ctypes.c_long), ("lpstrSchema", ctypes.c_void_p), ("cbSizeInstance", ctypes.c_ulong),
                ("typekind", ctypes.c_int), ("cFuncs", ctypes.c_ushort)]


class _TypeDesc(ctypes.Structure):
    _fields_ = [("u", ctypes.c_void_p), ("vt", ctypes.c_ushort)]


class _ParamDesc(ctypes.Structure):
    _fields_ = [("pparamdescex", ctypes.c_void_p), ("wParamFlags", ctypes.c_ushort)]


class _ElemDesc(ctypes.Structure):
    _fields_ = [("tdesc", _TypeDesc), ("paramdesc", _ParamDesc)]


class _FuncDesc(ctypes.Structure):   # the start of FUNCDESC: as far as the counts of parameters
    _fields_ = [("memid", ctypes.c_long), ("lprgscode", ctypes.c_void_p), ("lprgelemdescParam", ctypes.POINTER(_ElemDesc)),
                ("funckind", ctypes.c_int), ("invkind", ctypes.c_int), ("callconv", ctypes.c_int),
                ("cParams", ctypes.c_short), ("cParamsOpt", ctypes.c_short)]


def _guid(text: str) -> _Guid:
    digits = text.strip("{}").replace("-", "")
    guid = _Guid(int(digits[:8], 16), int(digits[8:12], 16), int(digits[12:16], 16))
    for i in range(8):
        guid.d[i] = int(digits[16 + 2 * i:18 + 2 * i], 16)
    return guid


_IID_NULL = _Guid()
_IID_DISPATCH = _guid("{00020400-0000-0000-C000-000000000046}")
_IID_ENUM_VARIANT = _guid("{00020404-0000-0000-C000-000000000046}")
_API: dict = {}
_API_LOCK = threading.Lock()
_THREAD = threading.local()
_MEMBERS: dict[bytes, dict] = {}   # an interface's id -> what each of its members is (see _members)


def _api() -> dict:
    """Windows' own libraries for this, loaded at the first use, each function with its argument types set:
    a pointer passed as a plain number would lose its upper half on a 64-bit PC."""
    with _API_LOCK:
        if _API:
            return _API
        ole32, oleaut32 = ctypes.WinDLL("ole32"), ctypes.WinDLL("oleaut32")
        void, pointer, long, ulong, uint = ctypes.c_void_p, ctypes.POINTER, ctypes.c_long, ctypes.c_ulong, ctypes.c_uint
        for library, name, restype, argtypes in (
                (ole32, "CoInitializeEx", long, [void, ulong]),
                (ole32, "CLSIDFromProgID", long, [ctypes.c_wchar_p, pointer(_Guid)]),
                (ole32, "CoCreateInstance", long, [pointer(_Guid), void, ulong, pointer(_Guid), pointer(void)]),
                (oleaut32, "GetActiveObject", long, [pointer(_Guid), void, pointer(void)]),
                (oleaut32, "SysAllocStringLen", void, [void, uint]),
                (oleaut32, "SysFreeString", None, [void]),
                (oleaut32, "SysStringLen", uint, [void]),
                (oleaut32, "VariantClear", long, [pointer(_Variant)]),
                (oleaut32, "SafeArrayCreateVector", void, [ctypes.c_ushort, long, ulong]),
                (oleaut32, "SafeArrayPutElement", long, [void, pointer(long), void]),
                (oleaut32, "SafeArrayGetElement", long, [void, pointer(long), void]),
                (oleaut32, "SafeArrayGetDim", uint, [void]),
                (oleaut32, "SafeArrayGetLBound", long, [void, uint, pointer(long)]),
                (oleaut32, "SafeArrayGetUBound", long, [void, uint, pointer(long)]),
                (oleaut32, "SafeArrayGetVartype", long, [void, pointer(ctypes.c_ushort)])):
            function = getattr(library, name)
            function.restype, function.argtypes = restype, argtypes
            _API[name] = function
        return _API


def _on_this_thread() -> None:
    """Every thread that touches another program's objects has to tell Windows so, once."""
    if not getattr(_THREAD, "ready", False):
        _api()["CoInitializeEx"](None, 2)   # 2: an apartment of its own. Already set up, either way, is fine
        _THREAD.ready = True


def _method(pointer, index: int, *argtypes):
    """A method of a COM object, by its place in the object's table. Returns Windows' result code."""
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    function = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(table[index])
    return lambda *args: function(pointer, *args)


def _add_ref(pointer) -> None:
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[1])(pointer)


def _release(pointer) -> None:
    if pointer:
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(pointer)


def _query(pointer, iid: _Guid):
    """The object's other interface, as a pointer the caller releases, or None when it has none such."""
    out = ctypes.c_void_p()
    code = _method(pointer, 0, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(iid), ctypes.byref(out))
    return out.value if code == _S_OK and out.value else None


def _windows_words(hresult: int) -> str:
    plain = f"error 0x{hresult & 0xFFFFFFFF:08X}"
    try:
        words = ctypes.FormatError(hresult).strip()
    except Exception:
        return plain
    return words if words and words != "<no description>" else plain


def _take_text(bstr) -> str:
    """A string Windows handed over, which is then given back."""
    if not bstr:
        return ""
    try:
        return ctypes.wstring_at(bstr, _api()["SysStringLen"](bstr))
    finally:
        _api()["SysFreeString"](bstr)


def _to_date(days: float) -> datetime:
    """Windows' date number (days since 30 December 1899, the time of day as the fraction) as a datetime with no
    time zone: the clock time the other program meant. Rounded to the second, as Windows itself reads the number."""
    whole = int(days)
    part = abs(days - whole)   # before day zero the fraction still counts forward
    return _OLE_DAY_ZERO + timedelta(days=whole, seconds=round(part * 86_400))


def _from_date(when: datetime) -> float:
    if when.tzinfo is not None:
        when = when.astimezone().replace(tzinfo=None)
    return (when - _OLE_DAY_ZERO) / timedelta(days=1)


_PLAIN = {_VT_I2: "iVal", _VT_I4: "lVal", _VT_R4: "fltVal", _VT_R8: "dblVal", _VT_I1: "cVal", _VT_UI1: "bVal",
          _VT_UI2: "uiVal", _VT_UI4: "ulVal", _VT_I8: "llVal", _VT_UI8: "ullVal", _VT_INT: "lVal", _VT_UINT: "ulVal"}
_SIZES = {_VT_I2: ctypes.c_short, _VT_I4: ctypes.c_long, _VT_R4: ctypes.c_float, _VT_R8: ctypes.c_double, _VT_CY: ctypes.c_longlong,
          _VT_DATE: ctypes.c_double, _VT_BOOL: ctypes.c_short, _VT_I1: ctypes.c_byte, _VT_UI1: ctypes.c_ubyte, _VT_UI2: ctypes.c_ushort,
          _VT_UI4: ctypes.c_ulong, _VT_I8: ctypes.c_longlong, _VT_UI8: ctypes.c_ulonglong, _VT_INT: ctypes.c_long,
          _VT_UINT: ctypes.c_ulong, _VT_ERROR: ctypes.c_long}


def _from_variant(variant: _Variant):
    """The Python value of what another program handed over. The variant is the caller's to clear afterwards:
    a string is copied, and an object gets a count of its own."""
    kind = variant.vt
    if kind & _VT_BYREF:
        target, kind = variant.value.pointer, kind & ~_VT_BYREF
        if not target:
            return None
        if kind == _VT_VARIANT:
            return _from_variant(ctypes.cast(target, ctypes.POINTER(_Variant)).contents)
        inner = _Variant()
        inner.vt = kind
        size = ctypes.sizeof(ctypes.c_void_p) if kind in (_VT_BSTR, _VT_DISPATCH, _VT_UNKNOWN) or kind & _VT_ARRAY else \
            ctypes.sizeof(_SIZES.get(kind, ctypes.c_void_p))
        ctypes.memmove(ctypes.byref(inner.value), target, size)
        return _from_variant(inner)
    if kind & _VT_ARRAY:
        return _from_array(variant.value.pointer)
    if kind in _PLAIN:
        return getattr(variant.value, _PLAIN[kind])
    if kind == _VT_BOOL:
        return variant.value.iVal != 0
    if kind == _VT_BSTR:
        pointer = variant.value.pointer
        return ctypes.wstring_at(pointer, _api()["SysStringLen"](pointer)) if pointer else ""
    if kind == _VT_DATE:
        return _to_date(variant.value.dblVal)
    if kind == _VT_CY:
        return variant.value.llVal / 10000
    if kind == _VT_DISPATCH:
        pointer = variant.value.pointer
        if not pointer:
            return None
        _add_ref(pointer)
        return _Object(pointer)
    if kind == _VT_UNKNOWN:
        pointer = variant.value.pointer
        other = _query(pointer, _IID_DISPATCH) if pointer else None
        return _Object(other) if other else None
    return None   # empty, null, an error code standing for "nothing here", and kinds Eustace has no use for


def _from_array(array) -> tuple:
    """A SAFEARRAY as a tuple; one of two dimensions as a tuple of rows."""
    api = _api()
    if not array:
        return ()
    element = ctypes.c_ushort()
    if api["SafeArrayGetVartype"](array, ctypes.byref(element)) != _S_OK:
        return ()
    bounds = []
    for dimension in range(1, api["SafeArrayGetDim"](array) + 1):
        low, high = ctypes.c_long(), ctypes.c_long()
        api["SafeArrayGetLBound"](array, dimension, ctypes.byref(low))
        api["SafeArrayGetUBound"](array, dimension, ctypes.byref(high))
        bounds.append((low.value, high.value))

    def at(*index):
        where = (ctypes.c_long * len(index))(*index)
        holder = _Variant()
        if element.value == _VT_VARIANT:
            code = api["SafeArrayGetElement"](array, where, ctypes.byref(holder))
        else:
            holder.vt = element.value
            code = api["SafeArrayGetElement"](array, where, ctypes.byref(holder.value))
        if code != _S_OK:
            return None
        try:
            return _from_variant(holder)
        finally:
            api["VariantClear"](ctypes.byref(holder))
    if len(bounds) == 1:
        return tuple(at(i) for i in range(bounds[0][0], bounds[0][1] + 1))
    if len(bounds) == 2:
        return tuple(tuple(at(i, j) for j in range(bounds[1][0], bounds[1][1] + 1)) for i in range(bounds[0][0], bounds[0][1] + 1))
    return ()


def _to_variant(value, variant: _Variant) -> None:
    """Fills a variant with a Python value. The caller clears it, which frees the string or lets go of the object."""
    api = _api()
    if value is None:
        variant.vt = _VT_NULL
    elif isinstance(value, bool):
        variant.vt, variant.value.iVal = _VT_BOOL, -1 if value else 0
    elif isinstance(value, int):
        if -2**31 <= value < 2**31:
            variant.vt, variant.value.lVal = _VT_I4, value
        else:
            variant.vt, variant.value.llVal = _VT_I8, value
    elif isinstance(value, float):
        variant.vt, variant.value.dblVal = _VT_R8, value
    elif isinstance(value, str):
        units = value.encode("utf-16-le", "surrogatepass")   # counted in Windows' units: some characters take two
        text = api["SysAllocStringLen"](None, len(units) // 2)
        if not text:
            raise MemoryError("Windows could not make a string")
        ctypes.memmove(text, units, len(units))
        variant.vt, variant.value.pointer = _VT_BSTR, text
    elif isinstance(value, datetime):
        variant.vt, variant.value.dblVal = _VT_DATE, _from_date(value)
    elif isinstance(value, _Object):
        _add_ref(value._pointer)
        variant.vt, variant.value.pointer = _VT_DISPATCH, value._pointer
    elif isinstance(value, (list, tuple)):
        array = api["SafeArrayCreateVector"](_VT_VARIANT, 0, len(value))
        if not array:
            raise MemoryError("Windows could not make an array")
        variant.vt, variant.value.pointer = _VT_ARRAY | _VT_VARIANT, array
        for i, item in enumerate(value):
            holder = _Variant()
            try:
                _to_variant(item, holder)
                code = api["SafeArrayPutElement"](array, ctypes.byref(ctypes.c_long(i)), ctypes.byref(holder))   # copies it
            finally:
                api["VariantClear"](ctypes.byref(holder))
            if code != _S_OK:
                raise ComError(code, _windows_words(code))
    else:
        raise TypeError(f"a {type(value).__name__} cannot be handed to another program")


def _members(pointer) -> dict:
    """What the object says each of its members is: id -> [ways it can be used (method 1, read 2, set 4, set to an
    object 8), how many arguments a read needs at least]. {} when the object does not say. Asked once for each
    kind of object. It decides whether "x.Name" reads a property or names a method to call, with no guessing."""
    info = ctypes.c_void_p()
    if _method(pointer, 4, ctypes.c_uint, ctypes.c_ulong, ctypes.POINTER(ctypes.c_void_p))(0, _LOCALE_USER_DEFAULT, ctypes.byref(info)) != _S_OK \
            or not info.value:
        return {}
    try:
        attr = ctypes.c_void_p()
        if _method(info.value, 3, ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(attr)) != _S_OK or not attr.value:
            return {}
        try:
            about = ctypes.cast(attr, ctypes.POINTER(_TypeAttr)).contents
            key, count, kind = bytes(about.guid), about.cFuncs, about.typekind
        finally:
            _method(info.value, 19, ctypes.c_void_p)(attr)
        if kind != _TKIND_DISPATCH:   # any other description counts arguments another way
            return {}
        if key in _MEMBERS:
            return _MEMBERS[key]
        members: dict = {}
        for i in range(count):
            desc = ctypes.c_void_p()
            if _method(info.value, 5, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(i, ctypes.byref(desc)) != _S_OK or not desc.value:
                continue
            try:
                function = ctypes.cast(desc, ctypes.POINTER(_FuncDesc)).contents
                entry = members.setdefault(function.memid, [0, 0])
                entry[0] |= function.invkind
                if function.invkind == _DISPATCH_GET:
                    entry[1] = sum(1 for p in range(function.cParams)
                                   if not function.lprgelemdescParam[p].paramdesc.wParamFlags & _PARAMFLAG_FOPT)
            finally:
                _method(info.value, 20, ctypes.c_void_p)(desc)
        if any(guid for guid in key):
            _MEMBERS[key] = members
        return members
    finally:
        _release(info.value)


class _Method:
    """A method of an object, waiting to be called."""

    def __init__(self, owner, member: int, name: str):
        self._owner, self._member, self._name = owner, member, name

    def __call__(self, *args):
        return self._owner._invoke(self._member, _DISPATCH_METHOD | _DISPATCH_GET, args)

    def __repr__(self) -> str:
        return f"<method {self._name}>"


class _Object:
    """Another program's object (an IDispatch pointer, which this object holds one count of). Attributes are the
    object's own properties and methods, found by name when they are used."""

    def __init__(self, pointer):
        object.__setattr__(self, "_pointer", pointer)
        object.__setattr__(self, "_ids", {})
        object.__setattr__(self, "_about", None)

    def __del__(self):
        try:
            pointer = self.__dict__.get("_pointer")
            if pointer:
                object.__setattr__(self, "_pointer", None)
                _release(pointer)
        except Exception:
            pass

    def __repr__(self) -> str:
        return "<object of another program>"

    def _id(self, name: str) -> int:
        """The object's number for one of its members. AttributeError when it has no such member."""
        if name in self._ids:
            return self._ids[name]
        text, member = ctypes.c_wchar_p(name), ctypes.c_long()
        code = _method(self._pointer, 5, ctypes.POINTER(_Guid), ctypes.POINTER(ctypes.c_wchar_p), ctypes.c_uint, ctypes.c_ulong,
                       ctypes.POINTER(ctypes.c_long))(ctypes.byref(_IID_NULL), ctypes.byref(text), 1, _LOCALE_USER_DEFAULT, ctypes.byref(member))
        if code != _S_OK:
            raise AttributeError(name if code == _DISP_E_UNKNOWNNAME else f"{name} ({_windows_words(code)})")
        self._ids[name] = member.value
        return member.value

    def _kinds(self) -> dict:
        if self._about is None:
            try:
                object.__setattr__(self, "_about", _members(self._pointer))
            except Exception:
                object.__setattr__(self, "_about", {})
        return self._about

    def _invoke(self, member: int, flags: int, args=(), raw: bool = False):
        """Reads, sets or calls a member. The arguments go in back to front, as Windows wants them. ComError with
        the other program's own words when it refuses."""
        api = _api()
        count = len(args)
        values = (_Variant * max(count, 1))()
        result, problem, bad_argument = _Variant(), _ExcepInfo(), ctypes.c_uint()
        try:
            for i, arg in enumerate(reversed(args)):
                _to_variant(arg, values[i])
            params = _DispParams(values if count else None, None, count, 0)
            setting = flags & (_DISPATCH_PUT | _DISPATCH_PUTREF)
            if setting:
                named = ctypes.c_long(_DISPID_PUT)
                params.rgdispidNamedArgs, params.cNamedArgs = ctypes.pointer(named), 1
            code = _method(self._pointer, 6, ctypes.c_long, ctypes.POINTER(_Guid), ctypes.c_ulong, ctypes.c_ushort,
                           ctypes.POINTER(_DispParams), ctypes.POINTER(_Variant), ctypes.POINTER(_ExcepInfo), ctypes.POINTER(ctypes.c_uint))(
                member, ctypes.byref(_IID_NULL), _LOCALE_USER_DEFAULT, flags, ctypes.byref(params),
                None if setting else ctypes.byref(result), ctypes.byref(problem), ctypes.byref(bad_argument))
            if code == _DISP_E_EXCEPTION:
                if problem.pfnDeferredFillIn:
                    ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.POINTER(_ExcepInfo))(problem.pfnDeferredFillIn)(ctypes.byref(problem))
                source, said = _take_text(problem.bstrSource), _take_text(problem.bstrDescription).strip()
                _take_text(problem.bstrHelpFile)
                inner = problem.scode or problem.wCode or code
                why = _windows_words(inner) if problem.scode or not problem.wCode else f"its error {problem.wCode}"
                raise ComError(inner, said or f"{source or 'The other program'} refused ({why})")
            if code != _S_OK:
                raise ComError(code, _windows_words(code))
            if raw:
                kept, result = result, _Variant()   # the caller clears it
                return kept
            return _from_variant(result)
        finally:
            for i in range(count):
                api["VariantClear"](ctypes.byref(values[i]))
            api["VariantClear"](ctypes.byref(result))

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        member = self._id(name)
        about = self._kinds().get(member)
        if about is not None:
            if about[0] & _DISPATCH_GET and about[1] == 0:
                return self._invoke(member, _DISPATCH_GET)
            return _Method(self, member, name)
        try:   # the object does not say what its members are: a read that is refused as a read is a method
            return self._invoke(member, _DISPATCH_GET)
        except ComError as e:
            if e.hresult in (_DISP_E_MEMBERNOTFOUND, _DISP_E_BADPARAMCOUNT, _DISP_E_PARAMNOTOPTIONAL):
                return _Method(self, member, name)
            raise

    def __setattr__(self, name: str, value) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        member = self._id(name)
        ways = (self._kinds().get(member) or [0])[0]
        by_reference = ways & _DISPATCH_PUTREF and (isinstance(value, _Object) or not ways & _DISPATCH_PUT)
        first, second = (_DISPATCH_PUTREF, _DISPATCH_PUT) if by_reference else (_DISPATCH_PUT, _DISPATCH_PUTREF)
        try:
            self._invoke(member, first, (value,))
        except ComError as e:   # an object that takes another object only the other way
            if e.hresult != _DISP_E_MEMBERNOTFOUND or not isinstance(value, _Object):
                raise
            self._invoke(member, second, (value,))

    def __call__(self, *args):
        """collection("name"): the object's default member."""
        return self._invoke(_DISPID_VALUE, _DISPATCH_METHOD | _DISPATCH_GET, args)

    def __getitem__(self, index):
        return self(*index) if isinstance(index, tuple) else self(index)

    def __len__(self) -> int:
        return int(self.Count)

    def __bool__(self) -> bool:
        return True   # an object is there, whatever it counts

    def __iter__(self):
        """Walks a collection with the collection's own enumerator."""
        api = _api()
        first = self._invoke(_DISPID_NEWENUM, _DISPATCH_METHOD | _DISPATCH_GET, raw=True)
        try:
            walker = _query(first.value.pointer, _IID_ENUM_VARIANT) if first.vt in (_VT_UNKNOWN, _VT_DISPATCH) and first.value.pointer else None
        finally:
            api["VariantClear"](ctypes.byref(first))
        if not walker:
            raise TypeError("this object cannot be walked")
        try:
            following = _method(walker, 3, ctypes.c_ulong, ctypes.POINTER(_Variant), ctypes.POINTER(ctypes.c_ulong))
            while True:
                item, fetched = _Variant(), ctypes.c_ulong()
                if following(1, ctypes.byref(item), ctypes.byref(fetched)) != _S_OK or not fetched.value:
                    return
                try:
                    value = _from_variant(item)
                finally:
                    api["VariantClear"](ctypes.byref(item))
                yield value
        finally:
            _release(walker)


def _class_id(program: str) -> _Guid:
    class_id = _Guid()
    code = _api()["CLSIDFromProgID"](program, ctypes.byref(class_id))
    if code != _S_OK:
        raise ComError(code, f"{program} is not installed on this PC ({_windows_words(code)})")
    return class_id


def _create(program: str, where: int) -> _Object:
    _on_this_thread()
    class_id, pointer = _class_id(program), ctypes.c_void_p()
    code = _api()["CoCreateInstance"](ctypes.byref(class_id), None, where, ctypes.byref(_IID_DISPATCH), ctypes.byref(pointer))
    if code != _S_OK or not pointer.value:
        raise ComError(code, f"{program} could not be reached ({_windows_words(code)})")
    return _Object(pointer.value)


class _BuiltIn:
    """What Eustace uses of win32com.client, under the names it has there."""

    @staticmethod
    def Dispatch(program: str) -> _Object:
        """The program's object: the running program's where the program shares one (Outlook), else a new one."""
        return _create(program, _CLSCTX_INPROC_SERVER | _CLSCTX_LOCAL_SERVER | _CLSCTX_REMOTE_SERVER)

    @staticmethod
    def DispatchEx(program: str) -> _Object:
        """As pywin32 has it: the same request, which a program like Word answers with a copy of its own."""
        return _create(program, _CLSCTX_INPROC_SERVER | _CLSCTX_LOCAL_SERVER | _CLSCTX_REMOTE_SERVER)

    @staticmethod
    def GetActiveObject(program: str) -> _Object:
        """The program's object when the program is running. Never starts it; ComError when it is not running."""
        _on_this_thread()
        class_id, unknown = _class_id(program), ctypes.c_void_p()
        code = _api()["GetActiveObject"](ctypes.byref(class_id), None, ctypes.byref(unknown))
        if code != _S_OK or not unknown.value:
            raise ComError(code, f"{program} is not running ({_windows_words(code)})")
        try:
            pointer = _query(unknown.value, _IID_DISPATCH)
        finally:
            _release(unknown.value)
        if not pointer:
            raise ComError(-2147467262, f"{program} cannot be driven by another program")
        return _Object(pointer)


BUILT_IN = _BuiltIn()


def _forced() -> bool:
    return os.environ.get("EUSTACE_COM", "").strip().lower() == "builtin"


def _pywin32(module: str, feature: str):
    """A module of pywin32, or None when this PC will not load it (or EUSTACE_COM=builtin says not to use it)."""
    if _forced():
        return None
    try:
        return toolset.files._need(module, feature)
    except toolset.files.ToolUnavailable:
        return None


def client(feature: str):
    """Something with Dispatch, DispatchEx and GetActiveObject: win32com.client where it loads, else the built-in
    one. ToolUnavailable, in pywin32's own words, only where neither can work (not Windows)."""
    if os.name != "nt":
        return toolset.files._need("win32com.client", feature)
    module = _pywin32("win32com.client", feature)
    return module if module is not None else BUILT_IN


def co_initialize() -> None:
    """For a thread other than the first that is about to use Outlook's or Word's objects."""
    module = _pywin32("pythoncom", "Outlook support")
    if module is not None:
        module.CoInitialize()
    elif os.name == "nt":
        _on_this_thread()


def default_printer() -> str:
    """The name of this account's default printer, or "" when there is none."""
    module = _pywin32("win32print", "Saving emails as PDF")
    if module is not None:
        return str(module.GetDefaultPrinter() or "")
    if os.name != "nt":
        raise toolset.files.ToolUnavailable("The default printer cannot be read on this machine (it needs Windows)")
    spooler = ctypes.WinDLL("winspool.drv")
    spooler.GetDefaultPrinterW.argtypes, spooler.GetDefaultPrinterW.restype = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)], ctypes.c_int
    size = ctypes.c_ulong(0)
    spooler.GetDefaultPrinterW(None, ctypes.byref(size))   # asks how long the name is
    if not size.value:
        return ""
    name = ctypes.create_unicode_buffer(size.value)
    return name.value if spooler.GetDefaultPrinterW(name, ctypes.byref(size)) else ""
