"""下載並轉換 CampusEye AI 的進階偵測模型（YOLO11 偵測與骨架模型）

會在 models 資料夾產生：
    yolo11s.onnx        精準偵測
    yolo11n-pose.onnx   骨架
    yolo11s-pose.onnx   骨架精準
需要網路，第一次會自動安裝 ultralytics 套件（檔案較大，請耐心等候）。
"""
import subprocess
import sys
from pathlib import Path

MODELS = ["yolo11s", "yolo11n-pose", "yolo11s-pose"]
TARGET = Path(__file__).resolve().parent / "models"


def main():
    TARGET.mkdir(exist_ok=True)
    todo = [m for m in MODELS if not (TARGET / f"{m}.onnx").is_file()]
    if not todo:
        print("所有進階模型都已存在。")
        return 0
    try:
        from ultralytics import YOLO
    except ImportError:
        print("正在安裝 ultralytics（只需要一次，檔案較大）...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "ultralytics", "onnx", "onnxslim"])
        from ultralytics import YOLO
    for name in todo:
        print(f"\n正在下載並轉換 {name} ...")
        work = TARGET / "_work"
        work.mkdir(exist_ok=True)
        pt = work / f"{name}.pt"
        model = YOLO(str(pt) if pt.exists() else f"{name}.pt")
        out = Path(model.export(format="onnx", imgsz=640, opset=12, simplify=True, dynamic=False))
        out.replace(TARGET / f"{name}.onnx")
        print(f"完成：models\\{name}.onnx")
    print("\n全部完成！重新開啟 CampusEye AI，就能在「系統設定 → 偵測模型」選擇新模型。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
