import bcrypt

from oabench.deploy import principal_id, users_file
from oabench.generate import generate


def test_users_file(tmp_path):
    data = tmp_path / "c"
    generate(42, "1k", data)
    password = users_file(data, tmp_path / "run", "secret-pw")
    text = (tmp_path / "run/users.yml").read_text()
    assert (tmp_path / "run/admin.secret").stat().st_mode & 0o777 == 0o600
    assert password not in text
    assert principal_id("group", "contractors") in text
    # Nested groups are flat: a team member also lists its department group and all-staff.
    block = text.split(f'id: "{principal_id("user", "bram.hart")}"')[1].split("  - id:")[0]
    assert '"all-staff"' in block and '"dept-finance"' in block
    hashed = block.split('"{bcrypt}')[1].split('"')[0]
    assert bcrypt.checkpw(b"secret-pw", hashed.encode())


def test_up_refuses_volumes_of_another_run(tmp_path, monkeypatch):
    import pytest

    from oabench import deploy

    class Done:
        stdout = ""
        returncode = 0

    monkeypatch.setattr(deploy, "_compose", lambda *a, **k: Done())
    monkeypatch.setattr(deploy, "volume_owners", lambda: {"mongodb-data": "/elsewhere/run-a"})
    with pytest.raises(RuntimeError, match="another run"):
        deploy.up(tmp_path / "c", tmp_path / "run-b", "defaults", 8090, "pw")
