"""opencloud/docker-compose.yaml and the opencloud role fit together and with infrastructure's infrastructure."""

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "opencloud" / "docker-compose.yaml"
ROLE = ROOT / "ansible" / "roles" / "opencloud"


def compose():
    return yaml.safe_load(COMPOSE.read_text())


def service():
    return compose()["services"]["opencloud"]


def defaults():
    return yaml.safe_load((ROLE / "defaults" / "main.yaml").read_text())


def compose_up_task():
    tasks = yaml.safe_load((ROLE / "tasks" / "main.yaml").read_text())
    return next(task for task in tasks if task.get("name") == "Ensure the stack is up")


def test_image_is_pinned():
    """Renovate updates the version; a floating tag would change the stack behind Ansible's back."""
    image = service()["image"]
    assert re.fullmatch(r"opencloudeu/opencloud:\d+\.\d+\.\d+", image), image


def test_no_port_is_published():
    """Only infrastructure's nginx reaches OpenCloud, over the network siz; nothing listens on the host."""
    assert "ports" not in service()
    assert service()["networks"] == ["siz"]
    assert compose()["networks"]["siz"] == {"name": "siz", "external": True}


def test_nginx_terminates_tls_and_opencloud_verifies_its_certificate():
    environment = service()["environment"]
    assert environment["PROXY_TLS"] == "false"
    assert environment["PROXY_HTTP_ADDR"] == "0.0.0.0:9200"
    assert environment["OC_INSECURE"] == "false"


def test_the_root_ca_the_role_checks_is_mounted():
    root_ca = defaults()["opencloud_root_ca"]
    assert f"{root_ca}:/etc/ssl/certs/rootCA.pem:ro" in service()["volumes"]


# infrastructure's certificate_check role restarts the containers with this label when it replaces the root CA. A bind
# mount keeps showing the old file, and Go reads the trust store only at start (private-cloud thread on the expired
# root CA, 2026-11-16: every upload failed with 500 until OpenCloud was restarted).
ROOT_CA_RESTART_LABEL = "root-ca.restart-on-change"


def test_opencloud_restarts_when_the_root_ca_changes():
    assert service()["labels"][ROOT_CA_RESTART_LABEL] == "true"


def test_every_variable_comes_from_the_settings_file():
    """Compose interpolates ${VAR} only from settings.env (role); no secret passes through an env file."""
    referenced = set(re.findall(r"\$\{(\w+)\}", COMPOSE.read_text()))
    settings = set(re.findall(r"^(\w+)=", (ROLE / "templates" / "settings.env.j2").read_text(), re.MULTILINE))
    assert referenced == settings
    assert not [p.name for p in (ROOT / "opencloud").iterdir() if p.name.endswith(".example")]
    assert compose_up_task()["community.docker.docker_compose_v2"]["env_files"] == ["{{ opencloud_settings_file }}"]


def test_the_admin_password_is_a_compose_secret_of_infrastructure():
    """infrastructure's secrets role writes it from KeePass, owned by the container user (1000), readable by it only."""
    assert compose()["secrets"] == {"admin_password": {"file": "/etc/docker/opencloud/secrets/admin_password"}}
    assert service()["secrets"] == ["admin_password"]
    assert service()["user"] == "1000:1000"
    assert defaults()["opencloud_admin_password_file"] == "{{ opencloud_dir }}/secrets/admin_password"
    assert defaults()["opencloud_uid"] == 1000


def test_only_opencloud_init_gets_the_admin_password():
    """`opencloud init` reads IDM_ADMIN_PASSWORD on the first start; the server doesn't get it in its environment."""
    assert "IDM_ADMIN_PASSWORD" not in service()["environment"]
    script = service()["command"][-1]
    init, server = script.split("exec ", 1)
    assert 'IDM_ADMIN_PASSWORD="$$(cat /run/secrets/admin_password)" opencloud init' in init
    assert server == "opencloud server"


def test_init_hands_the_password_over_unchanged(tmp_path):
    """The start script in sh, with a stand-in opencloud printing what init and the server get."""
    password = "p$ss `x` 'q' \"d\" \\ #c {{ y }}"
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    (secrets / "admin_password").write_text(password)
    binary = tmp_path / "opencloud"
    binary.write_text('#!/bin/sh\nprintf "%s=%s;" "$1" "${IDM_ADMIN_PASSWORD-unset}"\n')
    binary.chmod(0o755)
    script = service()["command"][-1].replace("$$", "$").replace("/run/secrets/", f"{secrets}/")
    result = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, check=True,
                            env={"PATH": f"{tmp_path}:/usr/bin:/bin"})
    assert result.stdout == f"init={password};server=unset;"


def test_healthcheck_uses_the_proxy_debug_endpoint():
    environment = service()["environment"]
    assert environment["PROXY_DEBUG_ADDR"] == "127.0.0.1:9205"
    assert "http://127.0.0.1:9205/readyz" in service()["healthcheck"]["test"]


def test_compose_up_fails_on_a_container_that_doesnt_come_up():
    module = compose_up_task()["community.docker.docker_compose_v2"]
    assert module["wait"] is True
    assert module["project_name"] == "{{ opencloud_project_name }}"


def test_compose_up_skips_files_check_mode_has_not_written():
    assert "not (ansible_check_mode and (opencloud_compose_file is changed or opencloud_settings is changed))" in (
        compose_up_task()["when"]
    )
