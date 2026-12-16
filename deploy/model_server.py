"""Local, loopback-only OpenAI service for the news app. Read-only model weights."""
from pathlib import Path
import os
import subprocess
import sys

project = Path(__file__).resolve().parents[1]
root = project.parent
installed = Path("/home/server/TY-storage88-data3/TY/new-model-old-habits")
tmp = Path("/dev/shm/course-news-ir-20261214/qa")
tmp.mkdir(parents=True, exist_ok=True, mode=0o700)
if tmp.is_symlink() or tmp.stat().st_uid != os.getuid():
    raise RuntimeError("Unsafe runtime directory")
# Prefer the existing cached copy. The persistent copy is used after a reboot.
model = Path("/tmp/nmoh181-kv-handoff-20261207-weights/Qwen3.5-4B")
if not (model / "model.safetensors.index.json").is_file():
    model = installed / "models/Qwen3.5-4B"
envbase = Path("/tmp/nmoh181-old-unilateral4b-v51b-20261210")
py = envbase / "python/core/bin/python3.11"
fast_packages = envbase / "runtime/vllm/lib/python3.11/site-packages"
packages = installed / "runtime/181/vllm-env/lib/python3.11/site-packages"
if py.is_file() and (fast_packages / "vllm").is_dir():
    os.environ["PYTHONPATH"] = str(fast_packages)
else:
    # The permanent interpreter is relocatable. Do not use old absolute venv links.
    py = installed / "runtime/181/cpython-3.11.18-linux-x86_64-gnu/bin/python3.11"
    os.environ["PYTHONPATH"] = str(packages)
libs = [str(p) for p in (packages / "nvidia").glob("*/lib")]
libs += [str(packages / "torch/lib"), "/usr/local/cuda-12.8/lib64"]
os.environ.update(
    LD_LIBRARY_PATH=":".join(libs),
    HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HOME=str(tmp/"hf"),
    VLLM_NO_USAGE_STATS="1", DO_NOT_TRACK="1", PYTHONDONTWRITEBYTECODE="1",
    VLLM_CACHE_ROOT=str(tmp/"vllm"), TRITON_CACHE_DIR=str(tmp/"triton"),
    XDG_CACHE_HOME=str(tmp/"cache"), TMPDIR=str(tmp), CUDA_CACHE_PATH=str(tmp/"cuda"),
    OMP_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2", MKL_NUM_THREADS="2",
    TOKENIZERS_PARALLELISM="false", CUDA_HOME="/usr/local/cuda-12.8",
)
gpu_info = subprocess.check_output(["nvidia-smi", "--query-gpu=index,memory.free",
                                    "--format=csv,noheader,nounits"], text=True)
free, gpu = max((int(free), int(gpu)) for gpu,free in
                (line.split(",") for line in gpu_info.splitlines()))
if free < 13600:
    sys.exit("Waiting for a GPU with at least 13600 MiB free")
os.environ["CUDA_VISIBLE_DEVICES"] = str(gpu)
print("news model", model.name, "GPU", gpu, flush=True)
if not os.environ.get("VLLM_API_KEY"):
    sys.exit("Set the local model key in the systemd environment file")
cmd = [str(py), "-m", "vllm.entrypoints.openai.api_server",
       "--model", str(model), "--served-model-name", "Qwen3.5-4B",
       "--host", "127.0.0.1", "--port", "18081",
       "--language-model-only", "--max-model-len", "16384",
       "--max-num-seqs", "3", "--max-num-batched-tokens", "2048",
       "--gpu-memory-utilization", "0.50", "--dtype", "bfloat16",
       "--enforce-eager", "--disable-uvicorn-access-log", "--no-enable-log-requests"]
os.execv(str(py), cmd)
