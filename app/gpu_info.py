import subprocess


def detect_gpu_info() -> dict:
    """Best-effort GPU facts via nvidia-smi. Returns {"available": False} if absent."""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {"available": False}

    if proc.returncode != 0 or not proc.stdout.strip():
        return {"available": False}

    name, memory, driver = (part.strip() for part in proc.stdout.strip().split(",")[:3])
    return {"available": True, "name": name, "memory": memory, "driver_version": driver}


def gpu_banner() -> str:
    info = detect_gpu_info()
    if not info.get("available"):
        return "GPU: none detected (nvidia-smi unavailable or no GPU)"
    return f"GPU: {info['name']} | {info['memory']} | driver {info['driver_version']}"
