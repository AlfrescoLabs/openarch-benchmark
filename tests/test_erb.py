from oabench.acl import Ace
from oabench.erb import ALL, ascii_text, header_people, person_key, read_directory, slug, _folder_access


def test_ascii_text():
    assert ascii_text("caf\u00e9 \u2014 \u201cok\u201d \u2026 \u2264 5") == 'cafe - "ok" ... <= 5'
    assert ascii_text("\u4e2d") == ""


def test_person_key_matches_mailbox_folders():
    assert person_key("Grace O'Connor") == "grace_oconnor"
    assert person_key("Connor O\u2019Brien") == "connor_obrien"


def test_slug():
    assert slug("Customer Success & Support") == "customer-success-support"
    assert slug("Applied ML / Research") == "applied-ml-research"


def test_header_people_plain_and_escaped():
    plain = "From: Elaine Park <e@b.com>\nTo: Marcus Lin <m@r.ai>\nCc: procurement@b.com\nDate: x"
    assert header_people(plain) == {"elaine_park", "marcus_lin"}
    escaped = ("['From: Marissa Cole <m@r.ai>\\nTo: Alice Chen <a@o.com>, x@y.com\\nDate: x', "
               "'From: Neha Kapoor <n@r.ai>\\nTo: Marissa Cole <m@r.ai>']")
    assert header_people(escaped) == {"marissa_cole", "alice_chen", "neha_kapoor"}
    assert header_people("Hi. From: the team, thanks") == set()


def test_read_directory(tmp_path):
    p = tmp_path / "d.yaml"
    p.write_text('departments:\n  Engineering:\n    - name: "Ava Chen"\n      title: "CTO"\n'
                 '  Customer Success & Support:\n    - name: "Bo Li"\n')
    assert read_directory(p) == [{"name": "Ava Chen", "department": "Engineering"},
                                 {"name": "Bo Li", "department": "Customer Success & Support"}]


def _principals(keys):
    return [Ace("group:all-staff" if k == "all-staff" else f"group:dept-{k}", "allow") for k in keys]


def test_folder_access_rules():
    groups = {"dept-engineering": ["user:ava.chen"], "dept-sales": ["user:bo.li"]}
    users = ["ava.chen", "bo.li"]
    keys = {"ava_chen": "ava.chen"}
    fa = lambda path: _folder_access(path, _principals, keys, groups, 1, users)
    assert fa("/gmail") == ([], False)
    assert fa("/gmail/ava_chen") == ([Ace("user:ava.chen", "allow")], False)
    assert fa("/gmail/unknown_person") == ([], False)
    assert fa("/hubspot")[0] == _principals(("sales", "marketing", "customer-success-support"))
    assert fa("/jira") == (_principals(ALL), False)
    assert fa("/jira/internal-support") == (_principals(ALL), False)  # not in the table: all-staff
    assert fa("/confluence/eng-sre/sub") == ([], True)
    assert fa("/google_drive/users") == ([], False)
    assert fa("/google_drive/shared_drives") == ([], True)
    assert fa("/google_drive/shared_drives/finance-and-legal")[0] == _principals(("finance", "legal"))
    aces, inherit = fa("/slack/finance")
    assert aces == [Ace("group:slack-finance", "allow")] and not inherit
    assert "group:dept-finance" in groups["slack-finance"]


def test_names_fit_the_engine_limit():
    import json
    from pathlib import Path
    p = Path("data/erb-10k-s42/tree/documents.jsonl")
    if not p.exists():
        return
    names = {}
    for line in p.open():
        d = json.loads(line)
        assert len(d["name"]) <= 100 and "/" not in d["name"] and d["name"] == d["name"].strip()
        assert (d["parent"], d["name"]) not in names
        names[(d["parent"], d["name"])] = d["id"]
