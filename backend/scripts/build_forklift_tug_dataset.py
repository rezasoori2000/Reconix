"""Merge the single-class Roboflow exports into one 2-class YOLO dataset.

    python scripts/build_forklift_tug_dataset.py

data/Forklift.v1i.yolo26 (class 0 -> forklift) + data/Tug.v1i.yolo26 (class 0 -> tug)
-> data/forklift_tug/{train,valid,test}/{images,labels} + data.yaml, keeping Roboflow's splits.
"""
import shutil
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
SOURCES = {"Forklift.v1i.yolo26": 0, "Tug.v1i.yolo26": 1}  # export dir -> merged class id
OUT = DATA / "forklift_tug"
NAMES = ["forklift", "tug"]


def main() -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    for src, cls in SOURCES.items():
        for split in ("train", "valid", "test"):
            (OUT / split / "images").mkdir(parents=True, exist_ok=True)
            (OUT / split / "labels").mkdir(parents=True, exist_ok=True)
            for img in (DATA / src / split / "images").iterdir():
                # prefix so identically named frames from the two exports can't collide
                name = f"{src.split('.')[0].lower()}_{img.stem}"
                shutil.copy2(img, OUT / split / "images" / f"{name}{img.suffix}")
                label = DATA / src / split / "labels" / f"{img.stem}.txt"
                lines = label.read_text().split("\n") if label.exists() else []
                rows = [f"{cls} {' '.join(l.split()[1:])}" for l in lines if l.strip()]
                (OUT / split / "labels" / f"{name}.txt").write_text("\n".join(rows) + ("\n" if rows else ""))
    (OUT / "data.yaml").write_text(
        f"path: {OUT.as_posix()}\ntrain: train/images\nval: valid/images\ntest: test/images\n"
        f"nc: {len(NAMES)}\nnames: {NAMES}\n"
    )
    for split in ("train", "valid", "test"):
        counts = [0] * len(NAMES)
        for f in (OUT / split / "labels").glob("*.txt"):
            for l in f.read_text().splitlines():
                counts[int(l.split()[0])] += 1
        print(split, len(list((OUT / split / "images").iterdir())), "images", dict(zip(NAMES, counts)))


if __name__ == "__main__":
    main()
