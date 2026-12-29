import json

from oabench import ec2


def price_item(usd):
    return json.dumps({"terms": {"OnDemand": {"t": {"priceDimensions": {"d": {"pricePerUnit": {"USD": str(usd)}}}}}}})


def cfg(**kw):
    c = ec2.config()
    c.update(kw)
    return c


def test_plan_cost_from_prices(monkeypatch):
    prices = iter([0.8, 0.4, 0.088])  # bench, load, gp3 per GB-month

    def fake_price(aws, filters):
        return next(prices)
    monkeypatch.setattr(ec2, "_price", fake_price)
    c = cfg(HOURS=10, BENCH_DISK_GB=300, LOAD_DISK_GB=60, AMI="ami-123")
    p = ec2.plan(ec2.Aws("eu-west-1", dry_run=True), c)
    assert p["ami"] == "ami-123"
    assert p["usd_per_hour"] == round(0.8 + 0.4 + 0.088 * 360 / 730, 3)
    assert p["usd_max"] == round((0.8 + 0.4 + 0.088 * 360 / 730) * 10, 2)


def test_price_parses_the_price_list():
    aws = ec2.Aws("eu-west-1", dry_run=True, fake={"pricing get-products": {"PriceList": [price_item(0.9)]}})
    assert ec2._price(aws, {"instanceType": "m7i.4xlarge"}) == 0.9
    assert "us-east-1" in aws.calls[-1]  # the Price List API answers in us-east-1 only


def test_user_data_sets_the_time_limit_first():
    script = ec2.user_data(cfg(HOURS=5))
    lines = script.splitlines()
    assert lines[2].startswith("shutdown -h +300")
    assert "vm.max_map_count=262144" in script and "docker-compose-v2" in script


def test_up_and_down_with_tags_and_terminate_on_shutdown(tmp_path, monkeypatch):
    monkeypatch.setattr(ec2, "_price", lambda aws, f: 1.0)
    fake = {
        "ec2 create-key-pair": {"KeyMaterial": "KEY\n"},
        "ec2 describe-vpcs": {"Vpcs": [{"VpcId": "vpc-1"}]},
        "ec2 create-security-group": {"GroupId": "sg-1"},
        "ec2 run-instances": {"Instances": [{"InstanceId": "i-1"}]},
        "ec2 describe-instances": {"Reservations": [{"Instances": [
            {"InstanceId": "i-1", "PublicIpAddress": "1.2.3.4", "PrivateIpAddress": "10.0.0.5",
             "Placement": {"AvailabilityZone": "eu-west-1a"}}]}]},
    }
    aws = ec2.Aws("eu-west-1", dry_run=True, fake=fake)
    env = tmp_path / "env"
    state = ec2.up(aws, cfg(AMI="ami-9"), env, "t1", ip="5.6.7.8")
    runs = [c for c in aws.calls if c[1:3] == ["ec2", "run-instances"]]
    assert len(runs) == 2
    for c in runs:
        assert c[c.index("--instance-initiated-shutdown-behavior") + 1] == "terminate"
        assert "ResourceType=instance,Tags=[{Key=oabench-env,Value=t1},{Key=Name,Value=oabench-t1-" in " ".join(c)
    ssh_rule = next(c for c in aws.calls if "--port" in c)
    assert ssh_rule[ssh_rule.index("--cidr") + 1] == "5.6.7.8/32"
    assert (env / "ssh-key").stat().st_mode & 0o777 == 0o600
    assert json.loads((env / "ec2.json").read_text())["ami"] == "ami-9"
    assert state["security_group"] == "sg-1"

    aws.calls.clear()
    ec2.down(aws, env)
    names = [" ".join(c[1:3]) for c in aws.calls]
    assert "ec2 terminate-instances" in names
    assert names.index("ec2 terminate-instances") < names.index("ec2 delete-security-group")
    assert "ec2 delete-key-pair" in names
    assert not (env / "ssh-key").exists()


def test_run_script_resumes_and_runs_every_measure():
    s = ec2.run_script("engine-1m-s42", "r1", "10.0.0.5", 16)
    assert "OABENCH_OPENSEARCH=http://10.0.0.5:9200" in s and "DOCKER_HOST=ssh://ubuntu@10.0.0.5" in s
    assert "--resume" in s
    for step in ("check", "search", "speed", "fresh"):
        assert f"step {step} uv run oabench {step}" in s
    assert s.index("step speed") < s.index("step fresh") < s.index(".done")
