"""Paperless' AI suggestions through local-ai's Ollama on deepthought (homelab-security#15).

paperless/docker-compose.ai.yaml adds them to the webserver. The paperless role merges it only on hosts with
paperless_ai_enabled (dungeon): testbench's Paperless has no token and isn't a client of Ollama's proxy. Paperless
uses its "openai-like" backend at /v1, since its "ollama" backend sends no API key, and infrastructure's nginx in front
of Ollama wants the bearer token (infrastructure's secrets role writes it as the Compose secret ollama_api_token).
"""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "paperless" / "docker-compose.yaml"
AI = ROOT / "paperless" / "docker-compose.ai.yaml"
ROLE = ROOT / "ansible" / "roles" / "paperless"
INVENTORY = ROOT / "ansible" / "inventory" / "hosts.yaml"

TOKEN = "ollama_api_token"
# The host's system bundle: the public CAs plus the private root CA, which infrastructure's certificate_check role
# adds to the system trust store. Mounted as a directory, so a rebuilt bundle (a new file) shows up after a restart.
HOST_CERTS = "/etc/ssl/certs:/etc/ssl/host-certs:ro"
CA_BUNDLE = "/etc/ssl/host-certs/ca-certificates.crt"


def load(path):
    return yaml.safe_load(path.read_text())


def webserver():
    return load(AI)["services"]["webserver"]


def environment():
    return webserver()["environment"]


def defaults():
    return load(ROLE / "defaults" / "main.yaml")


def tasks():
    return load(ROLE / "tasks" / "main.yaml")


def task(name):
    return next(t for t in tasks() if t.get("name") == name)


def test_the_ai_file_only_extends_the_webserver():
    assert set(load(AI)["services"]) == {"webserver"}
    assert "image" not in webserver()


def test_the_base_stack_has_no_ai():
    base = load(BASE)
    assert not [key for key in base["services"]["webserver"]["environment"] if key.startswith("PAPERLESS_AI")]
    assert TOKEN not in base["secrets"]


def test_paperless_asks_ollama_through_its_proxy_with_the_openai_like_backend():
    env = environment()
    assert env["PAPERLESS_AI_ENABLED"] == "true"
    assert env["PAPERLESS_AI_LLM_BACKEND"] == "openai-like"
    assert env["PAPERLESS_AI_LLM_ENDPOINT"] == "https://ollama.deepthought/v1"
    # The one model of local-ai (its role's ollama_models)
    assert env["PAPERLESS_AI_LLM_MODEL"] == "qwen4-35b-a3b:latest"
    # deepthought is a LAN address; the default allows it today, but must keep doing so
    assert env["PAPERLESS_AI_LLM_ALLOW_INTERNAL_ENDPOINTS"] == "true"


def test_the_prompt_fits_the_context_of_the_modelfile():
    # local-ai's Modelfile sets num_ctx 8192; Paperless cuts the document to fit this size
    assert environment()["PAPERLESS_AI_LLM_CONTEXT_SIZE"] == "8192"


def test_a_cold_start_of_the_model_doesnt_time_out():
    # Loading the model takes seconds, a long document more; nginx waits up to 600 s
    assert 120 < int(environment()["PAPERLESS_AI_LLM_REQUEST_TIMEOUT"]) <= 600


def test_no_embeddings_yet():
    """RAG (chat, similar documents as context) needs an embedding model local-ai doesn't serve yet."""
    assert not [key for key in environment() if "EMBEDDING" in key]


def test_the_token_is_a_compose_secret_of_infrastructure():
    assert load(AI)["secrets"] == {TOKEN: {"file": f"/etc/docker/paperless/secrets/{TOKEN}"}}
    assert TOKEN in webserver()["secrets"]
    assert environment()["PAPERLESS_AI_LLM_API_KEY_FILE"] == f"/run/secrets/{TOKEN}"
    assert "PAPERLESS_AI_LLM_API_KEY" not in environment()
    # Owned by the webserver's user, like the other secrets of the webserver
    assert defaults()["paperless_ai_secrets"] == {TOKEN: 1000}


def test_paperless_trusts_the_root_ca_of_the_proxy():
    assert HOST_CERTS in webserver()["volumes"]
    # httpx (Paperless' AI client) and OpenSSL (IMAP) read it instead of certifi's bundle
    assert environment()["SSL_CERT_FILE"] == CA_BUNDLE
    # infrastructure's certificate_check role restarts it when the root CA changes
    assert webserver()["labels"]["root-ca.restart-on-change"] == "true"


def test_the_ai_file_interpolates_nothing():
    assert "${" not in AI.read_text()


def test_only_dungeon_uses_the_ai():
    assert defaults()["paperless_ai_enabled"] is False
    hosts = load(INVENTORY)["all"]["hosts"]
    assert hosts["dungeon"]["paperless_ai_enabled"] is True
    assert "paperless_ai_enabled" not in hosts["testbench"]


def test_the_role_checks_the_token_only_where_the_ai_is_enabled():
    loop = task("Stat the secret files")["loop"]
    assert "paperless_ai_secrets if paperless_ai_enabled | bool else {}" in loop


def test_the_role_checks_the_ca_bundle_where_the_ai_is_enabled():
    check = task("Ensure the CA bundle with the root CA exists")
    assert check["when"] == "paperless_ai_enabled | bool"
    assert defaults()["paperless_ca_bundle"] == "/etc/ssl/certs/ca-certificates.crt"


def test_the_role_copies_the_ai_file_only_where_it_is_enabled():
    present = task("Ensure the AI compose file is present")
    assert present["when"] == "paperless_ai_enabled | bool"
    copy = present["ansible.builtin.copy"]
    assert copy["src"] == "{{ paperless_repo_dir }}/paperless/docker-compose.ai.yaml"
    assert copy["dest"] == "{{ paperless_compose_dir }}/docker-compose.ai.yaml"
    remove = task("Ensure the AI compose file is absent where the AI is off")
    assert remove["when"] == "not paperless_ai_enabled | bool"


def test_compose_up_merges_the_ai_file_where_it_is_enabled():
    module = task("Ensure the stack is up")["community.docker.docker_compose_v2"]
    assert module["files"] == "{{ paperless_compose_files }}"
    assert defaults()["paperless_compose_files"] == (
        "{{ ['docker-compose.yaml'] + (['docker-compose.ai.yaml'] if paperless_ai_enabled | bool else []) }}"
    )
