"""Runs both Lambdas in AWS's Lambda runtime (the public Python 3.13 image and its runtime emulator), packaged the
way infra/ zips them, and sends function URL events (payload 2.0) through them.

    DECIDER_MOCK=1 python -m uvicorn decider.app:app --host 0.0.0.0 --port 18080 &
    python dev/lambda_check.py                       # needs Docker; DECIDER_URL defaults to the host's 18080

The front door talks to that decider. The stylist runs its real Strands agent and boto3 client against a stand-in
for Bedrock's Converse API in this process, so no AWS account is involved.

Catches what the unit tests cannot: a module the Lambda runtime lacks, a handler path that does not match infra/, an
event shape the real runtime delivers differently, or a hung Bedrock call that holds up the reply. Exits 1 on any
mismatch.
"""
import base64
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
IMAGE = "public.ecr.aws/lambda/python:3.13"
PORT = int(os.environ.get("LAMBDA_PORT", "19001"))
BEDROCK_PORT = int(os.environ.get("BEDROCK_PORT", "19101"))
DECIDER_URL = os.environ.get("DECIDER_URL", "http://host.docker.internal:18080")
DEMO, ADMIN = "demo-check", "admin-check"
STYLIST_LIMIT_S = 4
failed = False


def report(ok, label, detail=""):
    global failed
    failed |= not ok
    print(f"{'OK  ' if ok else 'FAIL'} {label}{'' if ok else f'  got {detail}'}", flush=True)


def jpeg(colour) -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 96), colour).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


def invoke(port, method, path, headers, body=None, b64=False):
    raw = json.dumps(body) if body is not None else ""
    event = {"version": "2.0", "routeKey": "$default", "rawPath": path, "rawQueryString": "", "headers": headers,
             "requestContext": {"http": {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1"},
                                "domainName": "check.lambda-url.us-east-1.on.aws", "stage": "$default"},
             "body": base64.b64encode(raw.encode()).decode() if b64 else raw, "isBase64Encoded": b64}
    req = urllib.request.Request(f"http://127.0.0.1:{port}/2015-03-31/functions/function/invocations",
                                 json.dumps(event).encode())
    out = json.load(urllib.request.urlopen(req, timeout=120))
    if "statusCode" not in out:
        return 0, {"runtime": str(out)[:400]}
    return out["statusCode"], json.loads(out["body"] or "{}")


@contextmanager
def lambda_runtime(name, port, task, handler, env):
    """The function as Lambda runs it. Yields once it answers; a Python error in its log fails the check."""
    container = f"lambda-check-{name}-{os.getpid()}"
    flags = [f for k, v in env.items() for f in ("-e", f"{k}={v}")]
    subprocess.run(["docker", "run", "-d", "--rm", "--name", container, "-p", f"{port}:8080",
                    "--add-host", "host.docker.internal:host-gateway", "-v", f"{task}:/var/task:ro",
                    *flags, IMAGE, handler], check=True, capture_output=True)
    try:
        for _ in range(30):
            try:
                invoke(port, "GET", "/health", {})
                break
            except OSError:
                time.sleep(0.5)
        yield
    finally:
        logs = subprocess.run(["docker", "logs", container], capture_output=True, text=True)
        subprocess.run(["docker", "stop", "-t", "1", container], capture_output=True)
        lines = (logs.stdout + logs.stderr).splitlines()
        errors = [line for line in lines if "[ERROR]" in line or "Traceback" in line]
        if errors:
            report(False, f"{name}: no errors in the runtime's log", errors[:5])


def check_frontdoor(tmp):
    task = tmp / "frontdoor"  # As infra/frontdoor.tf zips it.
    shutil.copytree(ROOT / "frontdoor", task, ignore=shutil.ignore_patterns("__pycache__", "tests"))
    images = [jpeg(c) for c in [(220, 80, 160), (40, 40, 40), (90, 160, 220)]]
    demo = {"x-demo-key": DEMO, "content-type": "application/json"}
    cases = [
        ("GET /status with the demo key", ("GET", "/status", demo), 200, {"state"}),
        ("POST /choose, base64 body", ("POST", "/choose", demo, {"occasion": "Jantar romântico", "images": images}, True),
         200, {"pick", "looks", "margin", "confident"}),
        ("POST /facts", ("POST", "/facts", demo, {"images": images[:2]}), 200, {"facts"}),
        ("POST /score", ("POST", "/score", demo, {"image": images[0]}), 200, {"score", "facts"}),
        ("POST /score without a key", ("POST", "/score", {}, {"image": images[0]}), 401, {"error"}),
        ("POST /warm with only the demo key", ("POST", "/warm", demo), 401, {"error"}),
        ("POST /warm with the admin key", ("POST", "/warm", {"x-admin-key": ADMIN}), 202, {"state"}),
        ("OPTIONS preflight", ("OPTIONS", "/choose", {}), 204, set()),
    ]
    env = {"DEMO_KEY": DEMO, "ADMIN_KEY": ADMIN, "BACKEND": "http", "DECIDER_URL": DECIDER_URL}
    with lambda_runtime("frontdoor", PORT, task, "handler.handler", env):
        for label, args, want_status, want_keys in cases:
            status, body = invoke(PORT, *args)
            report(status == want_status and want_keys <= set(body), f"front door: {label}", (status, body))


class FakeBedrock(BaseHTTPRequestHandler):
    """POST /model/<id>/converse. The model's name says how it behaves."""

    calls: list = []

    def do_POST(self):
        model = urllib.parse.unquote(self.path.split("/")[2])
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        self.calls.append((model, self.path.rsplit("/", 1)[1], body))
        status, reply, extra = 200, {}, {}
        if model.startswith("hang"):
            time.sleep(STYLIST_LIMIT_S * 3)
        if model.startswith("busy"):
            status, reply, extra = 429, {"message": "Too many requests"}, {"x-amzn-errortype": "ThrottlingException"}
        else:
            reply = {"output": {"message": {"role": "assistant", "content": [{"text": f"conselho de {model}"}]}},
                     "stopReason": "end_turn", "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
                     "metrics": {"latencyMs": 1}}
        data = json.dumps(reply).encode()
        try:
            self.send_response(status)
            for k, v in {"content-type": "application/json", "content-length": str(len(data)), **extra}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)
        except OSError:
            pass  # The stylist stopped waiting, which is what hang is for.

    def log_message(self, *args):
        pass


CHOICE = {"occasion": "jantar romântico", "pick": 1, "confident": True, "margin": 0.88, "looks": [
    {"fit": 18, "level": 1.09, "facts": {"person": 0.95, "formality": "athleisure", "palette": "neutral", "shoes": 0.13}},
    {"fit": 73, "level": 1.97, "facts": {"person": 0.79, "formality": "casual", "palette": "pastel", "shoes": 0.12}}]}


def check_stylist(tmp):
    task = tmp / "stylist"
    arch = "arm64" if platform.machine() in ("arm64", "aarch64") else "x86_64"
    subprocess.run([ROOT / "infra" / "package-stylist.sh", arch, task], check=True, env={**os.environ, "PYTHON": sys.executable})
    size = sum(f.stat().st_size for f in task.rglob("*") if f.is_file()) / 1e6
    report(size < 250, f"stylist: {size:.0f} MB unzipped, under Lambda's 250", size)

    bedrock = ThreadingHTTPServer(("0.0.0.0", BEDROCK_PORT), FakeBedrock)
    bedrock.daemon_threads = True
    threading.Thread(target=bedrock.serve_forever, daemon=True).start()
    demo = {"x-demo-key": DEMO, "content-type": "application/json"}
    # Model, fallback model, the advice wanted (None for the numbers), and the longest it may take.
    chains = [("good", "spare", "conselho de good", 2), ("busy", "spare", "conselho de spare", 2),
              ("hang", "spare", "conselho de spare", STYLIST_LIMIT_S / 2 + 1), ("hang", "hang2", None, STYLIST_LIMIT_S + 1)]
    for i, (model, spare, want, limit) in enumerate(chains):
        env = {"DEMO_KEY": DEMO, "STYLIST_MODEL": model, "STYLIST_FALLBACK_MODELS": spare,
               "STYLIST_TIMEOUT_S": STYLIST_LIMIT_S, "AWS_REGION": "us-east-1", "AWS_DEFAULT_REGION": "us-east-1",
               "AWS_ACCESS_KEY_ID": "check", "AWS_SECRET_ACCESS_KEY": "check", "AWS_LAMBDA_FUNCTION_TIMEOUT": "30",
               "AWS_ENDPOINT_URL_BEDROCK_RUNTIME": f"http://host.docker.internal:{BEDROCK_PORT}"}
        FakeBedrock.calls.clear()
        port = PORT + 1 + i
        with lambda_runtime(f"stylist{i}", port, task, "stylist.app.handler", env):
            start = time.monotonic()
            status, body = invoke(port, "POST", "/style", demo, {"choice": CHOICE}, True)
            took = time.monotonic() - start
            right = body.get("advice") == want if want else body.get("fallback") is True
            report(status == 200 and right and took < limit, f"stylist: {model} then {spare} -> "
                   f"{'the numbers' if want is None else want}, in {took:.1f} s", (status, body, took))
            if i:
                continue
            _, operation, sent = FakeBedrock.calls[0]
            text = json.dumps(sent, ensure_ascii=False)
            report(operation == "converse" and "Look B: adequação 73/100" in text and '"image"' not in text,
                   "stylist: one Converse call, facts as text and no image", (operation, text[:300]))
            status, body = invoke(port, "POST", "/style", {"content-type": "application/json"}, {"choice": CHOICE})
            report(status == 401, "stylist: POST /style without a key", (status, body))
            status, body = invoke(port, "POST", "/style", demo, {})
            report(status == 422, "stylist: POST /style with no verdict or choice", (status, body))
            status, body = invoke(port, "GET", "/health", {})
            report((status, body) == (200, {"ok": True}), "stylist: GET /health", (status, body))


def main():
    subprocess.run(["docker", "pull", "-q", IMAGE], check=True, capture_output=True)
    with tempfile.TemporaryDirectory() as tmp:
        check_frontdoor(Path(tmp))
        check_stylist(Path(tmp))
    print("LAMBDA CHECK FAILED" if failed else "LAMBDA CHECK OK")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
