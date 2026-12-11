"""Minimal SDDL (Security Descriptor Definition Language) parser for Azure Files NTFS ACLs.

We only need: which SIDs are *allowed* to read the file and which are *denied* read.
Azure Files stores inherited ACEs on each file's own descriptor, so no tree walk is needed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Access-mask bits that imply the right to read file contents
FILE_READ_DATA = 0x00000001
GENERIC_ALL = 0x10000000
GENERIC_READ = 0x80000000
_READ_BITS = FILE_READ_DATA | GENERIC_ALL | GENERIC_READ

_RIGHTS = {
    "GA": GENERIC_ALL, "GR": GENERIC_READ, "GW": 0x40000000, "GX": 0x20000000,
    "FA": 0x001F01FF, "FR": 0x00120089, "FW": 0x00120116, "FX": 0x001200A0,
    "RC": 0x00020000, "SD": 0x00010000, "WD": 0x00040000, "WO": 0x00080000,
    "CC": 0x1, "DC": 0x2, "LC": 0x4, "SW": 0x8, "RP": 0x10, "WP": 0x20, "DT": 0x40, "LO": 0x80, "CR": 0x100,
    "KA": 0x000F003F, "KR": 0x00020019, "KW": 0x00020006, "KX": 0x00020019,
}

WELL_KNOWN_SIDS = {
    "WD": "S-1-1-0",        # Everyone
    "AU": "S-1-5-11",       # Authenticated Users
    "SY": "S-1-5-18",       # Local System
    "BA": "S-1-5-32-544",   # Builtin Administrators
    "BU": "S-1-5-32-545",   # Builtin Users
    "CO": "S-1-3-0",        # Creator Owner
    "CG": "S-1-3-1",        # Creator Group
    "OW": "S-1-3-4",        # Owner Rights
    "IU": "S-1-5-4",        # Interactive
    "NU": "S-1-5-2",        # Network
    "AN": "S-1-5-7",        # Anonymous
}

_ACE = re.compile(r"\(([^()]*)\)")


@dataclass(frozen=True)
class Ace:
    ace_type: str        # "A" allow, "D" deny, other types are reported but ignored
    flags: str           # e.g. "OICIID"
    mask: int
    sid: str

    @property
    def inherit_only(self) -> bool:
        return "IO" in _two(self.flags)

    @property
    def inherited(self) -> bool:
        return "ID" in _two(self.flags)

    @property
    def grants_read(self) -> bool:
        return bool(self.mask & _READ_BITS)


def _two(s: str) -> list[str]:
    return [s[i:i + 2] for i in range(0, len(s), 2)]


def parse_mask(rights: str) -> int:
    rights = rights.strip()
    if not rights:
        return 0
    if rights.lower().startswith("0x"):
        return int(rights, 16)
    if rights.isdigit():
        return int(rights)
    mask = 0
    for tok in _two(rights.upper()):
        mask |= _RIGHTS.get(tok, 0)
    return mask


def dacl_section(sddl: str) -> str:
    """Return the D: part of an SDDL string (up to the S: SACL section if present)."""
    m = re.search(r"D:(.*?)(?=S:|$)", sddl, flags=re.S)
    return m.group(1) if m else ""


def parse_dacl(sddl: str) -> tuple[str, list[Ace]]:
    dacl = dacl_section(sddl)
    head = dacl.split("(", 1)[0]             # DACL flags: P (protected), AI, AR ...
    aces = []
    for body in _ACE.findall(dacl):
        parts = body.split(";")
        if len(parts) < 6:
            continue
        ace_type, flags, rights, _obj, _inh, sid = parts[:6]
        sid = WELL_KNOWN_SIDS.get(sid.upper(), sid)
        aces.append(Ace(ace_type.upper(), flags.upper(), parse_mask(rights), sid))
    return head, aces


def read_principals(sddl: str) -> tuple[set[str], set[str], set[str]]:
    """Return (allow_sids, deny_sids, flags) for the read right on the object itself."""
    _head, aces = parse_dacl(sddl)
    allow, deny, flags = set(), set(), set()
    explicit_allow = set()
    for ace in aces:
        if ace.inherit_only or not ace.grants_read:
            continue
        if ace.ace_type == "A":
            allow.add(ace.sid)
            if not ace.inherited:
                explicit_allow.add(ace.sid)
        elif ace.ace_type == "D":
            deny.add(ace.sid)
        else:
            flags.add(f"unsupported_ace:{ace.ace_type}")
    # Windows evaluates explicit allow before inherited deny. We stay conservative
    # (deny wins) and flag the case so over-trimming can be measured.
    for ace in aces:
        if ace.ace_type == "D" and ace.inherited and explicit_allow:
            flags.add("inherited_deny_with_explicit_allow")
            break
    return allow, deny, flags
