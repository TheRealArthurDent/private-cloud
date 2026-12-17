"""Paperless' AI suggestions through local-ai's Ollama on deepthought (homelab-security#15).

paperless/docker-compose.ai.yaml adds them to the webserver. The paperless role merges it only on hosts with
paperless_ai_enabled (dungeon): testbench's Paperless has no token and isn't a client of Ollama's proxy. Paperless
uses its "openai-like" backend at /v1, since its "ollama" backend sends no API key, and infrastructure's nginx in front
of Ollama wants the bearer token (infrastructure's secrets role writes it as the Compose secret ollama_api_token).
"""

import re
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


def test_the_ai_file_extends_the_webserver():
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
    assert load(AI)["secrets"][TOKEN] == {"file": f"/etc/docker/paperless/secrets/{TOKEN}"}
    assert TOKEN in webserver()["secrets"]
    assert environment()["PAPERLESS_AI_LLM_API_KEY_FILE"] == f"/run/secrets/{TOKEN}"
    assert "PAPERLESS_AI_LLM_API_KEY" not in environment()
    # Owned by the webserver's user, like the other secrets of the webserver
    assert defaults()["paperless_ai_secrets"][TOKEN] == 1000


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


# paperless-gpt: OCR with local-ai's vision model, for documents tagged paperless-gpt-ocr-auto
GPT_TOKEN = "paperless_gpt_api_token"


def gpt():
    return load(AI)["services"]["paperless-gpt"]


def gpt_environment():
    return gpt()["environment"]


def test_the_ai_file_adds_paperless_gpt():
    assert set(load(AI)["services"]) == {"webserver", "paperless-gpt"}


def test_paperless_gpt_is_pinned_and_from_docker_hub():
    assert re.fullmatch(r"icereed/paperless-gpt:v\d+\.\d+\.\d+", gpt()["image"])


def test_paperless_gpt_is_hardened():
    svc = gpt()
    assert svc["container_name"] == "paperless-gpt"
    assert svc["user"] == "1000:1000"
    assert svc["read_only"] is True
    assert svc["cap_drop"] == ["ALL"]
    assert svc["security_opt"] == ["no-new-privileges:true"]
    assert "ports" not in svc
    assert svc["mem_limit"] and svc["pids_limit"]
    assert svc["logging"] == {"driver": "local"}
    assert svc["restart"] == "unless-stopped"


def test_paperless_gpt_keeps_no_state():
    """Its history and settings stay in tmpfs: what was processed is in Paperless' tags, nothing to back up."""
    svc = gpt()
    assert "volumes" not in svc or all(":ro" in v for v in svc["volumes"])
    for path in ("/tmp", "/app/db", "/app/config", "/app/prompts"):
        assert any(t.startswith(f"{path}:") and "uid=1000" in t for t in svc["tmpfs"]), path


def test_paperless_gpt_listens_only_inside_its_container():
    # It publishes no port and other containers on its networks don't reach its API either
    assert gpt_environment()["LISTEN_INTERFACE"] == "127.0.0.1:8080"
    assert "127.0.0.1:8080" in " ".join(gpt()["healthcheck"]["test"])


def test_paperless_gpt_reaches_paperless_and_ollama_only():
    svc = gpt()
    assert sorted(svc["networks"]) == ["backend", "outbound"]
    # The outbound Pi-hole resolves ollama.deepthought and nothing it doesn't allow
    assert svc["dns"] == load(BASE)["services"]["webserver"]["dns"]
    assert gpt_environment()["PAPERLESS_BASE_URL"] == "http://paperless-webserver:8000"
    # Paperless accepts only the host names it knows
    assert environment()["PAPERLESS_ALLOWED_HOSTS"] == "paperless-webserver"
    assert svc["depends_on"] == {"webserver": {"condition": "service_healthy"}}


def test_paperless_gpt_uses_the_vision_model_of_local_ai():
    env = gpt_environment()
    assert env["OCR_PROVIDER"] == "llm"
    assert env["VISION_LLM_PROVIDER"] == "ollama"
    assert env["LLM_PROVIDER"] == "ollama"
    assert env["VISION_LLM_MODEL"] == env["LLM_MODEL"] == environment()["PAPERLESS_AI_LLM_MODEL"]
    assert env["OLLAMA_HOST"] == "https://ollama.deepthought"
    assert env["OLLAMA_CONTEXT_LENGTH"] == "8192"
    # nginx in front of Ollama waits 600 s
    assert 0 < int(env["OLLAMA_TIMEOUT_SECONDS"]) <= 600


def test_paperless_gpt_reads_every_page():
    # Its OCR text replaces the document's content: a page limit would drop the text of the later pages
    assert gpt_environment()["OCR_LIMIT_PAGES"] == "0"


def test_paperless_gpt_trusts_the_root_ca_of_the_proxy():
    assert HOST_CERTS in gpt()["volumes"]
    assert gpt_environment()["SSL_CERT_FILE"] == CA_BUNDLE
    assert gpt()["labels"]["root-ca.restart-on-change"] == "true"


def test_paperless_gpt_gets_its_tokens_from_compose_secrets():
    """It reads no *_FILE variables: a shell hands the two secrets over as variables, never Compose or an env file."""
    svc = gpt()
    assert sorted(svc["secrets"]) == sorted([TOKEN, GPT_TOKEN])
    assert load(AI)["secrets"][GPT_TOKEN] == {"file": f"/etc/docker/paperless/secrets/{GPT_TOKEN}"}
    for key in ("PAPERLESS_API_TOKEN", "OLLAMA_HEADERS", "OPENAI_API_KEY"):
        assert key not in svc["environment"]
    script = svc["entrypoint"][-1]
    assert svc["entrypoint"][:2] == ["/bin/sh", "-c"]
    assert f"/run/secrets/{GPT_TOKEN}" in script and f"/run/secrets/{TOKEN}" in script
    assert "exec /app/paperless-gpt" in script
    assert defaults()["paperless_ai_secrets"] == {TOKEN: 1000, GPT_TOKEN: 1000}


OCR_PROMPT = ROOT / "paperless" / "paperless-gpt" / "ocr_prompt.tmpl"
THINKING_OFF = "Reasoning effort is set to off."


def test_the_ocr_prompt_switches_thinking_off_in_its_last_line():
    """paperless-gpt's Ollama OCR sends no think field, and Qwen thinks by default: on a full page the thinking uses up
    the 8192 tokens and the text is cut off. The model's chat template reads this sentence; as the prompt's last line
    (after the Tesseract text) it keeps the thinking short. "/no_think" does nothing for this model."""
    lines = OCR_PROMPT.read_text().rstrip("\n").splitlines()
    assert lines[-1] == THINKING_OFF
    text = OCR_PROMPT.read_text()
    assert text.index("{{- end}}") < text.rindex(THINKING_OFF)
    assert "/no_think" not in text


def test_paperless_gpt_reads_the_ocr_prompt_of_the_repo():
    assert "./paperless-gpt/ocr_prompt.tmpl:/app/prompts/ocr_prompt.tmpl:ro" in gpt()["volumes"]
    copy = task("Ensure the OCR prompt of paperless-gpt is present")
    assert copy["when"] == "paperless_ai_enabled | bool"
    module = copy["ansible.builtin.copy"]
    assert module["src"] == "{{ paperless_repo_dir }}/paperless/paperless-gpt/ocr_prompt.tmpl"
    assert module["dest"] == "{{ paperless_compose_dir }}/paperless-gpt/ocr_prompt.tmpl"
    # Read by uid 1000 in the container
    assert module["mode"] == "0644"


def test_paperless_gpt_restarts_for_a_changed_ocr_prompt():
    restart = task("Restart paperless-gpt for a changed OCR prompt")
    module = restart["community.docker.docker_compose_v2"]
    assert module["services"] == ["paperless-gpt"]
    assert module["state"] == "restarted"
    assert module["files"] == "{{ paperless_compose_files }}"
    assert "paperless_gpt_prompt is changed" in restart["when"]
