# SPDX-FileCopyrightText: 2026 Reallexi LLC
# SPDX-License-Identifier: Apache-2.0
"""Bounded-memory raw-text continual pre-training for expanded checkpoints."""
from __future__ import annotations

import gc
import hashlib
import importlib
import json
import math
import shutil
import uuid
from pathlib import Path

surgery = importlib.import_module("extensions.plugins.model-surgery.backend.surgery")
phases = importlib.import_module("extensions.plugins.model-surgery.backend.phases")

DATASET_SUFFIXES = frozenset({".txt", ".md", ".json", ".jsonl", ".ndjson"})
SPLIT_EVAL_LIMIT = 32 * 1024 * 1024


def options(request):
    result = {"steps": surgery.integer(request.get("steps", 100), "Optimizer steps"),
              "sequence_length": surgery.integer(request.get("sequence_length", 256), "Sequence length", 2),
              "accumulation": surgery.integer(request.get("accumulation", 1), "Gradient accumulation"),
              "eval_blocks": surgery.integer(request.get("eval_blocks", 8), "Evaluation blocks")}
    rate = float(request.get("learning_rate", 1e-5))
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("Learning rate must be finite and positive.")
    result.update(learning_rate=rate, train_scope=str(request.get("train_scope") or "inserted"),
                  device=str(request.get("device") or "cpu"), optimizer=str(request.get("optimizer") or "auto"))
    if result["optimizer"] not in {"auto", "adamw", "adamw8bit", "disk_adamw"}:
        raise ValueError("Choose automatic smart phases, standard AdamW, 8-bit state, or disk-backed AdamW.")
    if result["train_scope"] not in {"inserted", "full"}:
        raise ValueError("Train inserted layers or the full model.")
    device = result["device"]
    if device != "cpu" and not (device.startswith("cuda:") and device[5:].isdigit()):
        raise ValueError("Select CPU or a detected CUDA/ROCm device.")
    if result["optimizer"] == "adamw8bit" and device == "cpu":
        raise ValueError("This 8-bit AdamW recipe requires a detected NVIDIA CUDA device. Use standard AdamW on CPU.")
    return result


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def validate_data(request, *, require_rights=True):
    train, evaluation = Path(request["train_file"]), Path(request["eval_file"])
    for path in (train, evaluation):
        if not path.is_file() or path.suffix.lower() not in DATASET_SUFFIXES or path.stat().st_size == 0:
            raise ValueError("Use nonempty UTF-8 TXT, Markdown, JSON, or JSONL files for training and held-out evaluation.")
    if train.resolve() == evaluation.resolve():
        raise ValueError("Use a separate held-out evaluation file.")
    if train.stat().st_size == evaluation.stat().st_size and file_hash(train) == file_hash(evaluation):
        raise ValueError("Training and evaluation files have identical contents. Use genuinely held-out text, "
                         "or create a held-out split from the training file.")
    if require_rights and not request.get("data_rights_confirmed"):
        raise ValueError("Confirm that you have permission to train on the selected text.")
    return train, evaluation


def json_rows(stream, check):
    """Read a JSON array one record at a time. JSONL uses line boundaries."""
    decoder = json.JSONDecoder()
    buffer = ""
    eof = False

    def fill():
        nonlocal buffer, eof
        check()
        chunk = stream.read(65536)
        buffer += chunk
        eof = not chunk

    def peek():
        nonlocal buffer
        buffer = buffer.lstrip()
        while not buffer and not eof:
            fill()
            buffer = buffer.lstrip()
        return buffer[:1]

    def value():
        nonlocal buffer
        peek()
        while True:
            try:
                row, end = decoder.raw_decode(buffer)
            except json.JSONDecodeError:
                if eof:
                    raise ValueError("Invalid JSON. Use a JSON array of text records or a JSONL file.") from None
                fill()
                continue
            # A value ending exactly at the chunk boundary may be an incomplete number.
            if end == len(buffer) and not eof:
                fill()
                continue
            buffer = buffer[end:]
            return row

    wrapped = False
    if peek() == "{":
        buffer = buffer[1:]
        key = value()
        if not isinstance(key, str) or key not in {"data", "records", "examples", "train"} or peek() != ":":
            raise ValueError("Use a top-level JSON array or a data, records, examples, or train array. Use JSONL for individual records.")
        buffer = buffer[1:]
        wrapped = True
    if peek() != "[":
        raise ValueError("Expected a JSON array of training records.")
    buffer = buffer[1:]
    if peek() != "]":
        while True:
            yield value()
            if peek() == "]":
                break
            if peek() != ",":
                raise ValueError("Expected a comma between JSON records.")
            buffer = buffer[1:]
    buffer = buffer[1:]
    if wrapped:
        if peek() != "}":
            raise ValueError("Use a single records array in a JSON wrapper.")
        buffer = buffer[1:]
    if peek():
        raise ValueError("Unexpected content after the JSON array.")


def row_text(row):
    if isinstance(row, str):
        return row
    if not isinstance(row, dict):
        return ""
    for key in ("text", "content", "code"):
        if isinstance(row.get(key), str) and row[key].strip():
            return row[key]
    messages = row.get("messages")
    if isinstance(messages, list):
        return "\n".join(f"{message.get('role') or 'message'}: {message['content']}" for message in messages
                         if isinstance(message, dict) and isinstance(message.get("content"), str))
    fields = ("instruction", "input", "output") if isinstance(row.get("instruction"), str) else ("prompt", "completion", "answer", "response")
    return "\n".join(row[key] for key in fields if isinstance(row.get(key), str) and row[key].strip())


def text_chunks(path, check):
    suffix = Path(path).suffix.lower()
    with Path(path).open(encoding="utf-8-sig") as stream:
        if suffix not in {".json", ".jsonl", ".ndjson"}:
            while text := stream.read(16384):
                check()
                yield text
            return
        rows = json_rows(stream, check) if suffix == ".json" else (json.loads(line) for line in stream if line.strip())
        found = False
        try:
            for row in rows:
                check()
                text = row_text(row)
                if not text.strip():
                    continue
                found = True
                for offset in range(0, len(text), 16384):
                    check()
                    yield text[offset:offset + 16384]
                yield "\n\n"
        except json.JSONDecodeError as error:
            raise ValueError("Invalid JSONL record. Each nonempty line must be valid JSON.") from error
        if not found:
            raise ValueError("The JSON dataset needs text, content, code, messages, instruction/output, or prompt/completion fields.")


def split_records(path, check):
    """Yield (key text, output text) pairs. JSON keeps each record; text keeps each paragraph."""
    suffix = Path(path).suffix.lower()
    with Path(path).open(encoding="utf-8-sig") as stream:
        if suffix in {".jsonl", ".ndjson"}:
            for number, line in enumerate(stream, 1):
                if number % 4096 == 0:
                    check()
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"Invalid JSONL record on line {number}. Each nonempty line must be valid JSON.") from error
                yield row_text(row), line.rstrip("\r\n") + "\n"
        elif suffix == ".json":
            for row in json_rows(stream, check):
                yield row_text(row), json.dumps(row, ensure_ascii=False) + "\n"
        else:
            lines = []
            for number, line in enumerate(stream, 1):
                if number % 4096 == 0:
                    check()
                if line.strip():
                    lines.append(line)
                elif lines:
                    yield "".join(lines), "".join(lines) + "\n"
                    lines = []
            if lines:
                yield "".join(lines), "".join(lines) + "\n"


def split_dataset(source, directory, *, fraction=None, check=lambda: None):
    """Write a deterministic train/held-out split of one dataset.

    Each record or paragraph goes to one side by a hash of its normalized text, so
    exact repeats never land on both sides. Repeats inside the held-out side are
    dropped. The held-out side stays at most SPLIT_EVAL_LIMIT bytes."""
    source = Path(source)
    if not source.is_file() or source.suffix.lower() not in DATASET_SUFFIXES or source.stat().st_size == 0:
        raise ValueError("Choose a nonempty TXT, Markdown, JSON, or JSONL training file to split.")
    size = source.stat().st_size
    if fraction is None:
        fraction = min(0.1, max(0.005, 16 * 1024 * 1024 / size))
    fraction = float(fraction)
    if not 0 < fraction <= 0.5:
        raise ValueError("Use a held-out share above 0 and at most 0.5.")
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if size + SPLIT_EVAL_LIMIT > shutil.disk_usage(directory).free:
        raise ValueError("There is not enough free workspace storage to split this dataset.")
    suffix = ".jsonl" if source.suffix.lower() == ".json" else source.suffix.lower()
    identifier = uuid.uuid4().hex
    paths = {side: directory / f"{identifier}-{side}{suffix}" for side in ("train", "eval")}
    parts = {side: path.with_name(path.name + ".part") for side, path in paths.items()}
    threshold = int(fraction * 2 ** 64)
    held_out = set()
    counts = {"train": 0, "eval": 0, "duplicates_dropped": 0}
    written = {"train": 0, "eval": 0}
    try:
        with parts["train"].open("w", encoding="utf-8", newline="") as train, \
                parts["eval"].open("w", encoding="utf-8", newline="") as evaluation:
            for key, output in split_records(source, check):
                normalized = " ".join(key.split())
                if not normalized:
                    continue
                digest = hashlib.blake2b(normalized.encode("utf-8"), digest_size=16).digest()
                if int.from_bytes(digest[:8], "big") < threshold:
                    if digest in held_out:
                        counts["duplicates_dropped"] += 1
                        continue
                    data = output.encode("utf-8")
                    if written["eval"] + len(data) <= SPLIT_EVAL_LIMIT:
                        held_out.add(digest)
                        evaluation.write(output)
                        written["eval"] += len(data)
                        counts["eval"] += 1
                        continue
                train.write(output)
                written["train"] += len(output.encode("utf-8"))
                counts["train"] += 1
        if not counts["train"] or not counts["eval"]:
            raise ValueError("The training file has too few distinct records or paragraphs to split. "
                             "Add more text or choose a separate held-out file.")
        for side in ("train", "eval"):
            parts[side].replace(paths[side])
    except BaseException:
        for path in (*parts.values(), *paths.values()):
            path.unlink(missing_ok=True)
        raise
    return {"train": {"path": str(paths["train"]), "bytes": paths["train"].stat().st_size, "records": counts["train"]},
            "eval": {"path": str(paths["eval"]), "bytes": paths["eval"].stat().st_size, "records": counts["eval"]},
            "duplicates_dropped": counts["duplicates_dropped"], "fraction": fraction}


def preflight(request, output_root, expansion=None, *, preview=False):
    import torch
    config, _ = surgery.configuration(request["source"], request.get("revision", "main"))
    settings = options(request)
    if settings["sequence_length"] > config.max_position_embeddings:
        raise ValueError("Sequence length exceeds the model context window.")
    evidence = expansion or surgery.read_json(Path(request["source"]) / "model_surgery.json")
    train, evaluation = validate_data(request, require_rights=not preview)
    for dataset in (train, evaluation):
        if dataset.suffix.lower() in {".json", ".jsonl", ".ndjson"}:
            with_chunks = text_chunks(dataset, lambda: None)
            try:
                next(with_chunks)
            finally:
                with_chunks.close()
    total = evidence["expanded_parameters"]
    added = total - evidence["original_parameters"]
    trainable = added if settings["train_scope"] == "inserted" else total
    layers = expansion["expanded_layers"] if expansion else config.num_hidden_layers
    activation = layers * config.hidden_size * settings["sequence_length"] * 64 / surgery.GIB
    capacity = surgery.resources(output_root)
    requested_device = settings["device"]
    free_gb, total_vram_gb = 0.0, 0.0
    if requested_device != 'cpu' and torch.cuda.is_available() and int(requested_device[5:]) < torch.cuda.device_count():
        free, device_total = torch.cuda.mem_get_info(int(requested_device[5:]))
        free_gb, total_vram_gb = free/surgery.GIB, device_total/surgery.GIB
    has_8bit = False
    if requested_device != 'cpu' and getattr(torch.version,'cuda',None):
        try:
            import bitsandbytes as bnb
            has_8bit = hasattr(bnb.optim,'AdamW8bit')
        except (ImportError,OSError,RuntimeError):
            pass
    largest = config.hidden_size*max(config.vocab_size,config.intermediate_size,config.hidden_size)
    dtype = getattr(config, "dtype", None)
    weight_width = 2 if dtype in {torch.float16, torch.bfloat16} else 4
    settings['optimizer'],settings['device'],training_gb = phases.training_strategy(total,trainable,activation,largest,settings['optimizer'],requested_device,float(capacity.get('memory_available_gb') or 0),free_gb,has_8bit,weight_width)
    ram_gb = max(2.5 + largest * weight_width * 2 / surgery.GIB, training_gb if settings["device"] == "cpu" else 0)
    disk_gb = total * weight_width / surgery.GIB * 1.1 + .1
    optimizer_disk_gb = trainable*12/surgery.GIB*1.05 if settings['optimizer']=='disk_adamw' else 0
    blockers = []
    if not request.get("data_rights_confirmed"):
        blockers.append("Confirm permission to use these files before starting healing.")
    if settings["optimizer"] == "adamw8bit":
        try:
            import bitsandbytes as bnb
            if not hasattr(bnb.optim, "AdamW8bit") or not getattr(torch.version, "cuda", None):
                blockers.append("8-bit AdamW needs bitsandbytes and an NVIDIA CUDA-enabled runtime.")
        except (ImportError, OSError, RuntimeError) as error:
            blockers.append(f"8-bit AdamW is unavailable in this runtime: {error}. Update the runtime or select standard AdamW.")
    available_ram = float(capacity.get("memory_available_gb") or 0)
    if ram_gb > available_ram:
        blockers.append(f"Healing needs about {ram_gb:.2f} GiB backend RAM including headroom; {available_ram:.2f} GiB is available of {float(capacity.get('memory_total_gb') or 0):.2f} GiB visible to this runtime. Windows host RAM and GPU memory are separate; Docker/WSL may expose less than installed RAM.")
    combined_disk_gb = disk_gb + optimizer_disk_gb + (disk_gb if expansion else 0)
    if combined_disk_gb > capacity["disk_free_gb"]:
        blockers.append(f"Checkpoints and phased optimizer workspace need at least {combined_disk_gb:.2f} GiB free disk space.")
    if settings["device"] != "cpu":
        index = int(settings["device"][5:])
        if not torch.cuda.is_available() or index >= torch.cuda.device_count():
            blockers.append("The selected accelerator is unavailable in this runtime.")
        else:
            free, _ = torch.cuda.mem_get_info(index)
            if training_gb > free / surgery.GIB * .85:
                blockers.append(f"Selected execution needs about {training_gb:.2f} GiB GPU memory including working buffers; {free_gb:.2f} GiB is free of {total_vram_gb:.2f} GiB total. Host RAM is separate. Automatic smart phases can try disk-backed state or CPU execution while preserving scope.")
    return {"ready": not blockers, "blockers": blockers, "options": settings, "trainable_parameters": trainable,
            "estimated_ram_gb": round(ram_gb, 3), "ram_headroom_included": True, "estimated_training_gb": round(training_gb, 3),
            "estimated_disk_gb": round(combined_disk_gb - optimizer_disk_gb, 3), "resources": capacity,
            "optimizer_disk_gb": round(optimizer_disk_gb,3), "available_accelerator_gb": round(free_gb,3),
            "total_accelerator_gb": round(total_vram_gb,3), "requested_device": requested_device,
            "smart_phases": {"optimizer":settings['optimizer'],"device":settings['device'],"checkpoint_shard_mib":256,"optimizer_buffer_mib":4,"scope_preserved":True},
            "train_bytes": train.stat().st_size, "eval_bytes": evaluation.stat().st_size,
            "note": "Estimates use checkpoint precision and include working buffers and the selected optimizer state. Repeated data passes do not add unique training tokens."}


def text_blocks(path, tokenizer, length, check=lambda: None):
    pending = []
    for text in text_chunks(path, check):
        pending.extend(tokenizer.encode(text, add_special_tokens=False))
        consumed = len(pending) // length * length
        for offset in range(0, consumed, length):
            yield pending[offset:offset + length]
        pending = pending[consumed:]
    if len(pending) >= 2:
        yield pending


def evaluate(model, tokenizer, path, length, batches, device, check):
    import torch
    model.eval()
    total, tokens, seen = 0.0, 0, 0
    with torch.inference_mode():
        for block in text_blocks(path, tokenizer, length, check):
            data = torch.tensor([block], device=device)
            loss = model(input_ids=data, labels=data, use_cache=False).loss
            if not torch.isfinite(loss):
                raise ValueError("Held-out evaluation returned non-finite loss.")
            total += loss.item() * (len(block) - 1)
            tokens += len(block) - 1
            seen += 1
            if seen >= batches:
                break
    if not tokens:
        raise ValueError("The evaluation file must contain at least two tokens.")
    return {"loss": total / tokens, "tokens": tokens, "blocks": seen}


def heal(source, destination, request, check=lambda: None, progress=lambda **kw: None, source_baseline=None):
    import torch
    destination = Path(destination)
    reviewed = preflight(request, destination.parent)
    if not reviewed['ready']:
        raise ValueError(' '.join(reviewed['blockers']))
    settings = reviewed['options']
    if destination.exists():
        raise ValueError("Healing output already exists.")
    train_file, eval_file = request["train_file"], request["eval_file"]
    check()
    progress(stage="preparing_dataset", message="Checking training and held-out dataset files")
    train_hash, eval_hash = file_hash(train_file), file_hash(eval_file)
    if train_hash == eval_hash:
        raise ValueError("Training and evaluation files have identical contents. Use genuinely held-out text.")
    provenance = surgery.read_json(Path(source) / "model_surgery.json")
    provenance.pop("source_evaluation", None)
    if source_baseline:
        if source_baseline["eval_sha256"] != eval_hash:
            raise ValueError("The evaluation file changed after measuring source loss.")
        provenance["source_evaluation"] = source_baseline["evaluation"]
    origin_checks = provenance.get("generation_verification", {}).get("baseline", {})
    original = Path(provenance.get("source") or "")
    if not origin_checks and provenance.get("initialization") == "copy" and original.is_absolute() and original.is_dir():
        progress(stage="evaluating_source", message="Checking prompt generation on the original source")
        config, _ = surgery.configuration(str(original))
        plan = surgery.prompt_inference_plan(original, destination.parent, config, surgery.GENERATION_CHECK_TOKENS)
        if not plan["ready"]:
            raise ValueError(" ".join(plan["blockers"]))
        origin_checks, _ = surgery.run_prompt_inference(
            original, destination.parent, plan["budget"],
            lambda model, tokenizer: surgery.generation_checks(model, tokenizer, check),
            check, progress, stage="evaluating_source",
        )
    progress(stage="loading", message="Loading expanded checkpoint")
    device = torch.device(settings["device"])
    model, tokenizer = surgery.load_model(source, device_map={"": str(device)})
    progress(stage="evaluating", message="Checking prompt generation before healing")
    generation_baseline = surgery.generation_checks(model, tokenizer, check)
    for name, probe in generation_baseline.items():
        original = origin_checks.get(name, {})
        for field in ("visible", "correct"):
            if original.get(field):
                probe[field] = True
    model.config.model_name = surgery.lexi_name(provenance["expanded_parameters"])
    model.config.use_cache = False
    if settings["train_scope"] == "inserted":
        model.requires_grad_(False)
        for index in provenance["inserted_layers"]:
            model.model.layers[index].requires_grad_(True)
    model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    trainable = [p for p in model.parameters() if p.requires_grad]
    if not trainable:
        raise ValueError("No trainable expansion parameters were found.")
    trainable_count = sum(p.numel() for p in trainable)
    progress(stage="evaluating", message="Measuring held-out loss before healing")
    baseline = evaluate(model, tokenizer, eval_file, settings["sequence_length"], settings["eval_blocks"], device, check)
    if settings["optimizer"] == "disk_adamw":
        optimizer = phases.DiskAdamW(trainable,destination.with_name(destination.name+'.optimizer-work'),lr=settings['learning_rate'],check=check)
    elif settings["optimizer"] == "adamw8bit":
        import bitsandbytes as bnb
        optimizer = bnb.optim.AdamW8bit(trainable, lr=settings["learning_rate"], weight_decay=.01)
    else:
        epsilon = 1e-4 if next(iter(trainable)).dtype == torch.float16 else 1e-8
        optimizer = torch.optim.AdamW(trainable, lr=settings["learning_rate"], weight_decay=.01, eps=epsilon)
    optimizer.zero_grad(set_to_none=True)
    blocks = iter(text_blocks(train_file, tokenizer, settings["sequence_length"], check))
    consumed, repeats = 0, 0
    for step in range(settings["steps"]):
        check()
        model.train()
        total_loss = 0.0
        for _ in range(settings["accumulation"]):
            check()
            block = next(blocks, None)
            if block is None:
                repeats += 1
                blocks = iter(text_blocks(train_file, tokenizer, settings["sequence_length"], check))
                block = next(blocks, None)
                if block is None:
                    raise ValueError("The training file must contain at least two tokens.")
            data = torch.tensor([block], device=device)
            loss = model(input_ids=data, labels=data, use_cache=False).loss
            if not torch.isfinite(loss):
                raise ValueError("Training loss became non-finite. Parent checkpoints remain available.")
            total_loss += loss.item()
            (loss / settings["accumulation"]).backward()
            consumed += len(block) - 1
        norm = optimizer.clip_grad_norm(1.0) if settings['optimizer']=='disk_adamw' else torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        if not torch.isfinite(norm):
            raise ValueError("Training gradients became non-finite.")
        optimizer.step()
        optimizer.zero_grad(set_to_none=True)
        progress(stage="training", message=f"Healing step {step + 1} of {settings['steps']}", step=step + 1,
                 steps=settings["steps"], loss=total_loss / settings["accumulation"], tokens=consumed, repeated_passes=repeats)
    check()
    progress(stage="evaluating", message="Measuring held-out loss after healing")
    result = evaluate(model, tokenizer, eval_file, settings["sequence_length"], settings["eval_blocks"], device, check)
    if file_hash(eval_file) != eval_hash or file_hash(train_file) != train_hash:
        raise ValueError("Training or evaluation text changed during healing.")
    surgery.finite_weights(model)
    surgery.finite_probe(model, tokenizer)
    check()
    destination.mkdir(parents=True, exist_ok=False)
    model.gradient_checkpointing_disable()
    model.config.use_cache = True
    progress(stage="saving", message="Saving healed model to a new checkpoint")
    importlib.import_module("extensions.plugins.model-surgery.backend.phases").save_checkpoint(model, destination)
    tokenizer.save_pretrained(destination)
    if settings['optimizer']=='disk_adamw':
        optimizer.close()
    for filename in ("LICENSE", "LICENSE.txt", "LICENSE.md", "NOTICE", "COPYRIGHT.md"):
        if (Path(source) / filename).is_file():
            shutil.copy2(Path(source) / filename, destination / filename)
    # The last loss graph can retain parameter references after backward.
    # Release it before loading a second copy for serialization verification.
    model_config = model.config
    del optimizer, trainable, model, loss, data
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
    check()
    progress(stage="verifying", message="Reloading healed model and checking prompt generation")
    verify_plan = surgery.prompt_inference_plan(destination, destination.parent, model_config, surgery.GENERATION_CHECK_TOKENS)
    if not verify_plan["ready"]:
        raise ValueError(" ".join(verify_plan["blockers"]))
    def check_reloaded_generation(model, tokenizer):
        surgery.finite_probe(model, tokenizer)
        return surgery.generation_checks(model, tokenizer, check)

    checks, _ = surgery.run_prompt_inference(
        destination, destination.parent, verify_plan["budget"], check_reloaded_generation, check, progress, stage="verifying",
    )
    generation_verification = surgery.verify_generation(checks, generation_baseline, "Healed model")
    provenance.update(surgery.ATTRIBUTION, model_name=surgery.lexi_name(provenance["expanded_parameters"]),
                      base_model_type=model_config.model_type,
                      standalone_base=True,
                      status="trained_needs_quality_review", quality_validated=False,
                      generation_verification=generation_verification,
                      trainable_parameters=trainable_count, training_tokens=consumed, repeated_passes=repeats,
                      before_evaluation=baseline, after_evaluation=result, loss_improved=result["loss"] < baseline["loss"],
                      train_sha256=train_hash, eval_sha256=eval_hash, healing_options=settings)
    surgery.write_json(destination / "model_surgery.json", provenance)
    surgery.model_card(destination, provenance)
    return provenance
