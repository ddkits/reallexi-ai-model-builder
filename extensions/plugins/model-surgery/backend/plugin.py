# SPDX-FileCopyrightText: 2026 Reallexi LLC
# SPDX-License-Identifier: Apache-2.0
"""Local-admin community Model Surgery extension routes."""
from __future__ import annotations

import ctypes
import base64
from contextlib import closing
import importlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

MODULE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = MODULE_ROOT.parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
from backend.workstation_paths import mounted_workstation_path

surgery = importlib.import_module("extensions.plugins.model-surgery.backend.surgery")
healing = importlib.import_module("extensions.plugins.model-surgery.backend.healing")
inventory = importlib.import_module("extensions.plugins.model-surgery.backend.inventory")

# The core reloads this entry point for each route, while Python caches its
# dependencies. Refresh changed extension code without restarting other jobs.
_reload_lock = getattr(surgery, "_extension_reload_lock", None)
if _reload_lock is None:
    _reload_lock = surgery._extension_reload_lock = threading.RLock()
with _reload_lock:
    for _module in (importlib.import_module("extensions.plugins.model-surgery.backend.phases"), surgery, healing, inventory):
        _stamp = Path(_module.__file__).stat().st_mtime_ns
        if getattr(_module, "_extension_source_stamp", None) != _stamp:
            importlib.reload(_module)
            _module._extension_source_stamp = _stamp

DATA_ROOT = PROJECT_ROOT / "backend/data"
STORE = DATA_ROOT / "model-surgery"


def shared_model_data_root():
    settings = inventory.metadata(DATA_ROOT / "workstation-library.json")
    shared_path = os.getenv("REALLEXI_SHARED_MODEL_DATA_DIR") or settings.get("shared_model_data_dir")
    if not isinstance(shared_path, str) or not shared_path:
        return None
    shared = Path(shared_path).resolve()
    return shared if shared != DATA_ROOT.resolve() and shared.is_dir() else None


def model_library(directory=None):
    local = inventory.discover(PROJECT_ROOT, DATA_ROOT, STORE, mounted_workstation_path(directory) if directory else None)
    shared = shared_model_data_root()
    if shared is None:
        return local
    common = inventory.discover(
        PROJECT_ROOT, shared, shared / "model-surgery", local_roots=[], hub_roots=[shared / "huggingface/hub"],
    )
    seen = {entry["id"] for entry in local["models"]}
    local["models"].extend(entry for entry in common["models"] if entry["id"] not in seen)
    local["eligible_count"] = sum(entry["eligible"] for entry in local["models"])
    for root in common["roots"]:
        local["roots"].append({**root, "label": f"Shared {root['label'].lower()}"})
    local["warnings"] = list(dict.fromkeys(local["warnings"] + common["warnings"]))
    return local


def job_path(value):
    value = str(value)
    if not re.fullmatch(r"[0-9a-f]{32}", value):
        raise ValueError("Invalid surgery job ID.")
    return STORE / value


def process_alive(pid, marker=None):
    """True while pid runs. With a marker (the run folder name), the process must also
    name it on its command line, so a PID reused after a restart is not mistaken for the worker."""
    if not pid:
        return False
    if marker and os.name != "nt":
        try:
            return marker in Path(f"/proc/{int(pid)}/cmdline").read_bytes().decode("utf-8", "replace")
        except FileNotFoundError:
            return False
        except OSError:
            pass
    if os.name == "nt":
        kernel = ctypes.windll.kernel32
        kernel.OpenProcess.restype = ctypes.c_void_p
        handle = kernel.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            return bool(kernel.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))) and code.value == 259
        finally:
            kernel.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def job_status(directory):
    state = surgery.read_json(directory / "status.json")
    if state["status"] in {"queued", "running"}:
        process_file = directory / "process.json"
        pid = state.get("pid") or (surgery.read_json(process_file).get("pid") if process_file.exists() else None)
        if pid and not process_alive(pid, directory.name):
            # A worker can exit between reading status and probing the PID.
            state = surgery.read_json(directory / "status.json")
            if state["status"] in {"queued", "running"}:
                message = "Worker exited before finishing the run."
                if not preserve_expansion(directory, state, "healing_interrupted", message):
                    state.update(status="failed", stage="interrupted", message=message)
                surgery.write_json(directory / "status.json", state)
    return state


def jobs():
    STORE.mkdir(parents=True, exist_ok=True)
    result = []
    for path in STORE.iterdir():
        if path.is_dir() and re.fullmatch(r"[0-9a-f]{32}", path.name) and (path / "status.json").exists():
            result.append(job_status(path))
    return sorted(result, key=lambda item: item["created_at"], reverse=True)


def parent_stores():
    shared = shared_model_data_root()
    return (STORE, shared / "model-surgery") if shared is not None else (STORE,)


def verified_parent(directory):
    state = inventory.metadata(directory / "status.json")
    output = "expanded" if str(state.get("stage", "")).startswith("healing_") else "model"
    checkpoint, evidence = inventory.training_checkpoint(
        directory.parent, f"{inventory.TRAINING_KEY_PREFIX}{directory.name}:{output}",
    )
    architecture = evidence.get("base_model_type") or inventory.metadata(checkpoint / "config.json").get("model_type")
    return {"id": directory.name, "operation": state["operation"], "created_at": state.get("created_at", 0),
            "model_path": str(checkpoint), "architecture": architecture, "evidence": evidence}


def parent_checkpoints():
    result = {}
    for store in parent_stores():
        for directory in store.glob("*"):
            if directory.name not in result and re.fullmatch(r"[0-9a-f]{32}", directory.name):
                try:
                    result[directory.name] = verified_parent(directory)
                except (OSError, ValueError):
                    continue
    return sorted(result.values(), key=lambda item: item["created_at"], reverse=True)


def selected_parent(value):
    identifier = job_path(value).name
    for store in parent_stores():
        try:
            return verified_parent(store / identifier)
        except (OSError, ValueError):
            continue
    raise ValueError("Choose a completed Model Surgery checkpoint that passed verification.")


def preserve_expansion(directory, state, stage, message):
    expanded = directory / "expanded"
    if not (expanded / "model_surgery.json").is_file():
        return False
    final = directory / "model"
    if (final / "model_surgery.json").is_file():
        state.update(status="completed", stage="completed", message="Expansion and healing completed. Review the comparison before use.",
                     evidence=surgery.read_json(final / "model_surgery.json"), model_path=str(final),
                     expanded_model_path=str(expanded), updated_at=time.time())
        return True
    state.update(status="completed", stage=stage, message=f"{message} The expanded checkpoint is available for healing.",
                 evidence=surgery.read_json(expanded / "model_surgery.json"), model_path=str(expanded), updated_at=time.time())
    return True


def healing_recipe(body):
    return {"train_file": str(body.get("train_file") or "").strip(),
            "eval_file": str(body.get("eval_file") or "").strip(),
            "data_rights_confirmed": body.get("data_rights_confirmed") is True, **healing.options(body)}


def normalize(body):
    operation = body.get("operation") or "expand"
    if operation not in {"expand", "heal", "probe"}:
        raise ValueError("Choose expansion, healing, or a prompt test.")
    if operation == "expand":
        request = {"operation": operation, "source": mounted_workstation_path(str(body.get("source") or "").strip()),
                "revision": str(body.get("revision") or "main").strip(),
                "first": surgery.integer(body.get("first", 0), "First layer", 0),
                "count": surgery.integer(body.get("count", 1), "Block layers"),
                "copies": surgery.integer(body.get("copies", 1), "Additional copies"),
                "initialization": str(body.get("initialization") or "identity")}
        recipe = body.get("healing_recipe")
        if recipe is not None:
            if not isinstance(recipe, dict):
                raise ValueError("Provide the healing recipe before starting automatic healing.")
            request["healing_recipe"] = healing_recipe(recipe)
        return request
    parent = selected_parent(body.get("parent_id"))
    if operation == "probe":
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("Enter a test prompt.")
        mode = body.get("prompt_format", "auto")
        if mode not in ("auto", "raw"):
            raise ValueError("Choose automatic chat formatting or raw completion.")
        return {"operation": operation, "parent_id": parent["id"], "source": parent["model_path"], "prompt_format": mode,
                "prompt": prompt, "max_new_tokens": surgery.integer(body.get("max_new_tokens", 64), "New tokens")}
    return {"operation": operation, "parent_id": parent["id"], "source": parent["model_path"], **healing_recipe(body)}


def expansion_preflight(request, root):
    if request["initialization"] not in {"identity", "copy"}:
        raise ValueError("Choose identity or copied initialization.")
    plan = surgery.inspect(request, root)
    if recipe := request.get("healing_recipe"):
        healing.validate_data(recipe)
        training = healing.preflight({**recipe, "source": request["source"], "revision": plan["revision"]}, root, plan)
        plan["healing"] = training
        plan["blockers"] = list(dict.fromkeys([*plan["blockers"], *training["blockers"]]))
        plan["ready"] = not plan["blockers"]
    return plan


def preflight(body):
    STORE.mkdir(parents=True, exist_ok=True)
    request = normalize(body)
    if request["operation"] == "expand":
        plan = expansion_preflight(request, STORE)
        request["revision"] = plan["revision"]
    elif request["operation"] == "heal":
        plan = healing.preflight(request, STORE, preview=True)
        # Preserve automatic intent and the preferred device in the recipe.
        # The isolated worker chooses again using current free memory.
    else:
        plan = probe_preflight(request, STORE)
    return {"request": request, "plan": plan}


def probe_inputs(tokenizer, request):
    return surgery.prompt_inputs(tokenizer, request["prompt"], request.get("prompt_format", "auto"))


def probe_preflight(request, root):
    config, _ = surgery.configuration(request["source"])
    from transformers import AutoTokenizer
    tokenizer = AutoTokenizer.from_pretrained(request["source"], local_files_only=True, trust_remote_code=False)
    inputs, prompt_format = probe_inputs(tokenizer, request)
    length = inputs["input_ids"].shape[-1]
    if length + request["max_new_tokens"] > config.max_position_embeddings:
        raise ValueError("Prompt plus output exceeds the model context window. Shorten the prompt or output.")
    plan = surgery.prompt_inference_plan(request["source"], root, config, length + request["max_new_tokens"])
    return {**plan, "prompt_format": prompt_format, "prompt_tokens": length}


def refuse_active_training():
    database = DATA_ROOT / "ai_model_builder.db"
    if database.exists():
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            table = connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='training_jobs'").fetchone()
            if table and connection.execute("SELECT 1 FROM training_jobs WHERE status='running' LIMIT 1").fetchone():
                raise ValueError("A core training job is running. Finish or pause it before starting model surgery/healing.")


def create_job(body, check=lambda: None):
    check()
    if any(job["status"] in {"queued", "running"} for job in jobs()):
        raise ValueError("A surgery/healing job is already active. Wait or request cancellation first.")
    refuse_active_training()
    reviewed = preflight(body)
    if not reviewed["plan"]["ready"]:
        raise ValueError(" ".join(reviewed["plan"]["blockers"]))
    check()
    request = reviewed["request"]
    identifier = uuid.uuid4().hex
    directory = job_path(identifier)
    directory.mkdir(exist_ok=False)
    state = {"id": identifier, "operation": request["operation"], "status": "queued", "stage": "queued",
             "created_at": time.time(), "message": "Starting isolated worker", "parent_id": request.get("parent_id"),
             "source": request["source"], "plan": reviewed["plan"]}
    surgery.write_json(directory / "request.json", request)
    surgery.write_json(directory / "status.json", state)
    try:
        with (directory / "worker.log").open("ab") as log:
            process = subprocess.Popen([sys.executable, str(MODULE_ROOT / "worker.py"), str(directory)],
                cwd=str(PROJECT_ROOT), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        surgery.write_json(directory / "process.json", {"pid": process.pid})
        # Hold the Popen object until exit and reap children on POSIX.
        threading.Thread(target=process.wait, name=f"model-surgery-{identifier[:8]}", daemon=True).start()
    except Exception as error:
        state.update(status="failed", message=f"Worker could not start: {error}")
        surgery.write_json(directory / "status.json", state)
        raise
    return state


def save_dataset(body):
    if body.get("upload"):
        return upload_dataset_chunk(body)
    if body.get("split"):
        return split_dataset(body)
    if body.get("split_status"):
        return split_status(body)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Choose a nonempty UTF-8 text or Markdown file.")
    if len(text.encode("utf-8")) > 16 * 1024 * 1024:
        raise ValueError("For files larger than 16 MiB, use a mounted local file path.")
    suffix = str(body.get("suffix", ".txt")).lower()
    if suffix not in healing.DATASET_SUFFIXES:
        raise ValueError("Choose a TXT, Markdown, JSON, or JSONL dataset.")
    directory = STORE / "datasets"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{uuid.uuid4().hex}{suffix}"
    path.write_text(text, encoding="utf-8")
    return {"path": str(path), "bytes": path.stat().st_size}


# Held-out split tasks live on the cached surgery module: this entry point is re-run for every route.
if not hasattr(surgery, "_split_tasks"):
    surgery._split_tasks, surgery._split_tasks_lock = {}, threading.Lock()
SPLITS, SPLITS_LOCK = surgery._split_tasks, surgery._split_tasks_lock


def split_dataset(body):
    """Create a held-out file from one training file in the background; poll with split_status."""
    directory = STORE / "datasets"
    directory.mkdir(parents=True, exist_ok=True)
    source = Path(mounted_workstation_path(str(body.get("split") or "").strip()))
    if not source.is_file() or source.suffix.lower() not in healing.DATASET_SUFFIXES or source.stat().st_size == 0:
        raise ValueError("Choose a nonempty TXT, Markdown, JSON, or JSONL training file to split.")
    fraction = body.get("fraction")
    fraction = None if fraction in (None, "") else float(fraction)
    remove_source = body.get("remove_source") is True and source.parent.resolve() == directory.resolve()
    with SPLITS_LOCK:
        if any(task["status"] == "running" for task in SPLITS.values()):
            raise ValueError("A held-out split is already running. Wait for it to finish.")
        identifier = uuid.uuid4().hex
        task = SPLITS[identifier] = {"split_id": identifier, "status": "running", "bytes": source.stat().st_size,
                                     "started_at": time.time()}

    def work():
        try:
            result = healing.split_dataset(source, directory, fraction=fraction)
            if remove_source:
                source.unlink(missing_ok=True)
                result["source_removed"] = True
            task.update(status="completed", result=result, finished_at=time.time())
        except Exception as problem:  # reported to the UI through split_status
            task.update(status="failed", error=str(problem), finished_at=time.time())

    threading.Thread(target=work, name=f"model-surgery-split-{identifier[:8]}", daemon=True).start()
    return dict(task)


def split_status(body):
    identifier = str(body.get("split_status") or "")
    with SPLITS_LOCK:
        task = SPLITS.get(identifier)
        if task is None:
            raise ValueError("This held-out split is no longer known. The local API may have restarted; start the split again.")
        return dict(task)


def upload_dataset_chunk(body):
    import binascii

    directory = STORE / "datasets"
    directory.mkdir(parents=True, exist_ok=True)
    action = body["upload"]
    if action == "start":
        suffix = str(body.get("suffix", "")).lower()
        if suffix not in healing.DATASET_SUFFIXES:
            raise ValueError("Choose a TXT, Markdown, JSON, or JSONL dataset.")
        size = surgery.integer(body.get("size"), "File size")
        if size > shutil.disk_usage(directory).free:
            raise ValueError("There is not enough free workspace storage for this dataset.")
        identifier = uuid.uuid4().hex
        (directory / f"{identifier}.part").touch(exist_ok=False)
        surgery.write_json(directory / f"{identifier}.upload.json", {"size": size, "suffix": suffix})
        return {"upload_id": identifier, "offset": 0}

    identifier = str(body.get("upload_id", ""))
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("Choose a valid dataset upload.")
    metadata = directory / f"{identifier}.upload.json"
    partial = directory / f"{identifier}.part"
    # Each runtime API import can create a new plugin module. Use the shared
    # worker lock so claims and writes for the same file are serialized.
    from filelock import FileLock
    with FileLock(str(directory / ".dataset-upload.lock"), timeout=12):
        if not metadata.is_file():
            if action == "finish":
                saved = next((path for path in directory.glob(f"{identifier}.*") if path.suffix != ".part"), None)
                if saved is not None:
                    return {"path": str(saved), "bytes": saved.stat().st_size}
            raise ValueError("The dataset upload has expired. Select the file again.")
        spec = surgery.read_json(metadata)
        if action == "cancel":
            partial.unlink(missing_ok=True)
            metadata.unlink()
            return {"cancelled": True}
        offset = partial.stat().st_size
        if action == "chunk":
            requested = surgery.integer(body.get("offset"), "Upload offset", 0)
            encoded = body.get("data")
            if not isinstance(encoded, str) or len(encoded) > 1_400_000:
                raise ValueError("Invalid dataset upload chunk.")
            try:
                data = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error) as error:
                raise ValueError("Invalid dataset upload chunk.") from error
            if data and requested < offset and requested + len(data) == offset:
                with partial.open("rb") as stream:
                    stream.seek(requested)
                    if stream.read(len(data)) == data:
                        return {"offset": offset}
            if not data or requested != offset or offset + len(data) > spec["size"]:
                raise ValueError("Dataset upload is out of order or exceeds the selected file size.")
            with partial.open("ab") as stream:
                stream.write(data)
            return {"offset": offset + len(data)}
        if action == "finish" and offset == spec["size"]:
            path = directory / (identifier + spec["suffix"])
            partial.replace(path)
            metadata.unlink()
            return {"path": str(path), "bytes": offset}
        raise ValueError("The dataset upload has not received the complete file.")


def website_build(body):
    root = STORE / "datasets"
    root.mkdir(parents=True, exist_ok=True)
    for status_file in root.glob("*/dataset-status.json"):
        existing = surgery.read_json(status_file)
        pid_file = status_file.with_name("process.json")
        pid = surgery.read_json(pid_file).get("pid") if pid_file.exists() else None
        if existing.get("status") in {"queued", "running"} and process_alive(pid, status_file.parent.name):
            raise ValueError("A website dataset collection is already active. Refresh its progress first.")
    max_pages = surgery.integer(body.get("max_pages", 500), "Page budget", 2)
    if max_pages > 10000:
        raise ValueError("Use at most 10,000 pages per snapshot; review coverage before collecting more.")
    seeds = body.get("seeds") or []
    if not isinstance(seeds, list) or len(seeds) > 100 or any(not isinstance(seed, str) or len(seed) > 2000 for seed in seeds):
        raise ValueError("Supply at most 100 additional public Reallexi subdomain URLs.")
    auto_train = body.get("auto_train") is True
    recipe = body.get("healing_recipe") or {}
    if not isinstance(recipe, dict):
        raise ValueError("Provide valid healing settings for the dataset.")
    parent_id = recipe.get("parent_id")
    parent = selected_parent(parent_id) if parent_id else None
    if auto_train:
        if recipe.get("data_rights_confirmed") is not True:
            raise ValueError("Confirm source rights and held-out separation before automatic training.")
        if parent is None:
            raise ValueError("Choose a verified checkpoint for automatic healing.")
        recipe = {**healing.options(recipe), "operation": "heal", "parent_id": parent["id"], "data_rights_confirmed": True}
    identifier = uuid.uuid4().hex
    directory = root / identifier
    directory.mkdir()
    state = {"id": identifier, "status": "queued", "message": "Starting public website collection", "created_at": time.time()}
    if parent:
        state["parent_id"] = parent["id"]
        state["parent_name"] = parent["evidence"].get("model_name") or surgery.lexi_name(parent["evidence"]["expanded_parameters"])
    surgery.write_json(directory / "request.json", {"max_pages": max_pages, "seeds": seeds, "auto_train": auto_train, "healing_recipe": recipe})
    surgery.write_json(directory / "dataset-status.json", state)
    try:
        with (directory / "worker.log").open("ab") as log:
            process = subprocess.Popen([sys.executable, str(MODULE_ROOT / "web_dataset.py"), str(directory)],
                                       stdout=log, stderr=log, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        state["pid"] = process.pid
        # Save PID independently so progress written by a fast worker is not overwritten.
        surgery.write_json(directory / "process.json", {"pid": process.pid})
        threading.Thread(target=process.wait, daemon=True).start()
    except Exception as error:
        state.update(status="failed", message=f"Dataset worker could not start: {error}")
        surgery.write_json(directory / "dataset-status.json", state)
        raise
    return state


def website_status(body):
    identifier = str(body.get("id") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", identifier):
        raise ValueError("Invalid website dataset ID.")
    directory = STORE / "datasets" / identifier
    state = surgery.read_json(directory / "dataset-status.json")
    if state["status"] in {"queued", "running"}:
        process = surgery.read_json(directory / "process.json") if (directory / "process.json").exists() else {}
        if process.get("pid") and not process_alive(process["pid"], identifier):
            state = surgery.read_json(directory / "dataset-status.json")
            if state["status"] in {"queued", "running"}:
                state.update(status="failed", message="Dataset worker exited. Start a fresh snapshot; previous datasets are preserved.")
    if body.get("cancel") is True and state["status"] in {"queued", "running"}:
        (directory / "cancel").touch(exist_ok=True)
    if body.get("parent_id"):
        from filelock import FileLock
        parent = selected_parent(body["parent_id"])
        with FileLock(str(directory / ".checkpoint-link.lock"), timeout=12):
            state = surgery.read_json(directory / "dataset-status.json")
            if state["status"] != "completed":
                raise ValueError("Wait for dataset collection to complete before selecting its checkpoint.")
            if state.get("parent_id") and state["parent_id"] != parent["id"]:
                raise ValueError("This dataset is already linked to a different verified checkpoint.")
            state["parent_id"] = parent["id"]
            state["parent_name"] = parent["evidence"].get("model_name") or surgery.lexi_name(parent["evidence"]["expanded_parameters"])
            surgery.write_json(directory / "dataset-status.json", state)
    if body.get("download") is True:
        if state["status"] != "completed":
            raise ValueError("Wait for a completed dataset before downloading.")
        archive = directory / "files/reallexi-knowledge.zip"
        if archive.stat().st_size > 24 * 1024 * 1024:
            raise ValueError("Archive exceeds the browser bridge budget. Copy the saved archive from the backend path shown in the results.")
        return {"filename": f"reallexi-knowledge-{identifier[:8]}.zip", "base64": base64.b64encode(archive.read_bytes()).decode("ascii")}
    return state


def run_api_route(payload, context):
    # Authentication and local-only enforcement are provided by the core route.
    body = payload.get("body") or {}
    route = context.get("unit_id", "").rsplit(".", 1)[-1]
    if route == "hub-base-check":
        from backend.hub_base import job_surgery_publish_source, verify_hub_base_checkpoint

        if (payload.get("auth") or {}).get("role") != "admin":
            raise ValueError("The Hugging Face base check requires local Admin access.")
        if not isinstance(body, dict):
            raise ValueError("Provide a base-check request object.")
        repository = body.get("repository")
        if not isinstance(repository, str) or not 3 <= len(repository.strip()) <= 160:
            raise ValueError("Enter a Hugging Face model repository ID.")
        key = body.get("checkpoint_key")
        job_id = body.get("job_id")
        if isinstance(key, str) and key and job_id is None:
            checkpoint, _ = inventory.training_checkpoint(STORE, key)
        elif type(job_id) is int and job_id > 0 and key is None:
            checkpoint = job_surgery_publish_source(job_id, body.get("artifact_variant", "source"))
        else:
            raise ValueError("Select one verified Model Surgery checkpoint or a completed training job.")
        result = verify_hub_base_checkpoint(checkpoint, repository)
        evidence = inventory.metadata(checkpoint / "model_surgery.json")
        return {**result, "check_only": True, "checkpoint_name": evidence.get("model_name", "Lexi checkpoint")}
    if route == "catalog":
        STORE.mkdir(parents=True, exist_ok=True)
        snapshots = list((STORE / "datasets").glob("*/dataset-status.json"))
        latest = max(snapshots, key=lambda path: path.stat().st_mtime) if snapshots else None
        return {"architectures": sorted(surgery.SUPPORTED), "resources": surgery.resources(STORE),
                "jobs": jobs(), "parent_checkpoints": parent_checkpoints(), "model_library": model_library(),
                "website_dataset": website_status({"id": latest.parent.name}) if latest else None,
                "help_url": "https://github.com/ddkits/reallexi-ai-model-builder/blob/main/docs/MODEL_SURGERY.md"}
    if route in {"models-list", "models-scan"}:
        return model_library(body.get("directory"))
    if route == "jobs-list":
        return {"jobs": jobs(), "parent_checkpoints": parent_checkpoints()}
    if route == "preflight":
        return preflight(body)
    if route == "jobs-create":
        return {"job": create_job(body)}
    if route == "dataset":
        return save_dataset(body)
    if route == "website-build":
        return website_build(body)
    if route == "website-status":
        return website_status(body)
    if route == "cancel":
        directory = job_path(body.get("id"))
        state = job_status(directory)
        if state["status"] in {"queued", "running"}:
            (directory / "cancel").touch(exist_ok=True)
        return {"job": state, "message": "Cancellation is checked between load/save stages and training microsteps. Completed checkpoints remain available."}
    raise ValueError("Unknown Model Surgery route.")
