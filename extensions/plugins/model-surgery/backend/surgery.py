# SPDX-FileCopyrightText: 2026 Reallexi LLC
# SPDX-License-Identifier: Apache-2.0
"""Depth expansion for explicitly supported, local causal LM checkpoints."""

from __future__ import annotations

import copy
import gc
import json
import importlib
import math
import re
import shutil
import tempfile
import uuid
from pathlib import Path


SUPPORTED = {"llama", "qwen2", "phi3"}
GENERATION_CHECK_TOKENS = 48
GENERATION_CHECKS = (
    ("continuation", "A small test", "raw"),
    ("arithmetic", "What is 2 + 2? Answer with one number.", "auto"),
)
GIB = 1024 ** 3
WEIGHT_BYTES = {"F16": 2, "BF16": 2, "F32": 4, "F64": 8, "I64": 8, "I32": 4, "I16": 2, "I8": 1, "U8": 1, "BOOL": 1}
LAYER_WEIGHT = re.compile(r"model\.layers\.(\d+)\.(.+)")
ATTRIBUTION = {
    "tool_owner": "Reallexi LLC",
    "tool_copyright": "Copyright (c) 2026 Reallexi LLC. All rights reserved.",
    "tool_license": "Apache-2.0",
    "core_backlink": "https://llm.reallexi.io",
}


def lexi_name(parameters):
    """Product identity; keep the architecture identifiers load-compatible."""
    digits = 3 if parameters >= 1e6 else 9
    return f"Lexi {parameters / 1e9:.{digits}f}B"


def model_card(destination, evidence):
    name = lexi_name(evidence["expanded_parameters"])
    source = str(evidence.get("source") or "")
    # Never publish a machine-specific source path as a Hub model dependency.
    import re
    upstream = source if re.fullmatch(r"[\w.-]+/[\w.-]+", source) else ""
    header = f"---\nmodel_name: {name}\nlibrary_name: transformers\npipeline_tag: text-generation\n"
    header += "tags:\n- lexi\n- reallexi\n---\n"
    text = (
        f"{header}\n# {name}\n\nA standalone Lexi base checkpoint with {evidence['expanded_parameters']:,} "
        "parameters. Use its included weights, configuration, and tokenizer for inference or further training.\n\n"
        f"Status: {evidence['status']}. Review held-out results and representative tasks before deployment.\n\n"
    )
    if upstream:
        text += f"Upstream source: https://huggingface.co/{upstream}\n\n"
    if "after_evaluation" in evidence:
        results = []
        for key, label in (("source_evaluation", "starting checkpoint"), ("before_evaluation", "before healing"), ("after_evaluation", "after healing")):
            if key in evidence:
                results.append(f"{label} {evidence[key]['loss']:.4f}")
        text += f"Held-out loss ({evidence['after_evaluation']['tokens']:,} tokens): {', '.join(results)}.\n\n"
    text += f"Created using Reallexi LLC AI Model Builder: {ATTRIBUTION['core_backlink']}\n\n{ATTRIBUTION['tool_copyright']}\n\nUpstream models and datasets retain their licenses and terms. Architecture identifiers in config.json remain load-compatible. See model_surgery.json for lineage and verification evidence.\n"
    (Path(destination) / "README.md").write_text(text, encoding="utf-8")


def integer(value, label, minimum=1):
    try:
        result = int(value)
    except (ValueError, TypeError, OverflowError) as error:
        raise ValueError(f"{label} must be an integer of at least {minimum}.") from error
    if isinstance(value, bool) or str(value).strip() != str(result) or result < minimum:
        raise ValueError(f"{label} must be an integer of at least {minimum}.")
    return result


def attention_layout_issue(model_type, get):
    layer_types = get("layer_types") or []
    if not isinstance(layer_types, list) or any(kind != "full_attention" for kind in layer_types):
        return "Hybrid or sliding-attention layer layouts need a separate tested recipe."
    if get("use_sliding_window"):
        return "Sliding-window layer layouts need a separate tested recipe."
    if model_type == "phi3" and (window := get("sliding_window")) is not None:
        context = get("max_position_embeddings")
        if type(context) is not int or type(window) is not int or not 0 < context <= window:
            return "Phi-3 needs full attention across its configured context for this surgery recipe."
    return None


def validate_config(config):
    if config.model_type not in SUPPORTED or getattr(config, "is_encoder_decoder", False):
        raise ValueError("Supported recipes: standard Llama, Qwen2, and Phi-3 text causal LMs.")
    if getattr(config, "quantization_config", None):
        raise ValueError("Select an unquantized full SafeTensors model. Merge adapters before surgery.")
    if issue := attention_layout_issue(config.model_type, lambda key: getattr(config, key, None)):
        raise ValueError(issue)


def write_json(path, value):
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.writing")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def hub_kwargs():
    try:
        from backend.hf_auth import get_huggingface_token
        token = get_huggingface_token()
        return {"token": token} if token else {}
    except ImportError:
        return {}


def configuration(source, revision="main"):
    from transformers import AutoConfig
    source = str(source).strip()
    if not source:
        raise ValueError("Choose a local model directory or a Hugging Face model ID.")
    kwargs = {"trust_remote_code": False, **hub_kwargs()}
    if Path(source).is_dir():
        if (Path(source) / "adapter_config.json").exists():
            raise ValueError("This is an adapter. Export a merged full model before surgery.")
        kwargs["local_files_only"] = True
    else:
        from huggingface_hub.utils import validate_repo_id
        validate_repo_id(source)
        kwargs["revision"] = revision
    config = AutoConfig.from_pretrained(source, **kwargs)
    validate_config(config)
    return config, str(getattr(config, "_commit_hash", None) or revision)


def resources(output_root, *, include_accelerator=True):
    try:
        from backend.system_resources import detect_system_resources
        result = detect_system_resources(include_accelerator=include_accelerator)
    except ImportError:
        import psutil
        result = {"memory_available_gb": psutil.virtual_memory().available / GIB, "accelerators": []}
    result["disk_free_gb"] = shutil.disk_usage(output_root).free / GIB
    return result


def checkpoint_tensors(source):
    from safetensors import safe_open

    index_path = source / "model.safetensors.index.json"
    if index_path.is_file():
        weight_map = read_json(index_path).get("weight_map")
        if not isinstance(weight_map, dict) or not weight_map or any(not isinstance(name, str) for name in weight_map.values()):
            raise ValueError("The SafeTensors shard index is empty or invalid.")
        names = set(weight_map.values())
    else:
        weight_map = None
        names = {"model.safetensors"}
    tensors = {}
    for name in sorted(names):
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+\.safetensors", name):
            raise ValueError("The SafeTensors index contains an invalid shard name.")
        with safe_open(source / name, framework="pt", device="cpu") as shard:
            for key in shard.keys():
                if key in tensors or (weight_map is not None and weight_map.get(key) != name):
                    raise ValueError("The shard index does not match the checkpoint tensors.")
                info = shard.get_slice(key)
                width = WEIGHT_BYTES.get(info.get_dtype())
                if width is None:
                    raise ValueError("Expansion requires standard unquantized SafeTensors weights.")
                tensors[key] = (name, math.prod(info.get_shape()) * width)
    if not tensors or (weight_map is not None and tensors.keys() != weight_map.keys()):
        raise ValueError("The checkpoint is missing indexed SafeTensors weights.")
    return tensors


def verification_budget(capacity, host_reserve):
    import torch

    limits = {"cpu": max(0, int((float(capacity.get("memory_available_gb") or 0) - host_reserve) * GIB))}
    for accelerator in capacity.get("accelerators", []):
        device = re.fullmatch(r"cuda:(\d+)", str(accelerator.get("torch_device") or ""))
        if not accelerator.get("usable") or device is None:
            continue
        index = int(device[1])
        try:
            free, _ = torch.cuda.mem_get_info(index)
        except (RuntimeError, ValueError):
            continue
        if free > 2 * GIB:
            limits[index] = int((free - GIB) * .85)
    return limits


def prompt_inference_plan(source, output_root, config, tokens, device="auto"):
    """Budget generation buffers separately from checkpoint weight placement."""
    path = Path(source)
    capacity = resources(output_root, include_accelerator=device != "cpu")
    sizes = []
    largest = 0
    if path.is_dir():
        if (path / "model.safetensors").is_file() or (path / "model.safetensors.index.json").is_file():
            try:
                sizes = [size for _, size in checkpoint_tensors(path).values()]
                largest = max(sizes)
            except ValueError:
                # Other local Transformers formats are sized from their files.
                sizes = [shard.stat().st_size for shard in path.glob("model*.safetensors")]
        else:
            sizes = [shard.stat().st_size for shard in path.glob("pytorch_model*.bin")]
    weight_bytes = sum(sizes)
    width = int(getattr(config, "hidden_size", 0) or getattr(config, "n_embd", 0) or 1024)
    heads = int(getattr(config, "num_attention_heads", 0) or 1)
    kv_heads = int(getattr(config, "num_key_value_heads", 0) or heads)
    head_width = int(getattr(config, "head_dim", 0) or max(1, width // heads))
    layers = int(getattr(config, "num_hidden_layers", 0) or getattr(config, "n_layer", 0) or 1)
    cache_bytes = tokens * layers * kv_heads * head_width * 8
    work_bytes = tokens * (width * 8 + int(getattr(config, "vocab_size", 0) or 32000)) * 4
    generation_gb = (cache_bytes + work_bytes) / GIB
    reserve_gb = 1.5 + generation_gb + largest / GIB
    budget = verification_budget(capacity, reserve_gb)
    selected = "cuda:0" if device == "cuda" else device
    budget = {
        key: (value if key == "cpu" else max(0, value - int(generation_gb * GIB)))
        for key, value in budget.items()
        if key == "cpu" or (selected in {"auto", f"cuda:{key}"} and value > generation_gb * GIB)
    }
    disk_gb = weight_bytes * 1.1 / GIB if weight_bytes + largest > budget["cpu"] else 0
    blockers = []
    if reserve_gb > capacity["memory_available_gb"]:
        blockers.append(f"Prompt generation needs {reserve_gb:.2f} GiB RAM for working buffers. "
                        f"{capacity['memory_available_gb']:.2f} GiB is available.")
    if disk_gb > capacity["disk_free_gb"]:
        blockers.append(f"Prompt testing needs up to {disk_gb:.2f} GiB free disk space for CPU fallback.")
    return {"ready": not blockers, "blockers": blockers, "resources": capacity, "budget": budget,
            "estimated_ram_gb": round(reserve_gb, 3), "estimated_disk_gb": round(disk_gb, 3),
            "verification_cpu_gb": round(budget["cpu"] / GIB, 3),
            "verification_vram_gb": round(sum(value for key, value in budget.items() if key != "cpu") / GIB, 3),
            "memory_strategy": "offloaded-prompt"}


def inference_load_options(budget, workspace):
    return {"device_map": "auto", "max_memory": budget, "offload_folder": workspace,
            "offload_buffers": True}


def run_prompt_inference(source, output_root, budget, generate, check, progress, *, stage="testing"):
    try:
        return verify_checkpoint(source, output_root, budget, generate), False
    except RuntimeError as error:
        if not accelerator_allocation_failed(error, budget):
            raise
    check()
    progress(stage=stage, message="GPU allocation failed. Retrying with CPU RAM and disk if needed.")
    return verify_checkpoint(source, output_root, {"cpu": budget["cpu"]}, generate), True


def inspect(request, output_root):
    """Count architecture parameters on the meta device before loading weights."""
    import torch
    from transformers import AutoModelForCausalLM
    config, revision = configuration(request.get("source", ""), request.get("revision") or "main")
    first = integer(request.get("first", 0), "First layer", 0)
    count = integer(request.get("count", 1), "Block layers")
    copies = integer(request.get("copies", 1), "Additional copies")
    if first + count > config.num_hidden_layers:
        raise ValueError("The selected block extends past the model's last layer.")
    with torch.device("meta"):
        model = AutoModelForCausalLM.from_config(config, trust_remote_code=False)
    base = sum(p.numel() for p in model.parameters())
    block = sum(p.numel() for layer in list(model.model.layers)[first:first + count] for p in layer.parameters())
    expanded = base + block * copies
    capacity = resources(output_root)
    source = Path(request["source"])
    if source.is_dir():
        tensors = checkpoint_tensors(source)
        original_bytes = sum(length for _, length in tensors.values())
        block_bytes = sum(length for key, (_, length) in tensors.items()
                          if (match := LAYER_WEIGHT.fullmatch(key)) and first <= int(match[1]) < first + count)
        checkpoint_size = original_bytes + block_bytes * copies
        largest = max(length for _, length in tensors.values())
    else:
        # The worker checks actual shard headers after resolving a remote source.
        checkpoint_size = expanded * 4
        largest = max(parameter.numel() for parameter in model.parameters()) * 4
    shard_target = importlib.import_module("extensions.plugins.model-surgery.backend.phases").CHECKPOINT_SHARD_BYTES
    ram_gb = max(3, 2 + max(largest, shard_target) * 3 / GIB)
    budget = verification_budget(capacity, ram_gb)
    # Reserve disk for the CPU retry too, since free VRAM can still reject an allocation.
    disk_offload = checkpoint_size if checkpoint_size + largest > budget["cpu"] else 0
    disk_gb = (checkpoint_size + disk_offload) / GIB * 1.1 + .1
    blockers = []
    available_ram = float(capacity.get("memory_available_gb") or 0)
    if ram_gb > available_ram:
        blockers.append(f"Streaming expansion needs about {ram_gb:.2f} GiB CPU RAM for buffers; {available_ram:.2f} GiB is available now.")
    if disk_gb > capacity["disk_free_gb"]:
        blockers.append(f"The output and verification workspace need about {disk_gb:.2f} GiB free disk space.")
    return {"architecture": config.model_type, "source_layers": config.num_hidden_layers,
            "expanded_layers": config.num_hidden_layers + count * copies, "original_parameters": base,
            "expanded_parameters": expanded, "added_parameters": expanded - base,
            "first": first, "count": count, "copies": copies, "revision": revision,
            "estimated_ram_gb": round(ram_gb, 3), "estimated_disk_gb": round(disk_gb, 3),
            "memory_strategy": "streamed-safetensors",
            "verification_cpu_gb": round(budget["cpu"] / GIB, 3),
            "verification_vram_gb": round(sum(value for key, value in budget.items() if key != "cpu") / GIB, 3),
            "verification_disk_reserve_gb": round(disk_offload / GIB, 3),
            "ram_headroom_included": True,
            "resources": capacity, "blockers": blockers, "ready": not blockers,
            "context_limit": int(config.max_position_embeddings)}


def load_model(source, **placement):
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer
    dtype = "auto" if placement else torch.float32
    model, info = AutoModelForCausalLM.from_pretrained(str(source), local_files_only=True,
        trust_remote_code=False, use_safetensors=True, dtype=dtype, output_loading_info=True, **placement)
    if any(info.get(key) for key in ("missing_keys", "unexpected_keys", "mismatched_keys", "error_msgs")):
        raise ValueError("The checkpoint weights do not exactly match its architecture.")
    tokenizer = AutoTokenizer.from_pretrained(str(source), local_files_only=True, trust_remote_code=False)
    return model, tokenizer


def input_device(model):
    import torch

    placement = getattr(model, "hf_device_map", None) or {}
    device = next((value for value in placement.values() if value not in {"disk", "cpu"}), None)
    if device is not None:
        return torch.device(f"cuda:{device}" if isinstance(device, int) else device)
    parameter_device = next(model.parameters()).device
    return torch.device("cpu") if parameter_device.type == "meta" else parameter_device


def verify_checkpoint(source, output_root, budget, inspect_model):
    import torch

    with tempfile.TemporaryDirectory(prefix=".surgery-verify-", dir=output_root) as workspace:
        model = None
        try:
            model, tokenizer = load_model(source, **inference_load_options(budget, workspace))
            return inspect_model(model, tokenizer)
        finally:
            del model
            gc.collect()
            if any(device != "cpu" for device in budget):
                torch.cuda.empty_cache()


def accelerator_allocation_failed(error, budget):
    import torch

    return any(device != "cpu" for device in budget) and (
        isinstance(error, torch.OutOfMemoryError)
        or any(message in str(error).lower() for message in ("hip out of memory", "cuda out of memory"))
    )


def finite_probe(model, tokenizer):
    import torch
    model.eval()
    inputs = tokenizer("Language model verification.", return_tensors="pt")
    inputs.pop("token_type_ids", None)
    inputs = {key: value.to(input_device(model)) for key, value in inputs.items()}
    with torch.inference_mode():
        logits = model(**inputs, use_cache=False).logits
        if not torch.isfinite(logits).all():
            raise ValueError("The checkpoint produced non-finite logits.")
    return logits.detach().cpu()


def prompt_inputs(tokenizer, prompt, prompt_format="auto"):
    chat = prompt_format == "auto" and bool(tokenizer.chat_template)
    if chat:
        prompt = tokenizer.apply_chat_template([{"role": "user", "content": prompt}],
                                               tokenize=False, add_generation_prompt=True)
    inputs = tokenizer(prompt, return_tensors="pt", add_special_tokens=not chat)
    inputs.pop("token_type_ids", None)
    return inputs, "chat" if chat else "raw"


def generate_completion(model, tokenizer, prompt, prompt_format, max_new_tokens, check):
    import torch
    from transformers import StoppingCriteria, StoppingCriteriaList

    class CheckCancellation(StoppingCriteria):
        def __call__(self, input_ids, scores, **kwargs):
            check()
            return False

    model.eval()
    inputs, mode = prompt_inputs(tokenizer, prompt, prompt_format)
    inputs = inputs.to(input_device(model))
    with torch.inference_mode():
        output = model.generate(**inputs, max_new_tokens=max_new_tokens, do_sample=False,
            pad_token_id=tokenizer.pad_token_id if tokenizer.pad_token_id is not None else tokenizer.eos_token_id,
            stopping_criteria=StoppingCriteriaList([CheckCancellation()]))
    return tokenizer.decode(output[0, inputs["input_ids"].shape[-1]:], skip_special_tokens=True), mode


def has_visible_completion(completion):
    return any(character.isprintable() and not character.isspace() for character in completion)


def generation_checks(model, tokenizer, check):
    checks = {}
    for name, prompt, prompt_format in GENERATION_CHECKS:
        check()
        completion, mode = generate_completion(model, tokenizer, prompt, prompt_format, 12, check)
        checks[name] = {"visible": has_visible_completion(completion), "format": mode}
        if name == "arithmetic":
            checks[name]["correct"] = bool(re.fullmatch(r"(?:the answer is\s*)?4[.!]?",
                                                        completion.strip(" \t\r\n*`"), re.IGNORECASE))
    return checks


def verify_generation(result, baseline, checkpoint):
    if not any(probe["visible"] for probe in result.values()):
        raise ValueError(f"{checkpoint} generated no visible text in its prompt checks. Publication blocked.")
    for name, probe in result.items():
        prior = baseline.get(name, {})
        if (probe["format"] == "chat" or prior.get("visible")) and not probe["visible"]:
            raise ValueError(f"{checkpoint} generated no visible text in the {probe['format']} {name} check. Publication blocked.")
        if prior.get("correct") and not probe.get("correct"):
            raise ValueError(f"{checkpoint} regressed on the source's arithmetic check. Publication blocked.")
    return {"baseline": baseline, "result": result}


def finite_weights(model):
    import torch
    for parameter in model.parameters():
        if not torch.isfinite(parameter).all():
            raise ValueError("The checkpoint contains non-finite weights.")


def layer_plan(depth: int, first: int, count: int, copies: int) -> list[int]:
    """Insert copies of a contiguous block immediately after that block."""
    depth, first, count, copies = integer(depth, "Source layers"), integer(first, "First layer", 0), integer(count, "Block layers"), integer(copies, "Copies")
    if first + count > depth:
        raise ValueError("Choose a nonempty block within the model and at least one copy.")
    block = list(range(first, first + count))
    return list(range(first + count)) + block * copies + list(range(first + count, depth))


def expand_model(model, first: int, count: int, copies: int, initialization="copy"):
    import torch

    config = model.config
    validate_config(config)
    if initialization not in {"copy", "identity"}:
        raise ValueError("Choose copied weights or identity initialization.")
    if getattr(model, "is_loaded_in_4bit", False) or getattr(model, "is_loaded_in_8bit", False) or getattr(config, "quantization_config", None):
        raise ValueError("Use an unquantized full model, not a quantized checkpoint.")
    layers = model.model.layers
    if len(layers) != config.num_hidden_layers:
        raise ValueError("The model layer count does not match its configuration.")
    plan = layer_plan(len(layers), first, count, copies)
    original = list(layers)
    # Reuse each original layer once; copies must own independent storage.
    seen = set()
    expanded = []
    for index in plan:
        duplicate = index in seen
        layer = copy.deepcopy(original[index]) if duplicate else original[index]
        if duplicate and initialization == "identity":
            with torch.no_grad():
                for projection in (layer.self_attn.o_proj, layer.mlp.down_proj):
                    projection.weight.zero_()
                    if projection.bias is not None:
                        projection.bias.zero_()
        expanded.append(layer)
        seen.add(index)
    for index, layer in enumerate(expanded):
        if hasattr(layer, "self_attn") and hasattr(layer.self_attn, "layer_idx"):
            layer.self_attn.layer_idx = index
    model.model.layers = torch.nn.ModuleList(expanded)
    if getattr(config, "layer_types", None) is not None:
        if len(config.layer_types) != len(original):
            raise ValueError("The layer-type configuration does not match the source depth.")
        config.layer_types = [config.layer_types[index] for index in plan]
    config.num_hidden_layers = len(expanded)
    return plan


def stream_expanded_weights(source, destination, plan, first_inserted, after_inserted, identity, check):
    import torch
    from safetensors import safe_open
    from safetensors.torch import save_file

    limit = importlib.import_module("extensions.plugins.model-surgery.backend.phases").CHECKPOINT_SHARD_BYTES
    targets = {}
    for position, original in enumerate(plan):
        targets.setdefault(original, []).append(position)
    weight_map, shard_tensors = {}, {}
    shard_bytes = total_bytes = shard_count = 0

    def flush():
        nonlocal shard_bytes, shard_count
        if not shard_tensors:
            return
        check()
        shard_count += 1
        name = f"model-{shard_count:05d}.safetensors"
        save_file(shard_tensors, destination / name, metadata={"format": "pt"})
        weight_map.update(dict.fromkeys(shard_tensors, name))
        shard_tensors.clear()
        shard_bytes = 0

    tensors = checkpoint_tensors(source)
    for key, (name, length) in tensors.items():
        check()
        match = LAYER_WEIGHT.fullmatch(key)
        if match:
            original, suffix = int(match[1]), match[2]
            if original not in targets:
                raise ValueError("A checkpoint tensor refers to a layer outside the source architecture.")
            destinations = [
                (f"model.layers.{position}.{suffix}", identity and first_inserted <= position < after_inserted
                 and suffix in {"self_attn.o_proj.weight", "self_attn.o_proj.bias", "mlp.down_proj.weight", "mlp.down_proj.bias"})
                for position in targets[original]
            ]
        else:
            destinations = [(key, False)]
        with safe_open(source / name, framework="pt", device="cpu") as shard:
            tensor = shard.get_tensor(key)
            for block in tensor.reshape(-1).split(1024 * 1024):
                check()
                if not torch.isfinite(block).all():
                    raise ValueError("The checkpoint contains non-finite weights.")
            for destination_key, zero in destinations:
                if shard_bytes + length > limit:
                    flush()
                shard_tensors[destination_key] = torch.zeros_like(tensor) if zero else tensor.clone()
                shard_bytes += length
                total_bytes += length
            del tensor
    flush()
    if shard_count == 1:
        (destination / "model-00001.safetensors").rename(destination / "model.safetensors")
    else:
        write_json(destination / "model.safetensors.index.json", {
            "metadata": {"total_size": total_bytes}, "weight_map": weight_map,
        })


def surgery(source: str, destination: str, first: int, count: int, copies: int,
            initialization="copy", check=lambda: None, progress=lambda **kw: None,
            evaluate_source=None) -> dict:
    """Save and reload an expanded local model into a newly created directory."""
    import torch

    src = Path(source).resolve(strict=True)
    dst = Path(destination).resolve()
    if not src.is_dir() or dst.exists() or src == dst or src in dst.parents or dst in src.parents:
        raise ValueError("Select a local source directory and a new, separate output directory.")
    config, _ = configuration(str(src))
    if initialization not in {"copy", "identity"}:
        raise ValueError("Choose copied weights or identity initialization.")
    reviewed = inspect({"source": str(src), "first": first, "count": count, "copies": copies}, dst.parent)
    if not reviewed["ready"]:
        raise ValueError(" ".join(reviewed["blockers"]))
    plan = layer_plan(config.num_hidden_layers, first, count, copies)
    before, after = reviewed["original_parameters"], reviewed["expanded_parameters"]
    inserted = range(first + count, first + count + count * copies)
    check()
    budget = verification_budget(reviewed["resources"], reviewed["estimated_ram_gb"])
    def source_probe(model, tokenizer):
        return (finite_probe(model, tokenizer), tokenizer, generation_checks(model, tokenizer, check),
                evaluate_source(model, tokenizer) if evaluate_source else None)

    def cpu_retry(stage):
        check()
        progress(stage=stage, message="GPU could not allocate verification memory. Retrying with CPU RAM and disk if needed.")
        return {"cpu": budget["cpu"]}

    progress(stage="loading", message="Checking source weights using available GPU memory, CPU RAM, and disk")
    used_cpu_retry = False
    try:
        old_logits, tokenizer, source_checks, source_baseline = verify_checkpoint(src, dst.parent, budget, source_probe)
    except RuntimeError as error:
        if not accelerator_allocation_failed(error, budget):
            raise
        used_cpu_retry = True
    if used_cpu_retry:
        budget = cpu_retry("loading")
        old_logits, tokenizer, source_checks, source_baseline = verify_checkpoint(src, dst.parent, budget, source_probe)
    check()
    dst.mkdir(parents=True, exist_ok=False)
    progress(stage="saving", message="Streaming independent SafeTensors shards to disk")
    stream_expanded_weights(src, dst, plan, inserted.start, inserted.stop, initialization == "identity", check)
    if getattr(config, "layer_types", None) is not None:
        config.layer_types = [config.layer_types[index] for index in plan]
    config.num_hidden_layers = len(plan)
    config.model_name = lexi_name(after)
    config.save_pretrained(dst)
    tokenizer.save_pretrained(str(dst))
    for filename in ("generation_config.json", "LICENSE", "LICENSE.txt", "LICENSE.md", "NOTICE", "COPYRIGHT.md"):
        if (src / filename).is_file():
            shutil.copy2(src / filename, dst / filename)
    check()
    progress(stage="verifying", message="Reloading checkpoint and checking finite output")
    def expanded_probe(loaded, saved_tokenizer):
        if len(loaded.model.layers) != len(plan) or sum(p.numel() for p in loaded.parameters()) != after:
            raise ValueError("Reloaded architecture or parameter count changed.")
        return finite_probe(loaded, saved_tokenizer), generation_checks(loaded, saved_tokenizer, check)

    expanded_probe_result = None
    try:
        expanded_probe_result = verify_checkpoint(dst, dst.parent, budget, expanded_probe)
    except RuntimeError as error:
        if not accelerator_allocation_failed(error, budget):
            raise
        used_cpu_retry = True
        budget = cpu_retry("verifying")
    if expanded_probe_result is None:
        old_logits, _, source_checks, source_baseline = verify_checkpoint(src, dst.parent, budget, source_probe)
        check()
        expanded_probe_result = verify_checkpoint(dst, dst.parent, budget, expanded_probe)
    new_logits, expanded_checks = expanded_probe_result
    identity_preserved = bool(torch.allclose(old_logits, new_logits, atol=1e-5, rtol=1e-4))
    if initialization == "identity" and not identity_preserved:
        raise ValueError("Identity initialization did not preserve the source probe logits.")
    generation_verification = verify_generation(expanded_checks, source_checks, "Expanded model")
    evidence = {"model_name": lexi_name(after), "base_model_type": config.model_type,
                "original_parameters": before, "expanded_parameters": after,
                "layer_map": plan, "inserted_layers": list(range(first + count, first + count + count * copies)),
                "initialization": initialization, "status": "needs_healing", "reload_and_finite_logits": True,
                "standalone_base": True,
                "identity_probe_preserved": identity_preserved, "quality_validated": False,
                "generation_verification": generation_verification,
                "memory_strategy": reviewed["memory_strategy"],
                "verification_cpu_retry": used_cpu_retry,
                **ATTRIBUTION}
    if source_baseline:
        evidence["source_evaluation"] = source_baseline["evaluation"]
        evidence["eval_sha256"] = source_baseline["eval_sha256"]
    write_json(dst / "model_surgery.json", evidence)
    model_card(dst, evidence)
    return evidence
