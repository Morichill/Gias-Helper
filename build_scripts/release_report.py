"""Verify the installer matrix artifacts and assemble a GitHub release bundle."""

import argparse
import hashlib
import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Any, cast


def load_json(path: Path) -> dict[str, Any]:
    result = json.loads(path.read_text(encoding="utf-8-sig"))
    require(isinstance(result, dict), f"{path.name} must contain a JSON object")
    return cast(dict[str, Any], result)


def require(condition: object, message: str) -> None:
    if not condition:
        raise ValueError(message)


def require_passed(report: dict[str, Any], fields: tuple[str, ...], platform: str) -> None:
    for field in fields:
        require(report.get(field) == "passed", f"{platform} did not pass {field}")


def verify_runtime(report: dict[str, Any], platform: str) -> str:
    for field in ("frozen", "seller", "buyer", "portfolio", "purchase_spec", "procurement_price"):
        require(report.get(field) is True, f"{platform} did not verify {field}")
    chromium = report.get("chromium")
    if not isinstance(chromium, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", chromium):
        raise ValueError(f"{platform} did not report Chromium version")
    require("ЗАКУПК" in report.get("ocr", "").upper(), f"{platform} did not verify OCR")
    return chromium


def stage_installer(source: Path, output: Path, name: str, expected_hash: str) -> str:
    destination = output / name
    shutil.copyfile(source, destination)
    with destination.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    require(digest == expected_hash.lower(), f"{name} differs from the tested installer")
    return f"{digest}  {name}"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifacts", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)

    version = os.environ["RB_RELEASE_VERSION"]
    run_url = f"{os.environ['GITHUB_SERVER_URL']}/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    lines = [
        f"# Проверка установщиков RB Tender Monitor {version}",
        "",
        f"Коммит `{os.environ['GITHUB_SHA']}`. [Прогон GitHub Actions]({run_url}).",
        "",
        "| Среда проверки | Установщик | Запуск | Chromium | OCR | ТЗ и обоснование в DOCX | Удаление |",
        "|---|---|---|---|---|---|---|",
    ]
    evidence = {}
    windows_hashes = []
    for arch, execution in (
        ("x64", "x86-64"),
        ("arm64", "ARM64, эмуляция x64"),
        ("clean", "x86-64, чистая ВМ без системного Python"),
    ):
        platform = f"windows-{arch}"
        folder = args.artifacts / f"{platform}-verification"
        report = load_json(folder / "verification.json")
        require_passed(
            report,
            ("installation", "desktop_shortcut", "start_menu_shortcut", "launch_from_shortcut", "uninstall"),
            platform,
        )
        chromium = verify_runtime(report["runtime"], platform)
        windows_hashes.append(report["installer_sha256"])
        evidence[platform] = folder
        system = report["system"]
        if arch == "clean":
            preflight = load_json(folder / "preflight.json")
            require(
                "Windows 11" in system and system == preflight.get("system")
                and preflight.get("architecture") == "x86-64"
                and report.get("python_preflight_clear") is True
                and preflight.get("python_store_count") == 0
                and preflight.get("python_files_count") == 0,
                "Clean Windows 11 x86-64 without Python was not verified",
            )
            build = preflight.get("build", "")
            require(re.fullmatch(r"[0-9]+\.[0-9]+", build), "Clean Windows build was not reported")
            require(build.startswith(report["windows_version"].rsplit(".", 1)[-1] + "."), "Windows build mismatch")
            require(preflight.get("installer_sha256") == windows_hashes[-1], "Clean Windows installer hash mismatch")
            for name in ("install.log", "uninstall.log"):
                require((folder / name).stat().st_size > 0, f"Clean Windows evidence is missing: {name}")
            system = f"{system}, сборка {build}"
        lines.append(
            f"| {system} ({execution}) | Setup-Windows-x64.exe | С ярлыка | {chromium} | Да | Да | Да |"
        )
    require(len(set(windows_hashes)) == 1, "Windows runners tested different installers")
    checksums = [stage_installer(
        args.artifacts / "windows-x64" / "Setup.exe", args.output, "Setup-Windows-x64.exe", windows_hashes[0]
    )]

    for arch, label in (("amd64", "x86-64"), ("arm64", "ARM64")):
        platform = f"linux-{arch}"
        artifact = args.artifacts / platform
        folder = artifact / "linux-verification"
        result = dict(line.split("=", 1) for line in (folder / "results.txt").read_text().splitlines())
        require_passed(result, ("installation", "desktop_launch", "chromium", "uninstall"), platform)
        require(result.get("architecture") == arch, f"{platform} architecture mismatch")
        chromium = verify_runtime(load_json(folder / "runtime.json"), platform)
        package, = (artifact / "linux").glob(f"*_{arch}.deb")
        expected_hash = (folder / "sha256.txt").read_text().split()[0]
        # Use download names that GitHub preserves for prereleases and build metadata.
        name = package.name.replace("~", "-").replace("+", ".")
        checksums.append(stage_installer(package, args.output, name, expected_hash))
        lines.append(f"| Ubuntu 24.04 ({label}) | {name} | Из меню | {chromium} | Да | Да | Да |")
        evidence[platform] = folder

    lines.extend((
        "",
        "Все установщики прошли установку, запуск и удаление. "
        "Дополнительная проверка Windows 11 x86-64 выполнена в новой виртуальной машине. "
        "До установки проверено отсутствие системного Python, а после удаления — отсутствие программы, "
        "ярлыков и записи установки.",
        "",
        "Контрольные суммы установщиков доступны в `SHA256SUMS.txt`, "
        "а результаты пяти проверок — в `verification-logs.zip`. "
        "Протокол и журналы чистой Windows 11 находятся в каталоге `windows-clean/` архива.",
    ))
    (args.output / "verification-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (args.output / "SHA256SUMS.txt").write_text("\n".join(checksums) + "\n", encoding="ascii")
    with zipfile.ZipFile(args.output / "verification-logs.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for platform, folder in evidence.items():
            for path in sorted(folder.iterdir()):
                if path.is_file() and path.suffix in (".log", ".json", ".txt"):
                    archive.write(path, f"{platform}/{path.name}")


if __name__ == "__main__":
    main()
