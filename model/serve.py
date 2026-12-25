"""Jevcraft local inference. Python 3.11 and the project's model/requirements.txt.
SearchJev uses the Laya notebook's pinned tokenizer, prompt builder, bidirectional
attention and restricted output head. No requests are submitted to a remote model.
Run from the project directory:
  python model/serve.py --use-searchjev-base --adapter-path SearchJev --check
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import math
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
import time

MODEL = "xsdfasfgsa/Starlord-0.8B-v2.1-preview"
SEARCHJEV_MODEL = "SearchJev/SearchJev-0.8B-v2"
REVISION = "e6d9577f1e20d3260a983df4b535c0fdf9daee35"
HERE = Path(__file__).resolve().parent
LIMIT = 16384
MAX_BYTES = 256 * 1024
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("HF_HUB_DOWNLOAD_TIMEOUT", "90")


SEARCHJEV_REV = "a0200c0044cc562437ba8172929261093864425d"
SEARCHJEV_FILES = {
    "model/config.json": "7841c23515a5ea9cf808ad0b0aabafc1785d88de5679a1cf041c5c14dbed0564",
    "model/tokenizer.json": "06b9509352d2af50381ab2247e083b80d32d5c0aba91c272ca9ff729b6a0e523",
    "model/tokenizer_config.json": "f842671db16546726c2818d71390d4b7cd2f7761b208818476473499e03e9883",
    "model/chat_template.jinja": "273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80",
    "label_space.json": "94c5afa2e8f63bed14085d940b583f7a7f47c61dde6048905caf633276bc99a9",
    "server_settings.json": "0efca182e75530a5c567c302756d6124f3437187bdc320bda16b6e8edc49e04d",
    "searchjev/training/labels.py": "56f3f68241afd328b4dd51adc00f1861d7a381f0616ee11bce3a212610c56303",
    "searchjev/training/schema.py": "e3a791e2bbd931d07c145856b69f481d0d89a7d069c8563692d53bdc1a9e0bb7",
    "searchjev/training/prompting.py": "80ef18d1c00ad5fa14e139fbb6d2eb8b589d37fb7c9289760f9ffebdb59b23cf",
    "model/model.safetensors": "2ae5b61a5f4e09417f75bc47740c205eab8830f82dd2cb876ac0cc28d3d7364b"
}

# The old repository shipped this one adapter with Starlord metadata. Only this
# exact checkpoint may use the agreed reconstruction without replacing its JSON.
KNOWN_LAYA = "ba60128e4631c02d1ca27138cd998eff0976a8045f4e9871c4d7e34610da0aeb"
PROJECTIONS = ("q_proj", "k_proj", "v_proj", "o_proj")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def prepare(root, offline, searchjev):
    if searchjev:
        repo, rev, files = SEARCHJEV_MODEL, SEARCHJEV_REV, SEARCHJEV_FILES
    else:
        repo, rev = MODEL, REVISION
        files = {}
        for line in (HERE / "files.sha256").read_text(encoding="ascii").splitlines():
            sha, name = line.split()
            files[name] = sha
    for name, sha in files.items():
        path = root / name
        if not path.is_file():
            if offline:
                raise FileNotFoundError(f"{path} missing. Run once without --offline.")
            from huggingface_hub import hf_hub_download
            print(f"Downloading {repo} / {name} ...", flush=True)
            hf_hub_download(repo_id=repo, revision=rev, filename=name,
                            local_dir=str(root), token=False)
        if digest(path) != sha:
            raise RuntimeError(f"SHA256 mismatch for {path}. Expected {repo} @ {rev}.")
    print(f"Verified {repo} @ {rev} in {root}", flush=True)


def adapter_metadata(folder, searchjev):
    cfg = read(folder / "adapter_config.json")
    sha = digest(folder / "adapter_model.safetensors")
    base = SEARCHJEV_MODEL if searchjev else MODEL
    if not searchjev and sha == KNOWN_LAYA:
        raise ValueError("This is the SearchJev Laya adapter. Pass --use-searchjev-base.")
    if searchjev and sha == KNOWN_LAYA and cfg.get("base_model_name_or_path") == MODEL:
        print("Known Laya checkpoint with obsolete Starlord config. Using SearchJev "
              "r=16 alpha=32 q/k/v/o in memory. Replace SearchJev/adapter_config.json.", flush=True)
        cfg = dict(base_model_name_or_path=SEARCHJEV_MODEL, revision=SEARCHJEV_REV, peft_type="LORA",
                   r=16, lora_alpha=32, target_modules=list(PROJECTIONS), bias="none")
    if cfg.get("base_model_name_or_path") != base:
        raise ValueError(f"Adapter base must be {base}. Check {folder / 'adapter_config.json'}")
    if cfg.get("revision") not in (None, SEARCHJEV_REV if searchjev else REVISION):
        raise ValueError("Adapter revision does not match the selected base.")
    if cfg.get("peft_type") != "LORA":
        raise ValueError("Expected a LoRA adapter")
    if searchjev:
        if (cfg.get("r") != 16 or cfg.get("lora_alpha") != 32
                or set(cfg.get("target_modules", [])) != set(PROJECTIONS)
                or cfg.get("bias", "none") != "none"
                or any(cfg.get(k) for k in ("use_dora", "use_rslora", "rank_pattern", "alpha_pattern",
                                             "fan_in_fan_out", "modules_to_save", "lora_bias"))):
            raise ValueError("Expected SearchJev Laya r=16 alpha=32 and q/k/v/o only.")
    return cfg, sha


def merge_adapter(net, folder, searchjev):
    import torch
    from peft import (LoraConfig, get_peft_model, get_peft_model_state_dict,
                      set_peft_model_state_dict)
    from safetensors.torch import load_file

    cfg, sha = adapter_metadata(folder, searchjev)
    weights = load_file(str(folder / "adapter_model.safetensors"), device="cpu")
    if searchjev:
        expected = {
            f"base_model.model.model.layers.{i}.self_attn.{proj}.lora_{side}.weight"
            for i in range(3, 24, 4) for proj in PROJECTIONS for side in "AB"
        }
        if set(weights) != expected:
            raise ValueError(f"Expected all 48 SearchJev tensors. Missing {sorted(expected-set(weights))[:3]}, "
                             f"unexpected {sorted(set(weights)-expected)[:3]}")
        config = LoraConfig(r=16, lora_alpha=32, target_modules=list(PROJECTIONS),
                            bias="none", lora_dropout=0., inference_mode=True)
    else:
        config = LoraConfig.from_pretrained(str(folder), local_files_only=True)
        config.inference_mode = True
    if not weights or not all(torch.isfinite(t).all().item() for t in weights.values()):
        raise ValueError("Empty or non-finite LoRA weights")
    wrapped = get_peft_model(net, config)
    expected_shapes = {k: v.shape for k, v in get_peft_model_state_dict(wrapped, save_embedding_layers=False).items()}
    if expected_shapes != {k: v.shape for k, v in weights.items()}:
        raise ValueError("Adapter tensor names or shapes differ from the selected base and config")
    result = set_peft_model_state_dict(wrapped, weights)
    if result.unexpected_keys or any("lora_" in k for k in result.missing_keys):
        raise RuntimeError("PEFT did not load the complete adapter")
    restored = get_peft_model_state_dict(wrapped, save_embedding_layers=False)
    if set(restored) != set(weights) or any(
            not torch.equal(t.detach().cpu(), weights[k].to(t.dtype)) for k, t in restored.items()):
        raise RuntimeError("Loaded adapter differs from its checkpoint")
    merged = wrapped.merge_and_unload(safe_merge=True)
    if any("lora_" in k for k, _ in merged.named_parameters()):
        raise RuntimeError("Unmerged LoRA parameters remain")
    print(f"LoRA merged: {len(weights)} tensors, r={config.r}, alpha={config.lora_alpha}, "
          f"sha256={sha}", flush=True)
    return merged, dict(merged=True, tensors=len(weights), rank=config.r,
                        alpha=config.lora_alpha, sha256=sha)


def finish(net, repo, revision, device, dtype, folder):
    name = repo
    adapter = None
    if folder is not None:
        net, adapter = merge_adapter(net, folder, repo == SEARCHJEV_MODEL)
        name += "+LoRA"
    net.eval().requires_grad_(False)
    status = dict(status="ready", model=name, base_model=repo, revision=revision,
                  device=device, dtype=str(dtype), max_tokens=LIMIT, adapter=adapter)
    return net, status


def training_module(root, module):
    # Load just the three hash-verified prompt modules, without running a hub
    # package initializer or changing the user's Python installation.
    path = root / "searchjev" / "training"
    pkg = "_jev_" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
    if pkg not in sys.modules:
        ns = types.ModuleType(pkg)
        ns.__path__ = [str(path)]
        sys.modules[pkg] = ns
    return importlib.import_module(pkg + "." + module)


def compact(value):
    return value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def make_row(state, questions, key):
    # Keep the Jevcraft single-question format and the original choice order.
    q = dict(questions[key])
    q["instructions"] = compact(q.get("instructions", ""))
    if q.get("type") == "choice" and isinstance(q.get("criteria"), dict):
        q["criteria"] = {k: compact(v) for k, v in q["criteria"].items()}
    text = compact(state)
    others = {k: v for k, v in questions.items() if k != key}
    if others:
        text += "\n\nOther questions (context only):\n" + json.dumps(
            others, ensure_ascii=False, separators=(",", ":"))
    return {"sample_id": "request", "state": text, "questions": {key: q}}


class SearchJevEngine:
    def __init__(self, root, device, dtype, adapter_path):
        import torch
        from accelerate import init_empty_weights
        from safetensors.torch import load_file
        from transformers import AutoTokenizer
        from transformers.models.qwen3_5.configuration_qwen3_5 import Qwen3_5TextConfig
        from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForCausalLM

        self.device = torch.device(device)
        settings, vocab = read(root / "server_settings.json"), read(root / "label_space.json")
        self.temps = settings["temperatures"]
        self.tokenizer = AutoTokenizer.from_pretrained(str(root / "model"), local_files_only=True,
                                                       trust_remote_code=False)
        self.space = training_module(root, "labels").LabelSpace(
            self.tokenizer, alphabet=vocab["labels"], max_options=vocab["max_options"])
        if list(self.space.ids_for(vocab["max_options"])) != vocab["token_ids"] or settings["jev_arch"] != "bidir":
            raise ValueError("Unexpected SearchJev label IDs or architecture")
        self.schema = training_module(root, "schema")
        self.builder = training_module(root, "prompting").PromptBuilder(
            self.tokenizer, self.space, style="auto", language="bilingual", max_length=LIMIT)
        self.builder.layout = settings["layout"]
        self.builder.read_twice_max_tokens = settings["read_twice_max_tokens"]

        cfg = Qwen3_5TextConfig.from_dict(read(root / "model" / "config.json"))
        cfg._attn_implementation = "sdpa"
        cfg.use_cache = False
        if not cfg.tie_word_embeddings:
            raise ValueError("SearchJev expects tied embeddings")
        with init_empty_weights(include_buffers=False):
            net = Qwen3_5ForCausalLM(cfg)
        # Exact layout of the text-only checkpoint used in SearchJev_Laya_LoRA.
        tensors = load_file(str(root / "model" / "model.safetensors"), device="cpu")
        prefix = "model.language_model."
        if not all(k.startswith(prefix) for k in tensors):
            raise ValueError("Unexpected SearchJev checkpoint layout")
        net.model.load_state_dict({k.removeprefix(prefix): v for k, v in tensors.items()},
                                  strict=True, assign=True)
        net.lm_head.weight = net.model.embed_tokens.weight
        del tensors
        net.to(device=self.device, dtype=dtype)
        net.lm_head.weight = net.model.embed_tokens.weight
        self.model, self.status = finish(net, SEARCHJEV_MODEL, SEARCHJEV_REV, device, dtype, adapter_path)
        self.status.update(architecture="bidir", max_options=self.space.max_options,
                           weights_sha256=SEARCHJEV_FILES["model/model.safetensors"])

    def probabilities(self, ids, count, qtype):
        import torch
        text = self.model.model
        seq = torch.arange(len(ids), device=self.device)
        h = text.embed_tokens(torch.tensor([ids], device=self.device))
        positions = seq.view(1, 1, -1).expand(3, 1, -1)
        rope = text.rotary_emb(h, positions)
        # One unpadded question per forward. Non-causal SDPA is equivalent to
        # the notebook's all-visible full-attention mask without the L x L buffer.
        # Linear attention remains causal inside its own recurrent layer.
        for layer in text.layers:
            h = layer(h, position_embeddings=rope, position_ids=positions,
                      attention_mask=None, is_causal=False, past_key_values=None,
                      use_cache=False, cache_position=seq)
        query = text.norm(h[0, -1]).float()
        tokens = torch.tensor(self.space.ids_for(count), device=self.device)
        rows = self.model.lm_head.weight.index_select(0, tokens).float()
        logits = torch.nn.functional.linear(query, rows) / float(self.temps[qtype])
        if not torch.isfinite(logits).all():
            raise RuntimeError("Non-finite SearchJev logits")
        return logits.double().softmax(-1).cpu().tolist()

    def predict(self, data):
        import torch
        qs = data.get("questions")
        if not isinstance(qs, dict) or not qs or any(not isinstance(q, dict) for q in qs.values()):
            raise ValueError("Expected a nonempty questions object")
        total, answers = 0, {}
        with torch.inference_mode():
            for key, q in qs.items():
                row = make_row(data.get("state"), qs, key)
                examples, drops = self.schema.jev_row_to_examples(row, label_space=self.space, require_answer=False)
                if len(examples) != 1 or any(drops.values()):
                    raise ValueError(f"Invalid SearchJev question {key}: {drops}")
                ex = examples[0]
                enc = self.builder.encode(ex)
                ids = enc["input_ids"]
                if not ids or enc["truncated"] or len(ids) > LIMIT:
                    raise ValueError(f"maximum context length {LIMIT} exceeded for {key}")
                total += len(ids)
                labels = [o.key for o in ex.options]
                if ex.qtype == "choice" and labels != list(q["criteria"]):
                    raise ValueError("Choice order mismatch")
                prob = self.probabilities(ids, len(labels), ex.qtype)
                p = dict(zip(labels, prob, strict=True))
                if ex.qtype == "noul":
                    answer = dict(type="noul", noul=p["true"])
                else:
                    entropy = -sum(v * math.log(v) for v in prob if v > 0)
                    confidence = 1.0 if len(prob) == 1 else max(0., min(1., 1 - entropy / math.log(len(prob))))
                    answer = dict(type=ex.qtype, probabilities=p, confidence=confidence)
                    if ex.qtype == "choice":
                        answer["choice"] = max(p, key=p.get)
                    else:
                        answer["score"] = min(len(prob)-1, sum(i*v for i, v in enumerate(prob)))
                        answer["legend"] = {str(i): str(v) for i, v in enumerate(q["criteria"])}
                answers[key] = answer
        return dict(model=self.status["model"], answers=answers,
                    usage=dict(input_tokens=total, output_tokens=0), evaluation_trace={})


class StarlordEngine:
    def __init__(self, root, device, dtype, adapter_path):
        import torch
        from transformers import AutoConfig, AutoTokenizer
        from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForCausalLM

        # The imported Python files are included in the hash manifest.
        sys.path.extend([str(root/"inference"/"vendor"), str(root/"inference")])
        from bidir_prefix import locate_unique_prefix
        from dynamic_candidate_codec import build_symbol_catalog
        from joint_request_codec_v2 import encode_joint_request
        from systemone_schema import compile_request, format_response
        self.compile = compile_request
        self.format = format_response
        self.encode = encode_joint_request
        self.boundary = locate_unique_prefix
        self.tokenizer = AutoTokenizer.from_pretrained(root, local_files_only=True, trust_remote_code=False)
        self.catalog = build_symbol_catalog(self.tokenizer, 512)
        self.device = torch.device(device)
        cfg = AutoConfig.from_pretrained(root, local_files_only=True, trust_remote_code=False).text_config
        cfg.use_cache = False

        # Starlord uses a non-standard 4D prefix mask.
        self.model, info = Qwen3_5ForCausalLM.from_pretrained(
            root, config=cfg, dtype=dtype, device_map={"": device},
            key_mapping={r"^model\.language_model\.": "model."},
            local_files_only=True, trust_remote_code=False, use_safetensors=True,
            attn_implementation="sdpa", output_loading_info=True,
        )
        extra = [k for k in info.get("unexpected_keys", [])
                 if not k.startswith(("model.visual.", "visual.", "mtp."))]
        if extra or any(info.get(k) for k in ("missing_keys", "mismatched_keys", "error_msgs")):
            raise RuntimeError(f"Incomplete text model: {info}")

        self.model, self.status = finish(self.model, MODEL, REVISION, device, dtype, adapter_path)

    def predict(self, data):
        import torch
        compiled = self.compile(data, max_choice_options=512)
        enc = self.encode(self.tokenizer, data, self.catalog, maximum_tokens=LIMIT)
        slots = enc["slots"]
        for q, slot in zip(compiled.questions, slots, strict=True):
            if q.question_id != slot["question_id"] or list(q.option_ids) != slot["labels"]:
                raise ValueError("option order mismatch")
        idx = slots[0]["readout_position"]
        ids = enc["input_ids"]
        split = self.boundary(ids, first_decision=idx)
        with torch.inference_mode():
            text = self.model.model
            h = text.embed_tokens(torch.tensor([ids], device=self.device))
            seq = torch.arange(len(ids), device=self.device)
            positions = seq.view(1, 1, -1).expand(3, 1, -1)
            rope = text.rotary_emb(h, positions)
            # State rows see all state tokens. Question rows see the whole request.
            # Gated DeltaNet layers retain their native causal recurrence.
            visible = (seq[:, None] >= split) | (seq[None, :] < split)
            mask = visible[None, None, :, :]
            for layer in text.layers:
                h = layer(h, position_embeddings=rope, position_ids=positions,
                          attention_mask=mask if layer.layer_type == "full_attention" else None,
                          past_key_values=None, use_cache=False, cache_position=seq)
            probabilities = {}
            for slot in slots:
                query = text.norm(h[0, slot["readout_position"]])
                vocab_rows = torch.tensor(slot["native_token_ids"], device=self.device)
                rows = self.model.lm_head.weight.index_select(0, vocab_rows)
                logits = torch.nn.functional.linear(query, rows).float()
                if not torch.isfinite(logits).all():
                    raise RuntimeError("nonfinite Starlord scores")
                probabilities[slot["question_id"]] = logits.softmax(-1).cpu().tolist()
        return self.format(model=self.status["model"], compiled=compiled, probabilities=probabilities,
                           input_tokens=len(ids))


def check(engine):
    name = engine.status["model"]
    for key, prompt, criteria in [
        ("intent", "What should the bot do next?", {"pickaxe": "Craft a pickaxe", "table": "Craft a table"}),
        ("target", "Where should the bot walk?", {"dry_land": "Open ground near an oak", "water": "Deep water"}),
    ]:
        result = engine.predict(dict(state="Full health, at the shore. Four oak logs and no tools.",
                                     questions={key: dict(type="choice", instructions=prompt, criteria=criteria)}))
        print(json.dumps(result, allow_nan=False))
        ans = result["answers"][key]
        if (result["model"] != name or ans["choice"] not in criteria or set(ans["probabilities"]) != set(criteria)
                or abs(sum(ans["probabilities"].values()) - 1) > 1e-5):
            raise RuntimeError(f"Bad {key} result")
    more = engine.predict(dict(state="Player asks the bot to come here now.", questions={
        "addressed": dict(type="noul", instructions="Is this a request to the bot?", criteria=None),
        "urgency": dict(type="score", instructions="How urgent is it?", criteria=["low", "normal", "high"]),
    }))
    print(json.dumps(more, allow_nan=False))
    if (more["model"] != name or not 0 <= more["answers"]["addressed"]["noul"] <= 1
            or not 0 <= more["answers"]["urgency"]["score"] <= 2):
        raise RuntimeError("Bad noul or score result")
    print(f"{name} OK: choice, noul, score", flush=True)


class Handler(BaseHTTPRequestHandler):
    timeout = 20

    def send_json(self, status, value):
        raw = json.dumps(value, allow_nan=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (ConnectionError, TimeoutError):
            pass

    def do_GET(self):
        if self.path.rstrip("/") == "/health":
            self.send_json(200, self.server.engine.status)
        else:
            self.send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/v1/systemone":
            return self.send_json(404, {"error": "not found"})
        if self.headers.get_content_type() != "application/json":
            return self.send_json(415, {"error": "application/json required"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= MAX_BYTES:
                return self.send_json(413, {"error": "expected 1..262144 bytes"})
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            started = time.monotonic()
            result = self.server.engine.predict(data)
            elapsed = time.monotonic() - started
            result.setdefault("evaluation_trace", {})["server_ms"] = round(1000 * elapsed, 2)
            print(f"{result['model']}: {result['usage']['input_tokens']} tokens, {elapsed:.2f}s", flush=True)
            self.send_json(200, result)
        except (ValueError, KeyError, TypeError, RecursionError) as err:
            self.send_json(422, {"error": str(err)[:200]})
        except Exception as err:
            print(f"Inference failed: {err}", file=sys.stderr, flush=True)
            self.send_json(500, {"error": "inference failed, see model console"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", choices=["cpu", "cuda", "auto"], default="auto")
    parser.add_argument("--threads", type=int, default=0, help="CPU threads, 0 = auto")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--weights", type=Path, default=HERE / "weights",
                        help="Starlord directory. SearchJev uses a separate searchjev/ directory inside it.")
    parser.add_argument("--adapter-path", type=Path, help="Local PEFT adapter folder")
    parser.add_argument("--use-searchjev-base", action="store_true", help="Load SearchJev instead of Starlord")
    parser.add_argument("--offline", action="store_true", help="Use only verified local files")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download-only", action="store_true")
    mode.add_argument("--check", action="store_true", help="Run choice, noul and score examples and exit")
    args = parser.parse_args()
    if args.threads < 0 or not 1 <= args.port <= 65535:
        parser.error("Invalid --threads or --port")
    if args.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
    folder = args.adapter_path.resolve() if args.adapter_path else None
    sj = args.use_searchjev_base
    if folder is not None:
        if not (folder / "adapter_config.json").is_file() or not (folder / "adapter_model.safetensors").is_file():
            parser.error(f"Missing adapter_config.json or adapter_model.safetensors in {folder}")
        adapter_metadata(folder, sj)
    root = args.weights.resolve()
    if sj:
        root = root / "searchjev"
    prepare(root, args.offline, sj)
    if args.download_only:
        return

    import torch
    device = args.device
    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"
    if device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA unavailable. Install CUDA PyTorch or use --device cpu.")
    if device == "cpu":
        torch.set_num_threads(args.threads or min(4, torch.get_num_threads()))
    else:
        torch.backends.cuda.matmul.allow_tf32 = True
        torch.backends.cudnn.allow_tf32 = True
        torch.backends.cuda.enable_cudnn_sdp(False)
    dtype = torch.bfloat16 if device == "cuda" and torch.cuda.is_bf16_supported() else torch.float32
    engine = (SearchJevEngine if sj else StarlordEngine)(root, device, dtype, folder)
    print("Loaded", json.dumps(engine.status), flush=True)
    if args.check:
        check(engine)
        return
    # Bind only after a fully verified load. launch.py polls the socket during startup.
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.engine = engine
        print(f"Ready at http://127.0.0.1:{server.server_port}  {engine.status}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
