"""Run from the root of SearchJev/SearchJev-0.8B-v2 (revision a0200c0)."""
import argparse
import json
import math
import os
from http.server import HTTPServer
from pathlib import Path

os.environ["JEV_ARCH"] = "bidir"
from searchjev.server import BadRequest, Capacity, PromptTooLong, SystemOneEngine, make_handler

MODEL = "SearchJev/SearchJev-0.8B-v2"
LIMIT = 16384


def compact(value):
    return value if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def confidence(probabilities):
    p = list(probabilities.values())
    if not p or not all(math.isfinite(x) and 0 <= x <= 1 for x in p) or abs(sum(p)-1) > 1e-5:
        raise ValueError("invalid probability distribution")
    if len(p) == 1:
        return 1.0
    return min(1., max(0., 1 + sum(x * math.log(x) for x in p if x) / math.log(len(p))))


def make_row(state, questions, key):
    # Match the Jevcraft notebook's choice examples, preserving option order.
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


class JevcraftEngine(SystemOneEngine):
    def decide(self, state, questions):
        if not isinstance(questions, dict) or not questions or not all(
                isinstance(q, dict) for q in questions.values()):
            raise BadRequest("expected a nonempty questions object")
        answers = {}
        total = 0
        builder = self.pred.prompt_builder
        encode = builder.encode

        def checked_encode(*args, **kwargs):
            nonlocal total
            result = encode(*args, **kwargs)
            size = len(result["input_ids"])
            if result.get("truncated") or size > LIMIT:
                raise Capacity(f"maximum context length {LIMIT} exceeded")
            total += size
            return result

        # Single-threaded HTTPServer as in the upstream model server.
        builder.encode = checked_encode
        try:
            for key in questions:
                prediction = self.pred.answer_jev(make_row(state, questions, key))
                if any(prediction["dropped"].values()) or key not in prediction["answers"]:
                    raise BadRequest(f"cannot answer {key}: {prediction['dropped']}")
                answer = prediction["answers"][key]
                if answer["type"] in ("score", "choice"):
                    answer["confidence"] = confidence(answer["probabilities"])
                answers[key] = answer
        except PromptTooLong as exc:
            raise Capacity(f"maximum context length {LIMIT} exceeded") from exc
        finally:
            builder.encode = encode
        return {"model": MODEL, "answers": answers,
                "usage": {"input_tokens": total, "output_tokens": 0}, "evaluation_trace": {}}


def serve(engine, port):
    handler = make_handler(engine)
    handler.protocol_version = "HTTP/1.0"
    with HTTPServer(("127.0.0.1", port), handler) as server:
        print(f"{MODEL} ready on 127.0.0.1:{port}", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    if not (root / "model/model.safetensors").is_file():
        parser.error("Place this script in the downloaded SearchJev snapshot root, next to model/.")
    engine = JevcraftEngine(str(root), served_name=MODEL, max_context=LIMIT,
                            max_batch_tokens=LIMIT, read_twice_max_tokens=3000)
    serve(engine, args.port)
