"""Add a property the game gained in a patch to a class in an uncompressed .usmap (format v4).

    python usmap_add_prop.py in.usmap out.usmap BP_Weapon_Hun_ChaosBlade_C bDebugGhostFireCount Bool

Patch 1.0304629 added bDebugGhostFireCount to BP_Weapon_Hun_ChaosBlade_C; with the old mappings UAssetGUI writes
the class defaults one property index off and the game crashes when the weapon is equipped.
"""
import struct
import sys

TYPES = {"Byte": 0, "Bool": 1, "Int": 2, "Float": 3, "Object": 4, "Name": 5}


def parse(buf):
    """-> (names, struct offsets {name: (offset of numProps, offset after the struct)}, offset after structs)."""
    o = 0
    def u(fmt):
        nonlocal o
        v = struct.unpack_from(fmt, buf, o)[0]
        o += struct.calcsize(fmt)
        return v
    names = []
    for _ in range(u("<I")):
        n = u("<H")
        names.append(buf[o:o + n].decode("utf-8")); o += n
    for _ in range(u("<I")):  # enums
        u("<I")
        for _ in range(u("<H")):
            u("<q"); u("<I")
    def prop():
        t = u("<B")
        if t == 26: prop(); u("<I")          # EnumProperty: inner + enum name
        elif t == 9: u("<I")                 # StructProperty: struct name
        elif t in (8, 25, 28): prop()        # Array, Set, Optional
        elif t == 24: prop(); prop()         # Map
    structs = {}
    for _ in range(u("<I")):
        name = names[u("<I")]; u("<I")
        at = o
        u("<H")
        for _ in range(u("<H")):
            u("<H"); u("<B"); u("<I"); prop()
        structs[name] = (at, o)
    return names, structs, o


def add(data, cls, prop, ptype):
    names, structs, _ = parse(data)
    assert prop not in names, f"{prop} is already in the mappings"
    at, end = structs[cls]
    num, ser = struct.unpack_from("<HH", data, at)
    assert num == ser, "the class has non-serialized gaps; index math below assumes none"
    out = bytearray(data)
    out[end:end] = struct.pack("<HBIB", num, 1, len(names), TYPES[ptype])  # index, array size, name, type
    struct.pack_into("<HH", out, at, num + 1, ser + 1)
    # names are referenced by index: the new one goes last, so no other reference moves
    pos = 4 + sum(2 + len(n.encode("utf-8")) for n in names)
    enc = prop.encode("utf-8")
    out[pos:pos] = struct.pack("<H", len(enc)) + enc
    struct.pack_into("<I", out, 0, len(names) + 1)
    return bytes(out)


def main(src, dst, cls, prop, ptype):
    raw = open(src, "rb").read()
    magic, ver, versioned, comp, csize, dsize = struct.unpack_from("<HBiBII", raw, 0)
    assert (magic, ver, versioned, comp) == (0x30C4, 4, 0, 0) and csize == dsize, "only uncompressed v4 without versioning"
    head, data = raw[:16], raw[16:16 + csize]
    new = add(data, cls, prop, ptype)
    names, structs, _ = parse(new)  # self-check: still parses, the class has the property last
    assert names[-1] == prop and struct.unpack_from("<H", new, structs[cls][0])[0] == struct.unpack_from("<H", data, parse(data)[1][cls][0])[0] + 1
    out = head[:8] + struct.pack("<II", len(new), len(new)) + new + raw[16 + csize:]
    open(dst, "wb").write(out)
    print(f"{cls}: +{prop} ({ptype}), {len(raw)} -> {len(out)} bytes")


if __name__ == "__main__":
    main(*sys.argv[1:6])
