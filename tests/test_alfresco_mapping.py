from oabench.alfresco import authority, permissions


def test_authorities():
    assert authority("user:aino.aalto") == "aino.aalto"
    assert authority("group:dept-finance") == "GROUP_dept-finance"
    assert authority("EVERYONE") == "GROUP_EVERYONE"


def test_permissions_body():
    row = {"inherit": False, "aces": [{"principal": "group:contractors", "access": "deny"},
                                      {"principal": "user:bram.brink", "access": "allow"}]}
    assert permissions(row) == {
        "isInheritanceEnabled": False,
        "locallySet": [
            {"authorityId": "GROUP_contractors", "name": "Consumer", "accessStatus": "DENIED"},
            {"authorityId": "bram.brink", "name": "Consumer", "accessStatus": "ALLOWED"},
        ],
    }
