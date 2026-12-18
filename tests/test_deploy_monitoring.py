"""Local-only regression checks for deployment monitoring and persistence."""

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import pytest

from deploy.orchestrator import DeploymentOrchestration, OrchestrationRegistry, OrchestrationState
from deploy.recipe import parse_deployment_config, parse_recipe
from deploy.recording import DeploymentVideoRecorder
from deploy.store import DeploymentConfigStore, RecipeStore
from deploy import transport
from private_paths import private_file


@pytest.fixture
def recipe():
    path = Path(__file__).resolve().parents[1] / "config/deployment/recipe.example.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def session(tmp_path, recipe):
    return DeploymentOrchestration(parse_recipe(recipe), tmp_path, runner_factory=lambda *_: None)


def test_compact_snapshot_never_copies_discarded_rows_or_images(session):
    class Skipped:
        def __deepcopy__(self, memo):
            pytest.fail("payload should have been omitted before copying")

    session.model_io = {"input": {"cameras": [{"key": "head", "dataUrl": Skipped()}]}}
    session.live_preview = {"cameras": [Skipped()]}
    session.trajectory_history = {
        key: [{"tNs": 1}, Skipped(), {"tNs": 3}] for key in ("planned", "state", "executed")
    }
    compact = session.snapshot(include_preview=False, include_model_images=False, trajectory_max_points=1)
    assert compact["modelIo"]["input"]["cameras"] == [{"key": "head"}]
    assert compact["livePreview"] is None
    for points in compact["trajectoryHistory"].values():
        assert points == [{"tNs": 1}, {"tNs": 3}]


@pytest.mark.parametrize("limit", [None, 360])
def test_numeric_vectors_and_custom_trajectory_metadata_are_detached(session, limit):
    history = {
        "names": ["joint"],
        "state": [{"values": [0.125], "tNs": 123}],
        "planned": [{"values": [1.0], "source": {"step": 2}}],
    }
    session.trajectory_history = history
    view = session.snapshot(trajectory_max_points=limit)["trajectoryHistory"]
    assert view == history
    view["state"][0]["values"].clear()
    view["planned"][0]["source"].clear()
    view["names"].clear()
    assert history["state"][0]["values"] == [0.125]
    assert history["planned"][0]["source"] == {"step": 2}
    assert history["names"] == ["joint"]


def test_snapshots_are_independent_of_internal_mutations(session):
    session.steps.append({"status": "running"})
    session._record("probe", details={"checks": ["ok"]})
    session.live_preview = {"cameras": [{"key": "head", "dataUrl": "abc"}]}
    session.model_io = {"output": {"action": {"chunk": [[0.5]]}}}
    session.trajectory_history = {"state": [{"values": [1]}]}
    saved = session.snapshot()
    session.steps[-1]["status"] = "passed"
    assert saved["steps"][-1]["status"] == "running"
    saved["events"][-1]["details"]["checks"].clear()
    saved["modelIo"]["output"]["action"]["chunk"][0].clear()
    saved["trajectoryHistory"]["state"][0]["values"].clear()
    saved["livePreview"]["cameras"].clear()
    session.live_preview_snapshot()["livePreview"]["cameras"].clear()
    assert session.events[-1]["details"]["checks"] == ["ok"]
    assert session.model_io["output"]["action"]["chunk"] == [[0.5]]
    assert session.trajectory_history["state"][0]["values"] == [1]
    assert session.live_preview["cameras"][0]["dataUrl"] == "abc"


def test_status_uses_last_line_and_preserves_unicode_prompts(session):
    payload = {"status": "ready", "modelIo": {"input": {"prompt": "取出\u2028蓝色方块"}}}
    line = json.dumps(payload, ensure_ascii=False)
    session._ingest_python_adapter_status("banner\r\n" + line + "\r\n \n")
    assert session.model_io == payload["modelIo"]
    previous = session.client_runtime
    for invalid in ("", "null", "[]", '{"status":"old"}\n{'):
        session._ingest_python_adapter_status(invalid)
        assert session.client_runtime is previous


def test_projection_allows_next_observation_without_mixing_frames(session, monkeypatch):
    import deploy.orchestrator as orchestrator

    entered, release = threading.Event(), threading.Event()
    project = orchestrator.trajectory_snapshot

    def publish(t):
        session._ingest_python_adapter_status(json.dumps({
            "modelIo": {"capturedMonotonicNs": t},
            "trajectoryHistory": {"state": [{"tNs": t}]},
            "updatedMonotonicNs": t,
        }))

    def slow_projection(*args):
        entered.set()
        release.wait(5)
        return project(*args)

    publish(1)
    monkeypatch.setattr(orchestrator, "trajectory_snapshot", slow_projection)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(session.snapshot)
        try:
            assert entered.wait(2)
            pool.submit(publish, 2).result(timeout=2)
        finally:
            release.set()
    for expected, view in enumerate((first.result(), session.snapshot()), start=1):
        assert view["modelIo"]["capturedMonotonicNs"] == expected
        assert view["trajectoryHistory"]["state"][0]["tNs"] == expected
        assert view["clientRuntime"]["updatedMonotonicNs"] == expected


def test_registry_listing_does_not_block_lookup(tmp_path, recipe, monkeypatch):
    registry = OrchestrationRegistry(tmp_path)
    item = registry.create(recipe)
    entered, release = threading.Event(), threading.Event()

    def busy_snapshot(**kwargs):
        entered.set()
        release.wait(5)
        return {"orchestrationId": item.id}

    monkeypatch.setattr(item, "snapshot", busy_snapshot)
    with ThreadPoolExecutor(max_workers=2) as pool:
        listing = pool.submit(registry.list)
        try:
            assert entered.wait(2)
            assert pool.submit(registry.get, item.id).result(timeout=2) is item
        finally:
            release.set()
        assert listing.result() == [{"orchestrationId": item.id}]


def test_rejected_session_has_no_run_history(tmp_path, recipe):
    registry = OrchestrationRegistry(tmp_path)
    item = registry.create(recipe)
    with pytest.raises(ValueError, match="已有活动编排"):
        registry.create(recipe)
    assert list(tmp_path.glob("*/runs/*.jsonl")) == [item._record_path]


def test_restoring_second_robot_uses_its_config_id_instead_of_recipe_name(tmp_path, recipe):
    registry = OrchestrationRegistry(tmp_path)
    first = registry.create(recipe, robot_config_id="robot-a", model_config_id="policy")
    first.state = OrchestrationState.STOPPED
    second = registry.create(recipe, robot_config_id="robot-b", model_config_id="policy")
    restored, = registry.list(active_only=True)
    assert restored["orchestrationId"] == second.id
    assert restored["robotConfigId"] == "robot-b"
    assert restored["modelConfigId"] == "policy"
    assert registry.get(second.id).snapshot()["robotConfigId"] == "robot-b"
    assert first.snapshot()["robotConfigId"] == "robot-a"


def test_active_listing_skips_history_but_keeps_faults_with_running_services(tmp_path, recipe, monkeypatch):
    registry = OrchestrationRegistry(tmp_path)
    old = registry.create(recipe)
    old.state = OrchestrationState.STOPPED
    current = registry.create(recipe)
    assert [s["orchestrationId"] for s in registry.list()] == [old.id, current.id]
    monkeypatch.setattr(old, "snapshot", lambda **kwargs: pytest.fail("unnecessary historical snapshot"))
    assert [s["orchestrationId"] for s in registry.list(active_only=True)] == [current.id]
    current.state = OrchestrationState.FAULT
    current.components["client"]["active"] = True
    assert [s["orchestrationId"] for s in registry.list(active_only=True)] == [current.id]
    current.components["client"]["active"] = False
    assert registry.list(active_only=True) == []


def test_stalled_encoder_with_full_queue_respects_stop_timeout(tmp_path, monkeypatch):
    recorder = DeploymentVideoRecorder(
        tmp_path, deployment_id="robot", orchestration_id="session", segment=1, frame_rate=8,
    )
    release = threading.Event()
    monkeypatch.setattr(recorder, "_run", lambda: release.wait(5))
    recorder.start()
    try:
        for index in range(4):
            recorder.submit({"capturedMonotonicNs": index})
        assert recorder.snapshot()["droppedFrames"] == 1
        stop = threading.Thread(target=recorder.stop, kwargs={"timeout_s": 0.01}, daemon=True)
        stop.start()
        stop.join(timeout=2)
        assert not stop.is_alive()
        assert recorder.snapshot()["status"] == "error"
    finally:
        release.set()
        recorder._thread.join(timeout=2)


def test_store_validates_once_per_operation_and_does_not_cache_changes(tmp_path, recipe):
    store = RecipeStore(tmp_path)
    with patch("deploy.store.parse_recipe", wraps=parse_recipe) as validate:
        saved = store.save(recipe)
        assert validate.call_count == 1
        assert store.list() == [saved]
        assert validate.call_count == 2
    (tmp_path / f"{saved['deploymentId']}.json").write_text("{", encoding="utf-8")
    assert not store.list()[0]["valid"]


def test_project_discovery_stops_at_first_match_and_respects_priority(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    model = {
        "kind": "model", "config_id": "policy", "entrypoint": "policy:Policy", "checkpoint": "/path",
        "host": {"connection": "local", "address": "127.0.0.1", "user": "test"},
    }
    (project / "0.json").write_text(json.dumps({**model, "config_id": "other"}), encoding="utf-8")
    for filename, name in (("a", "first"), ("b", "duplicate")):
        (project / f"{filename}.json").write_text(json.dumps({**model, "name": name}), encoding="utf-8")
    store = DeploymentConfigStore(tmp_path / "cache", "model", discovery_roots=[project])
    with patch("deploy.store.parse_deployment_config", wraps=parse_deployment_config) as validate:
        assert store.get_discovered("policy")["name"] == "first"
        assert validate.call_count == 1
    assert [item["name"] for item in store.list_discovered()] == ["other", "first"]
    (project / "a.json").write_text("{", encoding="utf-8")
    assert store.get_discovered("policy")["name"] == "duplicate"


def test_windows_transport_rejects_incompatible_targets_before_start(tmp_path, recipe, monkeypatch):
    monkeypatch.setattr(transport, "_WINDOWS", True)
    monkeypatch.setattr(threading.Thread, "start", lambda *_: pytest.fail("unexpected launch"))
    registry = OrchestrationRegistry(tmp_path)
    rejected = registry.create(recipe)
    with pytest.raises(ValueError, match="SSH 密钥"):
        rejected.start()
    assert registry.list(active_only=True) == []

    # A remote model can remain loaded for offline evaluation even when a
    # local Linux-only robot configuration cannot run on this machine.
    recipe["hosts"]["robot"] = {"connection": "local", "user": "local", "address": "localhost"}
    recipe["hosts"]["model"]["auth"] = {"type": "key", "identity_file": str(tmp_path / "test.key")}
    item = registry.create(recipe)
    item.state = OrchestrationState.MODEL_READY
    item.components["model"]["active"] = True
    with pytest.raises(ValueError, match="Linux/systemd"):
        item.connect_robot()
    assert item.state == OrchestrationState.MODEL_READY
    assert item.components["model"]["active"]
    recipe["hosts"]["model"] = recipe["hosts"]["robot"]
    with pytest.raises(ValueError, match="Linux/systemd"):
        item.switch_model(recipe)
    assert item.state == OrchestrationState.MODEL_READY


def test_windows_ssh_key_transport_quotes_paths_without_posix_helpers(tmp_path, recipe, monkeypatch):
    monkeypatch.setattr(transport, "_WINDOWS", True)
    identity = tmp_path / "fake identity"
    identity.write_text("test fixture", encoding="utf-8")
    model = recipe["hosts"]["model"]
    model["auth"] = {"type": "key", "identity_file": str(identity)}
    model["host_key_policy"] = "strict"
    runner = transport.RecipeSshRunner(
        parse_recipe(recipe).hosts["model"], tmp_path / "known hosts", tmp_path / "askpass",
    )
    with patch.object(transport.subprocess, "run") as run:
        run.return_value = transport.subprocess.CompletedProcess([], 0, b"ok", b"")
        result = runner.run(["python3", "-c", "print(1)"])
    args = run.call_args.args[0]
    assert result.stdout == "ok"
    assert args[0] == "ssh.exe"
    assert "ControlMaster=auto" not in args
    assert "BatchMode=yes" in args and "StrictHostKeyChecking=yes" in args
    assert f'UserKnownHostsFile="{runner.known_hosts.as_posix()}"' in args
    assert args[args.index("-i") + 1] == str(identity)
    assert args[-1] == "python3 -c 'print(1)'"
    if os.name == "nt":
        assert run.call_args.kwargs["creationflags"] == transport.subprocess.CREATE_NO_WINDOW


def test_private_file_refuses_hardlinked_config(tmp_path):
    original = tmp_path / "original"
    original.write_text("fixture", encoding="utf-8")
    linked = tmp_path / "linked"
    linked.hardlink_to(original)
    with pytest.raises(PermissionError):
        private_file(linked)


@pytest.mark.parametrize("deployment_id", [".", ".."])
def test_session_data_cannot_use_parent_directory(tmp_path, recipe, deployment_id):
    with pytest.raises(ValueError, match="deployment_id"):
        OrchestrationRegistry(tmp_path).create({**recipe, "deployment_id": deployment_id})
