#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Build the ORIGINAL full-featured MatchdaySiu (足球比赛日历 v4.21.1) as an Android WebView APK.

Input : D:\\网页下载\\足球开发相关\\足球比赛日历\\足球比赛日历.html  (read-only; never modified)
Output: dist/MatchdaySiu-v4.21.1.apk (debug-signed unless --keystore is given)

Only a small Android-only branch is injected into a copy of the original HTML so
that downloading the .ics goes through MediaStore instead of an unsupported Blob
download. All original modules, portraits, crests, news and other third-party
content in that HTML are kept as-is. This is a personal test build; third-party
rights are unchanged and public distribution has the licensing risks already
explained separately.

Build tools: official Android SDK (aapt2 / d8 / zipalign / apksigner) + JDK 17+.
No Gradle or AndroidX. SPDX-License-Identifier: MIT (only the wrapper code).
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android"
MAIN = ANDROID / "app" / "src" / "main"
MANIFEST = MAIN / "AndroidManifest.xml"
RES_DIR = MAIN / "res"
JAVA_SRC = MAIN / "java"
BUILD = ANDROID / "build"
DEFAULT_HTML = Path(r"D:\网页下载\足球开发相关\足球比赛日历\足球比赛日历.html")
DEFAULT_OUT = ROOT / "dist" / "MatchdaySiu-v4.21.1.apk"
MIN_API = "29"
TARGET_API = "34"


def log(message: str) -> None:
    print(message, flush=True)


def exe_name(name: str) -> str:
    return name + ".exe" if os.name == "nt" else name


def rel(path: Path | str) -> str:
    """ASCII-relative path for native aapt2/zipalign (Chinese absolute paths break them)."""
    return os.path.relpath(str(path), str(ROOT))


def run(cmd: list[str | Path], *, env: dict[str, str] | None = None,
        cwd: Path | None = None) -> subprocess.CompletedProcess:
    args = [str(x) for x in cmd]
    log("$ " + " ".join(args))
    result = subprocess.run(args, env=env, cwd=str(cwd) if cwd else None)
    if result.returncode != 0:
        raise SystemExit(f"命令失败（exit {result.returncode}）：{args[0]}")
    return result


def find_jdk(arg: str | None) -> Path:
    candidates = [arg, os.environ.get("JAVA_HOME")]
    which = shutil.which("java")
    if which:
        candidates.append(str(Path(which).resolve().parent.parent))
    for item in candidates:
        if not item:
            continue
        jdk = Path(item).expanduser().resolve()
        if (jdk / "bin" / exe_name("java")).is_file() and (jdk / "bin" / exe_name("javac")).is_file() \
                and (jdk / "bin" / exe_name("keytool")).is_file():
            return jdk
    raise SystemExit("找不到完整的 JDK 17+。请设置 JAVA_HOME，或用 --jdk 指向 JDK 目录。")


def find_sdk(arg: str | None) -> Path:
    for item in (arg, os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME")):
        if item and Path(item).is_dir():
            return Path(item).expanduser().resolve()
    raise SystemExit("找不到 Android SDK。请用 --sdk 指向 SDK 根目录。")


def version_key(name: str) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in name.replace("-", ".").split("."):
        digits = "".join(ch for ch in piece if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def find_build_tools(sdk: Path) -> Path:
    root = sdk / "build-tools"
    usable = []
    if root.is_dir():
        for child in root.iterdir():
            if not child.is_dir():
                continue
            needed = [child / exe_name("aapt2"), child / exe_name("zipalign"),
                      child / "lib" / "d8.jar", child / "lib" / "apksigner.jar"]
            if all(p.is_file() for p in needed):
                usable.append(child)
    if not usable:
        raise SystemExit("Android SDK 中没有可用的 build-tools（aapt2/zipalign/d8/apksigner）。")
    return max(usable, key=lambda p: version_key(p.name))


def find_android_jar(sdk: Path) -> Path:
    preferred = sdk / "platforms" / f"android-{TARGET_API}" / "android.jar"
    if preferred.is_file():
        return preferred
    platforms = sorted((sdk / "platforms").glob("android-*/android.jar"),
                       key=lambda p: version_key(p.parent.name), reverse=True)
    if not platforms:
        raise SystemExit("Android SDK 中缺少 platforms/android-*/android.jar。")
    return platforms[0]


def make_android_html(source: Path) -> bytes:
    """Return original HTML bytes plus the tiny Android-only ICS download branch."""
    raw = source.read_text(encoding="utf-8")
    old = (
        "      const ics = buildTeamICS(home.team_id);\n"
        "      const blob = new Blob([ics], {type: 'text/calendar;charset=utf-8'});\n"
        "      const url = URL.createObjectURL(blob);\n"
        "      const a = document.createElement('a');\n"
        "      a.href = url;\n"
        "      a.download = `MatchdaySiu_${home.name}.ics`;"
    )
    new = (
        "      const ics = buildTeamICS(home.team_id);\n"
        "      const filename = `MatchdaySiu_${home.name}.ics`;\n"
        "      // Android WebView 壳：Blob 下载在 WebView 中不可用，交给原生桥保存到系统下载目录。\n"
        "      if (window.AndroidCalendar && typeof window.AndroidCalendar.saveIcs === 'function') {\n"
        "        window.AndroidCalendar.saveIcs(filename, ics);\n"
        "        return;\n"
        "      }\n"
        "      const blob = new Blob([ics], {type: 'text/calendar;charset=utf-8'});\n"
        "      const url = URL.createObjectURL(blob);\n"
        "      const a = document.createElement('a');\n"
        "      a.href = url;\n"
        "      a.download = filename;"
    )
    count = raw.count(old)
    if count != 1:
        raise SystemExit(f"原版 HTML 的 downloadCurrentCalendar 片段匹配次数为 {count}，预期 1；已停止以免改错。")
    patched = raw.replace(old, new)
    if "window.AndroidCalendar.saveIcs(filename, ics);" not in patched:
        raise SystemExit("注入 Android 下载桥失败。")
    if "version: '4.21.1'" not in patched:
        raise SystemExit("源 HTML 不是预期的 v4.21.1。")
    return patched.encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the full v4.21.1 MatchdaySiu Android APK")
    parser.add_argument("--html", type=Path, default=DEFAULT_HTML, help="original full-edition single-file HTML")
    parser.add_argument("--sdk", help="Android SDK root")
    parser.add_argument("--jdk", help="JDK root")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output APK path")
    parser.add_argument("--keystore", type=Path, help="release keystore (.jks/.p12); omit for debug signing")
    parser.add_argument("--ks-pass-file", type=Path, help="file containing keystore/key password")
    parser.add_argument("--key-alias", default="matchday", help="key alias")
    args = parser.parse_args()

    jdk = find_jdk(args.jdk)
    sdk = find_sdk(args.sdk)
    build_tools = find_build_tools(sdk)
    android_jar = find_android_jar(sdk)
    log(f"JDK: {jdk}")
    log(f"Android SDK: {sdk}")
    log(f"build-tools: {build_tools.name} · android.jar: {android_jar.parent.name}")

    source_html = args.html.expanduser().resolve()
    if not source_html.is_file():
        raise SystemExit(f"找不到原版 HTML：{source_html}")
    source_bytes = source_html.read_bytes()
    log(f"source HTML: {len(source_bytes)} bytes  sha256={hashlib.sha256(source_bytes).hexdigest()}")
    patched = make_android_html(source_html)
    log(f"patched HTML: {len(patched)} bytes  sha256={hashlib.sha256(patched).hexdigest()}")

    java = jdk / "bin" / exe_name("java")
    javac = jdk / "bin" / exe_name("javac")
    keytool = jdk / "bin" / exe_name("keytool")
    aapt2 = build_tools / exe_name("aapt2")
    zipalign = build_tools / exe_name("zipalign")
    d8_jar = build_tools / "lib" / "d8.jar"
    apksigner_jar = build_tools / "lib" / "apksigner.jar"
    env = os.environ.copy()
    env["JAVA_HOME"] = str(jdk)
    env["PATH"] = str(jdk / "bin") + os.pathsep + env.get("PATH", "")

    if BUILD.exists():
        shutil.rmtree(BUILD)
    assets = BUILD / "assets"
    classes = BUILD / "classes"
    dex_dir = BUILD / "dex"
    for d in (assets, classes, dex_dir):
        d.mkdir(parents=True, exist_ok=True)
    (assets / "index.html").write_bytes(patched)
    (assets / "README_ORIGINAL.md").write_bytes((source_html.parent / "README.md").read_bytes())

    res_flat = BUILD / "res-flat.zip"
    run([aapt2, "compile", "--dir", rel(RES_DIR), "-o", rel(res_flat)], env=env, cwd=ROOT)
    base_apk = BUILD / "base-unsigned.apk"
    run([aapt2, "link", "-o", rel(base_apk), "-I", rel(android_jar), "--manifest", rel(MANIFEST),
         "-R", rel(res_flat), "-A", rel(assets), "--auto-add-overlay"], env=env, cwd=ROOT)

    java_files = sorted(JAVA_SRC.rglob("*.java"))
    run([javac, "-encoding", "UTF-8", "-source", "8", "-target", "8", "-Xlint:-options",
         "-classpath", rel(android_jar), "-d", rel(classes), *[rel(p) for p in java_files]],
        env=env, cwd=ROOT)
    class_files = sorted(classes.rglob("*.class"))
    run([java, "-cp", rel(d8_jar), "com.android.tools.r8.D8", "--release", "--min-api", MIN_API,
         "--lib", rel(android_jar), "--output", rel(dex_dir), *[rel(p) for p in class_files]],
        env=env, cwd=ROOT)
    dex_file = dex_dir / "classes.dex"
    if not dex_file.is_file():
        raise SystemExit("d8 没有生成 classes.dex。")
    with zipfile.ZipFile(base_apk, "a", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.write(dex_file, "classes.dex")
    aligned = BUILD / "aligned-unsigned.apk"
    run([zipalign, "-f", "-p", "4", rel(base_apk), rel(aligned)], env=env, cwd=ROOT)

    sign_env = env.copy()
    if args.keystore:
        keystore = args.keystore.expanduser().resolve()
        if not keystore.is_file():
            raise SystemExit(f"找不到签名密钥库：{keystore}")
        if not args.ks_pass_file or not args.ks_pass_file.is_file():
            raise SystemExit("使用 --keystore 时必须提供 --ks-pass-file。")
        password = args.ks_pass_file.read_text(encoding="utf-8").rstrip("\r\n")
        alias = args.key_alias
        log(f"使用发布签名：{keystore.name}（alias={alias}）")
    else:
        keystore = BUILD / "debug-full.keystore"
        password = "android"
        alias = "androiddebugkey"
        if keystore.exists():
            keystore.unlink()
        run([keytool, "-genkeypair", "-noprompt", "-keystore", rel(keystore), "-storetype", "PKCS12",
             "-storepass", password, "-keypass", password, "-alias", alias, "-keyalg", "RSA",
             "-keysize", "2048", "-validity", "10000",
             "-dname", "CN=Android Debug,O=Android,C=US"], env=env, cwd=ROOT)
        log("注意：未提供 --keystore，本次为调试签名，仅供本机/侧载测试。")

    out = args.out.expanduser()
    if not out.is_absolute():
        out = ROOT / out
    out = out.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out_arg = rel(out) if str(out).lower().startswith(str(ROOT).lower()) else str(out)
    sign_env["MATCHDAY_KS_PASS"] = password
    run([java, "-jar", apksigner_jar, "sign", "--ks", keystore,
         "--ks-key-alias", alias, "--ks-pass", "env:MATCHDAY_KS_PASS",
         "--key-pass", "env:MATCHDAY_KS_PASS", "--v1-signing-enabled", "false",
         "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
         "--v4-signing-enabled", "false", "--out", out_arg, rel(aligned)], env=sign_env, cwd=ROOT)
    log(f"APK: {out}")
    log(f"bytes: {out.stat().st_size}")
    log(f"sha256: {hashlib.sha256(out.read_bytes()).hexdigest()}")
    run([java, "-jar", apksigner_jar, "verify", "--verbose", "--print-certs", out_arg], env=env, cwd=ROOT)
    run([aapt2, "dump", "badging", out_arg], env=env, cwd=ROOT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
