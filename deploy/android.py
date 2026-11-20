"""base's Android app (android/), built into an APK with the Android SDK's own tools and a JDK alone: no Gradle and
no library, so nothing is downloaded. On Windows the SDK is %LOCALAPPDATA%\\Android\\Sdk and the JDK Temurin's.

    uv run python deploy/android.py                                  the app for hub.toml's public_url, into
                                                                     src/base/web/app/base.apk (the hub serves it)
    uv run python deploy/android.py --site http://10.0.2.2:8772      a test build, for a dev hub seen from the
                                                                     Android emulator (android/build/base.apk only)
    ... --hub wss://base.example.com/node                            a test build's node elsewhere than its site's
                                                                     (the real hub's TLS, a dummy token)

The signing key is made once and kept with base's configuration (android/release.p12, its password in
android/secrets.txt: names base's file sharing never opens). Every update must be signed by it, or Android refuses
to install it over the app: keep both."""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "android"
BUILD = APP / "build"
SERVED = ROOT / "src" / "base" / "web" / "app" / "base.apk"
WIN = os.name == "nt"


def version_key(p: Path) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in p.name.replace("android-", "").replace("+", ".").split("."))


def newest(folder: Path) -> Path:
    found = sorted((p for p in folder.iterdir() if p.is_dir()), key=version_key)
    if not found:
        sys.exit(f"nothing in {folder}")
    return found[-1]


def sdk() -> Path:
    for p in (os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT"),
              os.environ.get("LOCALAPPDATA") and Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk",
              Path.home() / "Library" / "Android" / "sdk", Path.home() / "Android" / "Sdk"):
        if p and Path(p).is_dir():
            return Path(p)
    sys.exit("no Android SDK: set ANDROID_HOME")


def jdk() -> Path:
    if os.environ.get("JAVA_HOME"):
        return Path(os.environ["JAVA_HOME"])
    javac = shutil.which("javac")
    if javac:
        return Path(javac).resolve().parent.parent
    temurin = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Temurin"
    if temurin.is_dir():
        return newest(temurin)
    sys.exit("no JDK: set JAVA_HOME")


def run(*args, env=None) -> None:
    print("  " + " ".join(Path(str(a)).name if i == 0 else str(a) for i, a in enumerate(args)), flush=True)
    subprocess.run([str(a) for a in args], check=True, env=env)


def key(java: Path, env: dict) -> tuple[Path, str]:
    """The signing key and its password, made the first time."""
    from base.config import config_dir

    d = config_dir() / "android"
    store, pw_file = d / "release.p12", d / "secrets.txt"
    if store.exists() and pw_file.exists():
        return store, pw_file.read_text(encoding="utf-8").strip()
    if store.exists() or pw_file.exists():
        sys.exit(f"{d} has only half the signing key: put the other half back (never make a new one over it)")
    d.mkdir(parents=True, exist_ok=True)
    pw = secrets.token_urlsafe(24)
    pw_file.write_text(pw + "\n", encoding="utf-8")
    if not WIN:
        os.chmod(pw_file, 0o600)
    print(f"a new signing key, in {store}: keep it (updates must be signed by it)")
    run(java / "bin" / ("keytool.exe" if WIN else "keytool"), "-genkeypair", "-keystore", store, "-storetype", "PKCS12",
        "-alias", "base", "-keyalg", "RSA", "-keysize", "3072", "-validity", "10000", "-dname", "CN=base",
        "-storepass:env", "BASE_KS", "-keypass:env", "BASE_KS", env=env | {"BASE_KS": pw})
    return store, pw


def own_site() -> str:
    """The site of the hub on this computer: hub.toml's public_url ("" elsewhere)."""
    from base.config import load

    return str((load("hub.toml").get("hub") or {}).get("public_url") or "").rstrip("/")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--site", default="", help="the site the app opens (its hub: wss://<host>/node); by default hub.toml's public_url")
    ap.add_argument("--hub", default="", help="a test build's hub for its node, when not the site's")
    a = ap.parse_args()
    own = own_site()
    a.site = (a.site or own).rstrip("/")
    if not a.site:
        sys.exit("which site? --site https://..., or build on the hub's computer (hub.toml's public_url)")
    android, java = sdk(), jdk()
    tools, platform = newest(android / "build-tools"), newest(android / "platforms")
    jar = platform / "android.jar"
    exe = ".exe" if WIN else ""
    bat = ".bat" if WIN else ""
    env = dict(os.environ, JAVA_HOME=str(java), PATH=str(java / "bin") + os.pathsep + os.environ.get("PATH", ""))
    code = int((time.time() - 1_767_225_600) // 60)  # minutes since 2026-01-01: each build installs over the last
    name = time.strftime("%Y.%m.%d-%H%M")
    print(f"base for Android {name} ({code}), opening {a.site}, with {tools.name} and {platform.name}")

    shutil.rmtree(BUILD, ignore_errors=True)
    gen, classes, dex = BUILD / "gen", BUILD / "classes", BUILD / "dex"
    for d in (gen / "io" / "github" / "gregoirehenry" / "base", classes, dex):
        d.mkdir(parents=True)
    (gen / "io" / "github" / "gregoirehenry" / "base" / "Config.java").write_text(
        "package io.github.gregoirehenry.base;\n\n/** Written by deploy/android.py for each build. */\nfinal class Config {\n"
        f"    static final String SITE = \"{a.site.rstrip('/')}\";\n    static final String HUB = \"{a.hub}\";\n"
        f"    static final String VERSION = \"{name}\";\n\n"
        "    private Config() {}\n}\n", encoding="utf-8")

    run(tools / f"aapt2{exe}", "compile", "--dir", APP / "res", "-o", BUILD / "res.zip")
    unsigned = BUILD / "app.unsigned.apk"
    run(tools / f"aapt2{exe}", "link", "-I", jar, "--manifest", APP / "AndroidManifest.xml", "--java", gen,
        "--min-sdk-version", "30", "--target-sdk-version", "36", "--version-code", code, "--version-name", name,
        "-o", unsigned, BUILD / "res.zip")
    sources = sorted(str(p) for p in [*(APP / "src").rglob("*.java"), *gen.rglob("*.java")])
    run(java / "bin" / f"javac{exe}", "--release", "11", "-encoding", "UTF-8", "-Xlint:all,-options,-serial",
        "-classpath", jar, "-d", classes, *sources, env=env)
    with zipfile.ZipFile(BUILD / "classes.jar", "w") as z:
        for p in classes.rglob("*.class"):
            z.write(p, p.relative_to(classes).as_posix())
    run(tools / f"d8{bat}", "--release", "--min-api", "30", "--lib", jar, "--output", dex, BUILD / "classes.jar", env=env)
    with zipfile.ZipFile(unsigned, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(dex / "classes.dex", "classes.dex")
    aligned = BUILD / "app.aligned.apk"
    run(tools / f"zipalign{exe}", "-f", "-p", "4", unsigned, aligned)
    store, pw = key(java, env)
    out = BUILD / "base.apk"
    signer = tools / f"apksigner{bat}"
    run(signer, "sign", "--ks", store, "--ks-key-alias", "base", "--ks-pass", "env:BASE_KS", "--key-pass", "env:BASE_KS",
        "--out", out, aligned, env=env | {"BASE_KS": pw})
    run(signer, "verify", out, env=env)
    if a.site == own and not a.hub:
        SERVED.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(out, SERVED)
        print(f"served at {a.site}/static/app/base.apk ({SERVED.stat().st_size // 1024} kB)")
    else:
        print(f"a test build: {out} ({out.stat().st_size // 1024} kB)")


if __name__ == "__main__":
    main()
