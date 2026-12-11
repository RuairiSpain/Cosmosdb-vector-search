from searchbench.acl.sddl import parse_mask, read_principals

SDDL = ("O:S-1-5-21-1-2-3-500G:S-1-5-21-1-2-3-513D:AI"
        "(A;;FA;;;SY)(A;;FA;;;BA)"
        "(D;;FR;;;S-1-5-21-1-2-3-1105)"
        "(A;OICIID;0x1200a9;;;S-1-5-21-1-2-3-2201)"
        "(A;OICIIO;FA;;;CO)"
        "(A;ID;0x100116;;;S-1-5-21-1-2-3-3001)")


def test_masks():
    assert parse_mask("FA") & 0x1
    assert parse_mask("0x1200a9") & 0x1
    assert parse_mask("GR") & 0x80000000
    assert not parse_mask("0x100116") & 0x1   # write-only, no read


def test_read_principals():
    allow, deny, flags = read_principals(SDDL)
    assert "S-1-5-21-1-2-3-2201" in allow       # inherited read & execute
    assert "S-1-5-18" in allow                   # SY expanded
    assert "S-1-3-0" not in allow                # inherit-only ACE skipped
    assert "S-1-5-21-1-2-3-3001" not in allow    # write-only ACE does not grant read
    assert deny == {"S-1-5-21-1-2-3-1105"}
    assert not flags


def test_inherited_deny_flag():
    sddl = "D:(A;;FA;;;S-1-5-21-9-9-9-1)(D;ID;FA;;;S-1-5-21-9-9-9-2)"
    _, deny, flags = read_principals(sddl)
    assert deny == {"S-1-5-21-9-9-9-2"}
    assert "inherited_deny_with_explicit_allow" in flags
