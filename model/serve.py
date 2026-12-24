"""Portable, loopback-only Starlord decision service for the Minecraft agent.

The published codec is fetched at a fixed revision and verified before import.
Joint choice, noul and score inference. No chat, generation or KV cache.
"""
from __future__ import annotations

import argparse
import hashlib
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


def prepare(root: Path, offline: bool):
    manifest = (HERE / "files.sha256").read_text(encoding="ascii").splitlines()
    for entry in manifest:
        digest, name = entry.split()
        path = root / name
        if not path.is_file():
            if offline:
                raise FileNotFoundError(f"{path} missing. Run once without --offline.")
            from huggingface_hub import hf_hub_download
            print(f"Downloading {name} ...", flush=True)
            hf_hub_download(repo_id=MODEL, revision=REVISION, filename=name,
                            local_dir=str(root), token=False)
        with path.open("rb") as fp:
            if hashlib.file_digest(fp, "sha256").hexdigest() != digest:
                raise RuntimeError(f"SHA256 mismatch: {path}. Remove this file and retry.")
    print("Verified Starlord files at", root, flush=True)


class Engine:
    def __init__(self, root: Path, device: str, threads: int = 0, adapter_path: Path = None, use_searchjev_base: bool = False):
        import torch
        from transformers import AutoConfig, AutoTokenizer
        from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForCausalLM

        # Determine which base model to use
        base_model_name = SEARCHJEV_MODEL if use_searchjev_base else MODEL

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
        if device == "auto":
            device = "cuda" if torch.cuda.is_available() else "cpu"
        if device == "cuda" and not torch.cuda.is_available():
            raise RuntimeError("CUDA unavailable. Install a CUDA build of PyTorch or choose --device cpu.")
        if device == "cpu":
            # Small recurrent operations become slow with many CPU threads.
            default = 1 if sys.platform == "darwin" else min(4, torch.get_num_threads())
            torch.set_num_threads(threads or default)
        else:
            # Enable TF32 for faster CUDA operations on Ampere+ GPUs
            torch.backends.cuda.matmul.allow_tf32 = True
            torch.backends.cudnn.allow_tf32 = True
        # FP32 is portable, including on Apple Silicon and GPUs without BF16.
        dtype = torch.bfloat16 if device == "cuda" and torch.cuda.is_bf16_supported() else torch.float32
        self.device = torch.device(device)
        cfg = AutoConfig.from_pretrained(root, local_files_only=True, trust_remote_code=False).text_config
        cfg.use_cache = False

        # Try flash_attention_2, fallback to sdpa if unavailable
        attn_impl = "flash_attention_2"
        try:
            self.model, info = Qwen3_5ForCausalLM.from_pretrained(
                root, config=cfg, dtype=dtype, device_map={"": device},
                key_mapping={r"^model\.language_model\.": "model."},
                local_files_only=True, trust_remote_code=False, use_safetensors=True,
                attn_implementation=attn_impl, output_loading_info=True,
            )
            print(f"Using {attn_impl} for attention", flush=True)
        except (ImportError, ValueError) as e:
            print(f"Flash Attention 2 unavailable, falling back to SDPA: {e}", flush=True)
            attn_impl = "sdpa"
            self.model, info = Qwen3_5ForCausalLM.from_pretrained(
                root, config=cfg, dtype=dtype, device_map={"": device},
                key_mapping={r"^model\.language_model\.": "model."},
                local_files_only=True, trust_remote_code=False, use_safetensors=True,
                attn_implementation=attn_impl, output_loading_info=True,
            )
        extra = [k for k in info.get("unexpected_keys", [])
                 if not k.startswith(("model.visual.", "visual.", "mtp."))]
        if extra or any(info.get(k) for k in ("missing_keys", "mismatched_keys", "error_msgs")):
            raise RuntimeError(f"Incomplete text model: {info}")

        # Load LoRA adapter if specified
        model_name = base_model_name
        if adapter_path and adapter_path.is_dir():
            try:
                from peft import PeftModel
                print(f"Loading LoRA adapter from {adapter_path}...", flush=True)
                self.model = PeftModel.from_pretrained(self.model, str(adapter_path), is_trainable=False)
                self.model = self.model.merge_and_unload()
                model_name = f"{base_model_name}+LoRA"
                print(f"LoRA adapter loaded and merged successfully", flush=True)
            except Exception as e:
                print(f"Warning: Failed to load LoRA adapter: {e}", flush=True)
                print("Continuing with base model...", flush=True)

        self.model.eval().requires_grad_(False)
        self.status = dict(status="ready", model=model_name, revision=REVISION,
                           device=device, dtype=str(dtype), max_tokens=LIMIT)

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
        return self.format(model=MODEL, compiled=compiled, probabilities=probabilities,
                           input_tokens=len(ids))


def check(engine):
    examples = [
        ("intent", "What should the bot do next?",
         {"craft_pickaxe": "Craft a wooden pickaxe", "craft_table": "Make a crafting table"}),
        ("target", "Where should the bot walk?",
         {"dry_land": "Open ground near an oak", "water": "Deep water offshore"}),
    ]
    for qid, instructions, criteria in examples:
        question = dict(type="choice", instructions=instructions, criteria=criteria)
        body = dict(state="Full health, at the shore. Four oak logs and no tools.",
                    questions={qid: question})
        result = engine.predict(body)
        print(json.dumps(result, allow_nan=False))
        answer = result["answers"][qid]
        if (answer["choice"] not in criteria or set(answer["probabilities"]) != set(criteria)
                or abs(sum(answer["probabilities"].values()) - 1) > 1e-5):
            raise RuntimeError(f"Bad {qid} result")
    print("Starlord OK: intent, target")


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
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path == "/health":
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
            started = time.monotonic()
            result = self.server.engine.predict(data)
            print(f"Starlord: {result['usage']['input_tokens']} tokens, {time.monotonic()-started:.2f}s", flush=True)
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
    parser.add_argument("--weights", type=Path, default=HERE / "weights")
    parser.add_argument("--adapter-path", type=Path, default=None, help="path to LoRA adapter directory")
    parser.add_argument("--use-searchjev-base", action="store_true", help="use SearchJev as base model instead of Starlord")
    parser.add_argument("--offline", action="store_true", help="use only previously downloaded files")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--download-only", action="store_true")
    mode.add_argument("--check", action="store_true", help="run two decisions and exit")
    args = parser.parse_args()
    if args.threads < 0:
        parser.error("--threads must be nonnegative")
    if args.offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
    root = args.weights.resolve()
    prepare(root, args.offline)
    if args.download_only:
        return
    adapter_path = args.adapter_path.resolve() if args.adapter_path else None
    if args.check:
        check(Engine(root, args.device, args.threads, adapter_path, args.use_searchjev_base))
        return
    with HTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.engine = Engine(root, args.device, args.threads, adapter_path, args.use_searchjev_base)
        print(f"Ready at http://127.0.0.1:{server.server_port}  {server.engine.status}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
