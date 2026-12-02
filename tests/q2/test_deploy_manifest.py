"""Static checks of the container image and the K8s manifest. Docker and a cluster are not needed."""
import re
from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[2] / "deploy" / "q2"
SECRET_WORDS = re.compile(r"SECRET|KEY|TOKEN|PASSWORD|JWT", re.IGNORECASE)


def instructions():
    """(INSTRUCTION, arguments) per Dockerfile line, comments and blank lines dropped."""
    lines = (DEPLOY / "Dockerfile").read_text(encoding="utf-8").splitlines()
    pairs = [line.strip().split(None, 1) for line in lines if line.strip() and not line.strip().startswith("#")]
    return [(pair[0].upper(), pair[1] if len(pair) > 1 else "") for pair in pairs]


def ignored():
    lines = (DEPLOY / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
    return {line.strip().rstrip("/") for line in lines if line.strip() and not line.startswith("#")}


def docs():
    return list(yaml.safe_load_all((DEPLOY / "k8s.yaml").read_text(encoding="utf-8")))


def one(kind):
    found = [d for d in docs() if d["kind"] == kind]
    assert len(found) == 1, f"expected one {kind}, found {len(found)}"
    return found[0]


def container():
    containers = one("Deployment")["spec"]["template"]["spec"]["containers"]
    assert len(containers) == 1
    return containers[0]


def env():
    return {e["name"]: e for e in container()["env"]}


# Dockerfile


def test_runs_as_a_non_root_user():
    users = [args for op, args in instructions() if op == "USER"]
    assert users, "Dockerfile has no USER"
    assert users[-1].split(":")[0] not in {"root", "0"}


def test_no_env_or_arg_carries_a_secret():
    for op, args in instructions():
        if op in {"ENV", "ARG"}:
            assert not SECRET_WORDS.search(args), f"{op} {args}"


def test_copies_q2_source_and_nothing_wider():
    copies = [args for op, args in instructions() if op == "COPY" and "--from=" not in args]
    sources = [src for args in copies for src in args.split()[:-1]]
    assert "src/q2" in sources
    for src in sources:
        assert src not in {".", "src", "tests"} and not src.startswith("tests"), src


@pytest.mark.parametrize("pattern", ["tests", ".venv", ".git"])
def test_dockerignore_keeps_out(pattern):
    assert pattern in ignored()


def test_dockerignore_keeps_seed_in():
    assert not any("seed" in p or p in {"src", "src/q2"} for p in ignored())


def test_cmd_runs_the_app_factory_on_port_8000():
    cmds = [args for op, args in instructions() if op == "CMD"]
    assert len(cmds) == 1
    cmd = cmds[0]
    for part in ['"uvicorn"', '"--factory"', '"q2.api:app_from_env"', '"0.0.0.0"', '"8000"']:
        assert part in cmd, f"{part} missing from CMD {cmd}"


# k8s.yaml


def test_single_replica_with_checkpointer_comment():
    assert one("Deployment")["spec"]["replicas"] == 1
    text = (DEPLOY / "k8s.yaml").read_text(encoding="utf-8")
    assert "Postgres" in text and "SQLite" in text


def test_keys_come_from_the_secret():
    secret_name = one("Secret")["metadata"]["name"]
    for name in ["JWT_SECRET", "GATEWAY_API_KEY"]:
        ref = env()[name]["valueFrom"]["secretKeyRef"]
        assert ref == {"name": secret_name, "key": name}
        assert "value" not in env()[name]


def test_secret_template_holds_placeholders_only():
    data = one("Secret")["stringData"]
    assert set(data) == {"JWT_SECRET", "GATEWAY_API_KEY"}
    for value in data.values():
        assert value.startswith("REPLACE_ME")


def test_production_env():
    assert env()["MODEL"]["value"] == "gateway"
    assert "DEV_LOGIN" not in env()
    for name in ["GATEWAY_BASE_URL", "MODEL_NAME", "DATA_DIR"]:
        assert name in env()


def test_h28_the_model_runs_at_temperature_zero():
    assert env()["MODEL_TEMPERATURE"]["value"] == "0"


def test_no_dev_login_anywhere():
    for name in ["k8s.yaml", "Dockerfile"]:
        assert "DEV_LOGIN" not in (DEPLOY / name).read_text(encoding="utf-8"), name


def test_session_cookie_stays_secure():
    assert "COOKIE_SECURE" not in env()


def test_passwords_come_from_the_seed_in_the_image():
    assert "PASSWORDS_FILE" not in env()
    for name in ["k8s.yaml", "Dockerfile"]:
        assert "scripts/q2_seed_passwords.py" in (DEPLOY / name).read_text(encoding="utf-8"), name


def test_data_dir_is_a_mounted_volume():
    data_dir = env()["DATA_DIR"]["value"]
    mounts = {m["mountPath"]: m["name"] for m in container()["volumeMounts"]}
    assert data_dir in mounts
    volumes = {v["name"]: v for v in one("Deployment")["spec"]["template"]["spec"]["volumes"]}
    claim = volumes[mounts[data_dir]]["persistentVolumeClaim"]["claimName"]
    assert claim == one("PersistentVolumeClaim")["metadata"]["name"]


def test_resources_have_requests_and_limits():
    resources = container()["resources"]
    for side in ["requests", "limits"]:
        assert {"cpu", "memory"} <= set(resources[side])


def test_probes_point_at_different_paths():
    c = container()
    assert c["livenessProbe"]["httpGet"]["path"] == "/healthz"
    assert c["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert c["livenessProbe"]["httpGet"]["port"] == c["readinessProbe"]["httpGet"]["port"] == 8000


def test_pod_runs_as_non_root():
    pod = one("Deployment")["spec"]["template"]["spec"]["securityContext"]
    assert pod["runAsNonRoot"] is True
    assert pod["runAsUser"] != 0
    sc = container()["securityContext"]
    assert sc["allowPrivilegeEscalation"] is False
    assert sc["capabilities"]["drop"] == ["ALL"]


def test_service_selects_the_pods():
    deployment = one("Deployment")
    service = one("Service")
    labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert service["spec"]["selector"].items() <= labels.items()
    assert deployment["spec"]["selector"]["matchLabels"].items() <= labels.items()
    assert service["spec"]["ports"][0]["targetPort"] == 8000
