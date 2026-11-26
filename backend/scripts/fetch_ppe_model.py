"""Best-effort download of a pretrained hi-vis/hard-hat PPE YOLO model.

If this fails (no network, repo unavailable), vision_engine.py falls back
to a colour-heuristic hi-vis check automatically -- this script is optional.
"""
import sys
from pathlib import Path

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
MODELS_DIR.mkdir(exist_ok=True)

CANDIDATES = [
    # Prefer models with an explicit "Vest" class -- the site policy is
    # "missing high-vis vest/shirt", not hardhat.
    ("Tanishjain9/yolov8n-ppe-detection-6classes", "best.pt"),
    ("wntrsldr/yolov8n-ppe-detection-6classes", "best.pt"),
    ("keremberke/yolov8n-hard-hat-detection", "best.pt"),
]


def main() -> int:
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        print("huggingface_hub not installed; skipping PPE model download.")
        return 1

    for repo_id, filename in CANDIDATES:
        try:
            path = hf_hub_download(repo_id=repo_id, filename=filename)
            dest = MODELS_DIR / "ppe_model.pt"
            dest.write_bytes(Path(path).read_bytes())
            print(f"Downloaded PPE model from {repo_id} -> {dest}")
            return 0
        except Exception as exc:
            print(f"Could not fetch {repo_id}: {exc}")

    print("No PPE model could be downloaded; will use colour-heuristic fallback.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
