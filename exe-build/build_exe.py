# -*- coding: utf-8 -*-
"""把最终版单文件 HTML 封装成免安装的 Windows 单文件 EXE（MatchdaySiu）。

仅构建时需要：Python 3.10+、Pillow、Windows 自带的 .NET Framework 4.x csc.exe。
接收者不需要 Python、浏览器插件或网络。

图标来源：exe-build/app-icon-source.png —— MatchdaySiu 透明轮廓图标（512×512 RGBA），
圆角方形轮廓以内保持原图，轮廓以外透明。构建时由它生成
app-icon.png / app-icon.ico，不再用代码绘制旧图标。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CSC = Path(r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
OUT = ROOT / "MatchdaySiu.exe"
ICON_SOURCE = HERE / "app-icon-source.png"


def make_icon() -> Path:
    """从裁好留白的 MatchdaySiu 标志生成 256px PNG 和多尺寸 ICO。"""
    if not ICON_SOURCE.is_file():
        raise SystemExit(f"缺少图标母版：{ICON_SOURCE}")
    with Image.open(ICON_SOURCE) as src:
        final = src.convert("RGBA").resize((256, 256), Image.Resampling.LANCZOS)
    png = HERE / "app-icon.png"
    final.save(png, optimize=True)
    ico = HERE / "app-icon.ico"
    final.save(ico, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    return ico


def main():
    if not CSC.is_file():
        raise SystemExit(f"找不到 Windows C# 编译器：{CSC}")
    html = ROOT / "足球比赛日历.html"
    if not html.is_file():
        raise SystemExit("找不到 足球比赛日历.html，请先运行 build_calendar.py")
    raw = html.read_bytes()
    marker = b"__TEAM_LOGO_DATA_JSON__"
    if marker in raw or len(raw) < 10_000_000:
        raise SystemExit("HTML 似乎不是已内嵌图形的最终版本，请先重新构建。")
    payload = HERE / "payload.html"
    shutil.copy2(html, payload)
    ico = make_icon()
    args = [
        str(CSC), "/nologo", "/target:winexe", "/platform:anycpu", "/optimize+", "/codepage:65001",
        f"/win32icon:{ico}", f"/win32manifest:{HERE / 'app.manifest'}",
        f"/resource:{payload},MatchdayCalendar.payload.html",
        "/reference:System.Windows.Forms.dll", "/reference:System.Security.dll",
        f"/out:{OUT}", str(HERE / "Program.cs"),
    ]
    result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    output = result.stdout.decode("gb18030", errors="replace").strip()
    if output:
        print(output)
    if result.returncode != 0 or not OUT.is_file():
        raise SystemExit(f"编译失败，exit={result.returncode}")
    print("EXE:", OUT)
    print("bytes:", OUT.stat().st_size)
    print("sha256:", hashlib.sha256(OUT.read_bytes()).hexdigest())
    print("embedded HTML sha256:", hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    main()
