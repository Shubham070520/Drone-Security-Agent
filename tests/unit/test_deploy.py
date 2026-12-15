"""Deployment files: secrets stay out of the image, and the container is set up safely."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_secrets_and_local_data_never_enter_the_image() -> None:
    ignored = (ROOT / ".dockerignore").read_text(encoding="utf-8").split()
    for pattern in (".env", "*.db", "data/", ".venv/", ".git/", "web/node_modules/"):
        assert pattern in ignored, pattern
    assert "!.env.example" in ignored  # the example (no secrets) may go in


def test_entrypoint_drops_root_and_ignores_client_proxy_headers() -> None:
    script = (ROOT / "docker" / "entrypoint.sh").read_bytes()
    assert b"\r\n" not in script  # LF only: a CRLF script fails inside the container
    text = script.decode()
    assert "setpriv --reuid=app" in text  # never serves as root
    assert "--no-proxy-headers" in text  # EC-API-09: no client-writable address headers
    assert '--port "${PORT:-8000}"' in text  # Railway injects PORT


def test_render_blueprint_keeps_the_key_out_of_the_repo() -> None:
    import yaml

    blueprint = yaml.safe_load((ROOT / "render.yaml").read_text(encoding="utf-8"))
    [service] = blueprint["services"]
    assert (service["type"], service["runtime"], service["plan"]) == ("web", "docker", "free")
    assert service["healthCheckPath"] == "/healthz"
    env = {e["key"]: e for e in service["envVars"]}
    assert env["OPENROUTER_API_KEY"] == {"key": "OPENROUTER_API_KEY", "sync": False}  # no value
    assert "PORT" not in env  # the host injects it
    assert all("sk-or" not in str(e.get("value", "")) for e in env.values())


def test_image_serves_the_dashboard_and_data_on_the_volume() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY --from=web /web/dist ./web/dist" in dockerfile
    assert "DATABASE_PATH=/data/agent.db" in dockerfile
    # Railway refuses Dockerfiles with VOLUME; hosts mount /data themselves.
    assert not any(line.strip().startswith("VOLUME") for line in dockerfile.splitlines())
    assert "COPY scenarios ./scenarios" in dockerfile  # recordings for start-up seeding
